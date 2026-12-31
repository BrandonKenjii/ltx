"""Subprocess NDJSON client invoking standalone `ltx-render` for LaTeX slots and font info."""

from __future__ import annotations

import atexit
import json
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ltx_tikz.constants import BASE_PACKAGES


@dataclass(frozen=True)
class RenderedGlyph:
    png_path: Path
    w: int
    h: int
    depth: int
    height: int
    has_baseline: bool


@dataclass(frozen=True)
class SlotGlyph:
    glyph: RenderedGlyph
    w_pt: float
    h_pt: float
    d_pt: float


@dataclass(frozen=True)
class FontSelection:
    preamble: str
    replaces_amssymb: bool
    formatted: str


def _is_exec(p: Path) -> bool:
    return p.is_file() and os.access(p, os.X_OK)


def find_render_bin() -> str | None:
    """Locate the standalone `ltx-render` executable without importing its Python package."""
    override = os.environ.get("LTX_RENDER_BIN", "").strip()
    if override:
        p = Path(override).expanduser()
        if _is_exec(p):
            return str(p)
        found = shutil.which(override)
        if found:
            return found
        return None

    here = Path(__file__).resolve()
    for parent in here.parents:
        cand = parent / "tools" / "ltx-render" / "bin" / "ltx-render"
        if _is_exec(cand):
            return str(cand)

    if sys.argv and sys.argv[0] and (os.sep in sys.argv[0] or (os.altsep and os.altsep in sys.argv[0])):
        try:
            argv_p = Path(sys.argv[0])
            if argv_p.is_file():
                sib = argv_p.resolve().parent / "ltx-render"
                if _is_exec(sib):
                    return str(sib)
        except OSError:
            pass

    return shutil.which("ltx-render")


class TikzRenderClient:
    """Lazy thread-safe persistent NDJSON client to `ltx-render --worker`."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._next_id = 0
        self._pending: dict[int, tuple[threading.Event, list[dict[str, Any]]]] = {}
        self._stderr_lines: list[str] = []
        self._closed = False
        atexit.register(self.close)

    def _fail_all_pending(self, reason: str, *, only_for: subprocess.Popen[bytes] | None = None) -> None:
        with self._lock:
            if only_for is not None and self._proc is not only_for:
                return
            items = list(self._pending.values())
            self._pending.clear()
        for ev, box in items:
            box.append({"ok": False, "error": reason})
            ev.set()

    def _stdout_reader(self, proc: subprocess.Popen[bytes]) -> None:
        assert proc.stdout is not None
        try:
            for raw_line in proc.stdout:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                rid = msg.get("id")
                if not isinstance(rid, int):
                    continue
                with self._lock:
                    entry = self._pending.pop(rid, None)
                if entry is not None:
                    ev, box = entry
                    box.append(msg)
                    ev.set()
        finally:
            try:
                proc.stdout.close()
            except OSError:
                pass
            rc = proc.poll()
            with self._lock:
                detail = " | ".join(self._stderr_lines[-4:]).strip()
            msg_err = f"ltx-render exited (code {rc})" + (f": {detail}" if detail else "")
            self._fail_all_pending(msg_err, only_for=proc)

    def _stderr_reader(self, proc: subprocess.Popen[bytes]) -> None:
        assert proc.stderr is not None
        try:
            for raw_line in proc.stderr:
                text = raw_line.decode("utf-8", errors="replace").strip()
                if text:
                    with self._lock:
                        self._stderr_lines.append(text)
                        if len(self._stderr_lines) > 20:
                            del self._stderr_lines[:-20]
        finally:
            try:
                proc.stderr.close()
            except OSError:
                pass

    def _reap(self, proc: subprocess.Popen[bytes]) -> None:
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    pass
        for st in (proc.stdout, proc.stderr):
            if st is not None:
                try:
                    st.close()
                except OSError:
                    pass

    def _ensure_started(self) -> subprocess.Popen[bytes]:
        old_proc: subprocess.Popen[bytes] | None = None
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return self._proc
            if self._closed:
                raise RuntimeError("ltx-render client is closed")
            old_proc = self._proc
            exe = find_render_bin()
            if exe is None:
                raise RuntimeError("ltx-render executable not found (install ltx-render or set LTX_RENDER_BIN)")
            self._stderr_lines.clear()
            proc = subprocess.Popen(
                [exe, "--worker", "--no-user-preamble"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            self._proc = proc
            threading.Thread(target=self._stdout_reader, args=(proc,), name="tikz-ltx-render-out", daemon=True).start()
            threading.Thread(target=self._stderr_reader, args=(proc,), name="tikz-ltx-render-err", daemon=True).start()
        if old_proc is not None:
            self._reap(old_proc)
        return proc

    def request(self, op: str, args: dict[str, object], timeout: float = 30.0) -> dict[str, Any]:
        try:
            proc = self._ensure_started()
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        ev = threading.Event()
        box: list[dict[str, Any]] = []
        with self._lock:
            self._next_id += 1
            rid = self._next_id
            self._pending[rid] = (ev, box)
        line = (json.dumps({"id": rid, "op": op, "args": args}, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        try:
            with self._write_lock:
                assert proc.stdin is not None
                proc.stdin.write(line)
                proc.stdin.flush()
        except (OSError, ValueError) as exc:
            with self._lock:
                self._pending.pop(rid, None)
            return {"ok": False, "error": f"failed writing to ltx-render: {exc}"}

        if not ev.wait(timeout):
            with self._lock:
                self._pending.pop(rid, None)
            return {"ok": False, "error": f"ltx-render timed out after {timeout:g}s"}
        return box[0] if box else {"ok": False, "error": "empty reply from ltx-render"}

    def font_info(
        self,
        font: str = "auto",
        weight: float | None = None,
        *,
        optical: bool = True,
        is_light: bool = False,
    ) -> tuple[FontSelection | None, str | None]:
        args: dict[str, object] = {"font": font, "optical": optical, "is_light": is_light}
        if weight is not None:
            args["weight"] = weight
        reply = self.request("font_info", args)
        if not reply.get("ok"):
            return None, str(reply.get("error") or "failed to resolve math font")
        res = reply.get("result") or {}
        f = res.get("font") or {}
        return FontSelection(
            preamble=str(f.get("preamble", "")),
            replaces_amssymb=bool(f.get("replaces_amssymb", False)),
            formatted=str(res.get("formatted", "")),
        ), None

    def compile_slots(
        self,
        reqs: Sequence[tuple[str, int, str, str]],  # (text, dpi, fg, size_cmd)
        fast_preamble: str,
        base_packages: str = BASE_PACKAGES,
    ) -> dict[tuple[str, int, str, str], SlotGlyph] | None:
        if not reqs:
            return None
        unique_reqs = list(dict.fromkeys(reqs))
        items = [
            {"text": txt, "dpi": dpi, "fg": fg, "size_cmd": sc}
            for txt, dpi, fg, sc in unique_reqs
        ]
        reply = self.request(
            "slots",
            {"items": items, "preamble": fast_preamble, "base_packages": base_packages},
            timeout=30.0,
        )
        if not reply.get("ok"):
            return None
        raw_results = (reply.get("result") or {}).get("results")
        if not isinstance(raw_results, list) or len(raw_results) != len(unique_reqs):
            return None
        out: dict[tuple[str, int, str, str], SlotGlyph] = {}
        try:
            for req, item in zip(unique_reqs, raw_results):
                if not isinstance(item, dict) or not item.get("ok"):
                    return None
                glyph = RenderedGlyph(
                    png_path=Path(str(item["path"])),
                    w=int(item["w"]),
                    h=int(item["h"]),
                    depth=int(item["depth"]),
                    height=int(item["height"]),
                    has_baseline=bool(item["has_baseline"]),
                )
                out[req] = SlotGlyph(
                    glyph=glyph,
                    w_pt=float(item["w_pt"]),
                    h_pt=float(item["h_pt"]),
                    d_pt=float(item["d_pt"]),
                )
        except (KeyError, TypeError, ValueError):
            return None
        return out

    def close(self) -> None:
        with self._lock:
            self._closed = True
            proc = self._proc
            self._proc = None
        if proc is not None:
            self._reap(proc)


_shared_lock = threading.Lock()
_shared_client: TikzRenderClient | None = None


def get_shared_render_client() -> TikzRenderClient:
    global _shared_client
    with _shared_lock:
        if _shared_client is None:
            _shared_client = TikzRenderClient()
        return _shared_client


def close_shared_render_client() -> None:
    global _shared_client
    with _shared_lock:
        client = _shared_client
        _shared_client = None
    if client is not None:
        client.close()
