"""Subprocess NDJSON client for invoking the standalone `ltx-render` tool."""

from __future__ import annotations

import atexit
import hashlib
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

from ltx_cli.constants import BASELINE_RATIO


def _is_exec(p: Path) -> bool:
    return p.is_file() and os.access(p, os.X_OK)


def find_tool_bin(tool_name: str, env_var: str, repo_rel: str) -> str | None:
    """Locate a companion tool executable without importing its Python code."""
    self_real: Path | None = None
    if sys.argv and sys.argv[0]:
        try:
            self_real = Path(sys.argv[0]).resolve()
        except OSError:
            self_real = None

    def _usable(cand: Path) -> bool:
        if not _is_exec(cand):
            return False
        if self_real is not None:
            try:
                if cand.resolve() == self_real:
                    return False
            except OSError:
                pass
        return True

    override = os.environ.get(env_var, "").strip()
    if override:
        p = Path(override).expanduser()
        if _usable(p):
            return str(p)
        found = shutil.which(override)
        if found and _usable(Path(found)):
            return found
        return None

    # Checkout layout: <repo>/tools/ltx/ltx_cli/render_client.py -> <repo>/tools/<repo_rel>
    here = Path(__file__).resolve()
    for parent in here.parents:
        cand = parent / "tools" / repo_rel
        if _usable(cand):
            return str(cand)

    if sys.argv and sys.argv[0]:
        try:
            sib = Path(sys.argv[0]).parent / tool_name
            if _usable(sib):
                return str(sib)
        except OSError:
            pass

    found = shutil.which(tool_name)
    if found and _usable(Path(found)):
        return found
    return None


@dataclass(frozen=True)
class RenderSpec:
    expr: str
    display: bool
    is_env: bool
    dpi: int
    fg: str
    preamble_hash: str


@dataclass(frozen=True)
class RenderedGlyph:
    png_path: Path
    w: int
    h: int
    depth: int
    height: int
    has_baseline: bool


def spec_key(spec: RenderSpec) -> str:
    payload = f"{spec.display}|{spec.is_env}|{spec.dpi}|{spec.fg}|{spec.preamble_hash}|{spec.expr}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


@dataclass(frozen=True)
class OpticalInfo:
    font_name: str
    font_preamble: str
    replaces_amssymb: bool
    term_family: str
    term_path: str | None
    cell_height_pct: float
    inline_dpi_factor: float
    display_dpi_factor: float
    weight: float
    baseline_ratio: float
    enabled: bool
    available_fonts: tuple[str, ...]
    formatted: str

    def inline_dpi(self, cell_height: float, scale: float = 1.0) -> int:
        return max(72, min(600, round(self.inline_dpi_factor * cell_height * scale)))

    def display_dpi(self, cell_height: float, scale: float = 1.0) -> int:
        return max(96, min(600, round(self.display_dpi_factor * cell_height * scale)))


def _parse_optical(data: dict[str, Any]) -> OpticalInfo:
    font = data.get("font") or {}
    term = data.get("term") or {}
    return OpticalInfo(
        font_name=str(font.get("name", "cm")),
        font_preamble=str(font.get("preamble", "")),
        replaces_amssymb=bool(font.get("replaces_amssymb", False)),
        term_family=str(term.get("family", "default")),
        term_path=term.get("path") if isinstance(term.get("path"), str) else None,
        cell_height_pct=float(term.get("cell_height_pct", 100.0)),
        inline_dpi_factor=float(data.get("inline_dpi_factor", 5.2)),
        display_dpi_factor=float(data.get("display_dpi_factor", 6.5)),
        weight=float(data.get("weight", 1.0)),
        baseline_ratio=float(data.get("baseline_ratio", BASELINE_RATIO)),
        enabled=bool(data.get("enabled", True)),
        available_fonts=tuple(str(x) for x in (data.get("available_fonts") or ())),
        formatted=str(data.get("formatted", "")),
    )


class RenderClient:
    """Thread-safe persistent NDJSON subprocess client for `ltx-render --worker`."""

    def __init__(
        self,
        *,
        preamble_path: Path | None = None,
        no_cache: bool = False,
        rebuild_fmt: bool = False,
        default_font: str = "auto",
        default_weight: float | None = None,
        default_optical: bool = True,
    ) -> None:
        self._preamble_path = preamble_path
        self._no_cache = no_cache
        self._rebuild_fmt = rebuild_fmt
        self._default_font = default_font
        self._default_weight = default_weight
        self._default_optical = default_optical

        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._next_id = 0
        self._pending: dict[int, tuple[threading.Event, list[dict[str, Any]]]] = {}
        self._stderr_lines: list[str] = []
        self._closed = False
        self._tikz_client: TikzClient | None = None
        atexit.register(self.close)

    def _build_cmd(self) -> list[str]:
        exe = find_tool_bin("ltx-render", "LTX_RENDER_BIN", "ltx-render/bin/ltx-render")
        if exe is None:
            raise RuntimeError("ltx-render executable not found (install ltx-render or set LTX_RENDER_BIN)")
        cmd = [exe, "--worker"]
        if self._preamble_path is not None:
            cmd.extend(["--preamble", str(self._preamble_path)])
        if self._no_cache:
            cmd.append("--no-cache")
        if self._rebuild_fmt:
            cmd.append("--rebuild-fmt")
        if self._default_font and self._default_font != "auto":
            cmd.extend(["--font", self._default_font])
        if self._default_weight is not None:
            cmd.extend(["--weight", str(self._default_weight)])
        if not self._default_optical:
            cmd.append("--no-optical")
        return cmd

    def _fail_all_pending(self, reason: str) -> None:
        with self._lock:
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
            rc = proc.poll()
            detail = " | ".join(self._stderr_lines[-4:]).strip()
            msg_err = f"ltx-render exited (code {rc})" + (f": {detail}" if detail else "")
            self._fail_all_pending(msg_err)

    def _stderr_reader(self, proc: subprocess.Popen[bytes]) -> None:
        assert proc.stderr is not None
        for raw_line in proc.stderr:
            text = raw_line.decode("utf-8", errors="replace").strip()
            if text:
                self._stderr_lines.append(text)
                if len(self._stderr_lines) > 20:
                    del self._stderr_lines[:-20]

    def _ensure_started(self) -> subprocess.Popen[bytes]:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return self._proc
            if self._closed:
                raise RuntimeError("ltx-render client is closed")
            cmd = self._build_cmd()
            self._stderr_lines.clear()
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            self._proc = proc
            threading.Thread(target=self._stdout_reader, args=(proc,), name="ltx-render-stdout", daemon=True).start()
            threading.Thread(target=self._stderr_reader, args=(proc,), name="ltx-render-stderr", daemon=True).start()
            return proc

    def request(self, op: str, args: dict[str, object] | None = None, timeout: float = 120.0) -> dict[str, Any]:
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
        payload = {"id": rid, "op": op, "args": args or {}}
        line = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        try:
            with self._write_lock:
                assert proc.stdin is not None
                proc.stdin.write(line)
                proc.stdin.flush()
        except OSError as exc:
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
    ) -> tuple[OpticalInfo | None, str | None]:
        args: dict[str, object] = {"font": font, "optical": optical, "is_light": is_light}
        if weight is not None:
            args["weight"] = weight
        res = self.request("font_info", args)
        if not res.get("ok"):
            return None, str(res.get("error") or "failed to resolve optical font profile")
        return _parse_optical(res.get("result") or {}), None

    def render_batch(
        self,
        specs: Sequence[RenderSpec],
        *,
        fg: str,
        preamble: str = "",
        font: str = "auto",
        weight: float | None = None,
        optical: bool = True,
        is_light: bool = False,
        no_cache: bool = False,
    ) -> tuple[dict[str, RenderedGlyph], dict[str, str]]:
        if not specs:
            return {}, {}
        items = [
            {
                "expr": s.expr,
                "display": s.display,
                "is_env": s.is_env,
                "dpi": s.dpi,
                "fg": s.fg,
            }
            for s in specs
        ]
        args: dict[str, object] = {
            "items": items,
            "fg": fg,
            "preamble": preamble,
            "font": font,
            "optical": optical,
            "is_light": is_light,
            "no_cache": no_cache,
        }
        if weight is not None:
            args["weight"] = weight
        reply = self.request("batch", args)
        if not reply.get("ok"):
            err = str(reply.get("error") or "ltx-render batch failed")
            return {}, {spec_key(s): err for s in specs}

        raw_results = (reply.get("result") or {}).get("results") or []
        glyphs: dict[str, RenderedGlyph] = {}
        errors: dict[str, str] = {}
        for s, item in zip(specs, raw_results):
            key = spec_key(s)
            if isinstance(item, dict) and item.get("ok"):
                glyphs[key] = RenderedGlyph(
                    png_path=Path(str(item["path"])),
                    w=int(item["w"]),
                    h=int(item["h"]),
                    depth=int(item["depth"]),
                    height=int(item["height"]),
                    has_baseline=bool(item["has_baseline"]),
                )
            else:
                msg = str(item.get("error") if isinstance(item, dict) else "render failed")
                errors[key] = msg
        return glyphs, errors

    def render_export(
        self,
        expr: str,
        *,
        display: bool,
        is_env: bool,
        dpi: int,
        fg: str,
        bg: str | None = None,
        card: bool = False,
        weight: float | None = None,
        font: str = "auto",
        optical: bool = True,
        preamble: str = "",
        no_cache: bool = False,
    ) -> tuple[Path | None, str | None]:
        args: dict[str, object] = {
            "latex": expr,
            "raw_expr": True,
            "display": display,
            "is_env": is_env,
            "dpi": dpi,
            "fg": fg,
            "card": card,
            "font": font,
            "optical": optical,
            "no_cache": no_cache,
            "raw_glyph": False,
        }
        if bg is not None:
            args["bg"] = bg
        elif not card:
            args["pad"] = 8
            args["crop"] = True
        if weight is not None:
            args["weight"] = weight
        if preamble:
            args["preamble"] = preamble
        reply = self.request("latex", args)
        if not reply.get("ok"):
            return None, str(reply.get("error") or "render failed")
        result = reply.get("result") or {}
        path_str = result.get("path")
        if not isinstance(path_str, str) or not path_str:
            return None, "ltx-render returned empty path"
        return Path(path_str), None

    def rebuild_fmt(
        self,
        *,
        preamble: str = "",
        font: str = "auto",
        optical: bool = True,
        is_light: bool = False,
    ) -> tuple[str | None, str | None, str | None]:
        reply = self.request(
            "rebuild_fmt",
            {"preamble": preamble, "font": font, "optical": optical, "is_light": is_light},
            timeout=120.0,
        )
        if not reply.get("ok"):
            return None, None, str(reply.get("error") or "failed to build precompiled LaTeX format")
        res = reply.get("result") or {}
        return (
            str(res["fast_fmt"]) if res.get("fast_fmt") else None,
            str(res["rich_fmt"]) if res.get("rich_fmt") else None,
            None,
        )

    def clear_cache(self) -> tuple[str | None, str | None]:
        reply = self.request("clear_cache", {})
        if not reply.get("ok"):
            return None, str(reply.get("error") or "failed to clear cache")
        res = reply.get("result") or {}
        return str(res.get("cache_dir") or ""), None

    def has_tikz(self) -> bool:
        return find_tool_bin("tikz", "LTX_TIKZ_BIN", "tikz/bin/tikz") is not None

    def _get_tikz_client(self) -> TikzClient:
        with self._lock:
            if self._closed:
                raise RuntimeError("ltx-render client is closed")
            if self._tikz_client is None:
                self._tikz_client = TikzClient(
                    preamble_path=self._preamble_path,
                    no_cache=self._no_cache,
                    rebuild_fmt=self._rebuild_fmt,
                    default_font=self._default_font,
                    default_weight=self._default_weight,
                    default_optical=self._default_optical,
                )
            return self._tikz_client

    def render_tikz(
        self,
        code: str,
        *,
        dpi: int,
        fg: str,
        bg: str | None = None,
        card: bool = False,
        light: bool = False,
        raw_colors: bool = False,
        font: str = "auto",
        weight: float | None = None,
        optical: bool = True,
        border: float | None = None,
        libraries: Sequence[str] | None = None,
    ) -> tuple[list[RenderedGlyph], str | None]:
        return self._get_tikz_client().render_tikz(
            code,
            dpi=dpi,
            fg=fg,
            bg=bg,
            card=card,
            light=light,
            raw_colors=raw_colors,
            font=font,
            weight=weight,
            optical=optical,
            border=border,
            libraries=libraries,
        )

    def render_tikz_batch(
        self,
        items: Sequence[tuple[str, int]],
        *,
        fg: str,
        bg: str | None = None,
        card: bool = False,
        light: bool = False,
        raw_colors: bool = False,
        font: str = "auto",
        weight: float | None = None,
        optical: bool = True,
    ) -> tuple[dict[int, list[RenderedGlyph]], dict[int, str]]:
        if not items:
            return {}, {}
        return self._get_tikz_client().render_tikz_batch(
            items,
            fg=fg,
            bg=bg,
            card=card,
            light=light,
            raw_colors=raw_colors,
            font=font,
            weight=weight,
            optical=optical,
        )

    def close(self) -> None:
        with self._lock:
            self._closed = True
            proc = self._proc
            self._proc = None
            tikz_client = self._tikz_client
            self._tikz_client = None
        if tikz_client is not None:
            tikz_client.close()
        if proc is None:
            return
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


def _glyph_from_png(path: Path, fallback_w: int = 0, fallback_h: int = 0) -> RenderedGlyph | None:
    if not path.is_file():
        return None
    w, h = fallback_w, fallback_h
    if w <= 0 or h <= 0:
        try:
            from PIL import Image

            with Image.open(path) as im:
                w, h = im.size
        except Exception:
            return None
    if w <= 0 or h <= 0:
        return None
    return RenderedGlyph(png_path=path, w=w, h=h, depth=0, height=h, has_baseline=False)


def _parse_tikz_reply(reply: dict[str, Any]) -> tuple[list[RenderedGlyph], str | None]:
    if not reply.get("ok"):
        return [], str(reply.get("error") or "TikZ render failed")
    res = reply.get("result") or {}
    raw_paths = res.get("paths")
    if isinstance(raw_paths, list) and raw_paths:
        paths = [Path(str(p)) for p in raw_paths if isinstance(p, str) and p]
    elif isinstance(res.get("path"), str) and res["path"]:
        paths = [Path(str(res["path"]))]
    else:
        return [], "tikz worker returned empty path"

    first_w = int(res.get("width") or 0)
    first_h = int(res.get("height") or 0)
    glyphs: list[RenderedGlyph] = []
    for idx, pth in enumerate(paths):
        gl = _glyph_from_png(pth, first_w if idx == 0 else 0, first_h if idx == 0 else 0)
        if gl is not None:
            glyphs.append(gl)
    if not glyphs:
        return [], "tikz render produced unreadable PNG"
    return glyphs, None


class TikzClient:
    """Thread-safe persistent NDJSON subprocess client for standalone `tikz --worker`."""

    def __init__(
        self,
        *,
        preamble_path: Path | None = None,
        no_cache: bool = False,
        rebuild_fmt: bool = False,
        default_font: str = "auto",
        default_weight: float | None = None,
        default_optical: bool = True,
    ) -> None:
        self._preamble_path = preamble_path
        self._no_cache = no_cache
        self._rebuild_fmt = rebuild_fmt
        self._default_font = default_font
        self._default_weight = default_weight
        self._default_optical = default_optical

        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._next_id = 0
        self._pending: dict[int, tuple[threading.Event, list[dict[str, Any]]]] = {}
        self._stderr_lines: list[str] = []
        self._closed = False
        atexit.register(self.close)

    def _build_cmd(self) -> list[str]:
        exe = find_tool_bin("tikz", "LTX_TIKZ_BIN", "tikz/bin/tikz")
        if exe is None:
            raise RuntimeError("tikz executable not found (install tikz or set LTX_TIKZ_BIN)")
        cmd = [exe, "--worker"]
        if self._preamble_path is not None:
            cmd.extend(["--preamble", str(self._preamble_path)])
        if self._no_cache:
            cmd.append("--no-cache")
        if self._rebuild_fmt:
            cmd.append("--rebuild-fmt")
        if self._default_font and self._default_font != "auto":
            cmd.extend(["--font", self._default_font])
        if self._default_weight is not None:
            cmd.extend(["--weight", str(self._default_weight)])
        if not self._default_optical:
            cmd.append("--no-optical")
        return cmd

    def _fail_all_pending(self, reason: str) -> None:
        with self._lock:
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
            rc = proc.poll()
            detail = " | ".join(self._stderr_lines[-4:]).strip()
            msg_err = f"tikz worker exited (code {rc})" + (f": {detail}" if detail else "")
            self._fail_all_pending(msg_err)

    def _stderr_reader(self, proc: subprocess.Popen[bytes]) -> None:
        assert proc.stderr is not None
        for raw_line in proc.stderr:
            text = raw_line.decode("utf-8", errors="replace").strip()
            if text:
                self._stderr_lines.append(text)
                if len(self._stderr_lines) > 20:
                    del self._stderr_lines[:-20]

    def _ensure_started(self) -> subprocess.Popen[bytes]:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return self._proc
            if self._closed:
                raise RuntimeError("tikz client is closed")
            cmd = self._build_cmd()
            self._stderr_lines.clear()
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            self._proc = proc
            threading.Thread(target=self._stdout_reader, args=(proc,), name="ltx-tikz-stdout", daemon=True).start()
            threading.Thread(target=self._stderr_reader, args=(proc,), name="ltx-tikz-stderr", daemon=True).start()
            return proc

    def _submit(self, op: str, args: dict[str, object]) -> tuple[int | None, threading.Event | None, list[dict[str, Any]]]:
        try:
            proc = self._ensure_started()
        except Exception as exc:
            return None, None, [{"ok": False, "error": str(exc)}]
        ev = threading.Event()
        box: list[dict[str, Any]] = []
        with self._lock:
            self._next_id += 1
            rid = self._next_id
            self._pending[rid] = (ev, box)
        payload = {"id": rid, "op": op, "args": args}
        line = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        try:
            with self._write_lock:
                assert proc.stdin is not None
                proc.stdin.write(line)
                proc.stdin.flush()
        except OSError as exc:
            with self._lock:
                self._pending.pop(rid, None)
            return None, None, [{"ok": False, "error": f"failed writing to tikz worker: {exc}"}]
        return rid, ev, box

    def _await(
        self,
        rid: int | None,
        ev: threading.Event | None,
        box: list[dict[str, Any]],
        timeout: float,
    ) -> dict[str, Any]:
        if ev is None or rid is None:
            return box[0] if box else {"ok": False, "error": "failed to submit tikz request"}
        if not ev.wait(timeout):
            with self._lock:
                self._pending.pop(rid, None)
            return {"ok": False, "error": f"tikz worker timed out after {timeout:g}s"}
        return box[0] if box else {"ok": False, "error": "empty reply from tikz worker"}

    def _build_tikz_args(
        self,
        code: str,
        *,
        dpi: int,
        fg: str,
        bg: str | None,
        card: bool,
        light: bool,
        raw_colors: bool,
        font: str,
        weight: float | None,
        optical: bool,
        border: float | None = None,
        libraries: Sequence[str] | None = None,
    ) -> dict[str, object]:
        eff_dpi = max(72, min(600, int(dpi)))
        args: dict[str, object] = {
            "code": code,
            "dpi": eff_dpi,
            "fg": fg,
            "card": card,
            "light": light,
            "raw_colors": raw_colors,
            "font": font,
            "optical": optical,
            "format": "png",
        }
        if bg is not None:
            args["bg"] = bg
        if weight is not None:
            args["weight"] = weight
        if border is not None:
            args["border"] = border
        if libraries:
            args["libraries"] = list(libraries)
        return args

    def render_tikz(
        self,
        code: str,
        *,
        dpi: int,
        fg: str,
        bg: str | None = None,
        card: bool = False,
        light: bool = False,
        raw_colors: bool = False,
        font: str = "auto",
        weight: float | None = None,
        optical: bool = True,
        border: float | None = None,
        libraries: Sequence[str] | None = None,
        timeout: float = 90.0,
    ) -> tuple[list[RenderedGlyph], str | None]:
        args = self._build_tikz_args(
            code,
            dpi=dpi,
            fg=fg,
            bg=bg,
            card=card,
            light=light,
            raw_colors=raw_colors,
            font=font,
            weight=weight,
            optical=optical,
            border=border,
            libraries=libraries,
        )
        rid, ev, box = self._submit("tikz", args)
        reply = self._await(rid, ev, box, timeout)
        return _parse_tikz_reply(reply)

    def render_tikz_batch(
        self,
        items: Sequence[tuple[str, int]],
        *,
        fg: str,
        bg: str | None = None,
        card: bool = False,
        light: bool = False,
        raw_colors: bool = False,
        font: str = "auto",
        weight: float | None = None,
        optical: bool = True,
        timeout: float = 90.0,
    ) -> tuple[dict[int, list[RenderedGlyph]], dict[int, str]]:
        if not items:
            return {}, {}
        pending: list[tuple[int, int | None, threading.Event | None, list[dict[str, Any]]]] = []
        for idx, (code, dpi) in enumerate(items):
            args = self._build_tikz_args(
                code,
                dpi=dpi,
                fg=fg,
                bg=bg,
                card=card,
                light=light,
                raw_colors=raw_colors,
                font=font,
                weight=weight,
                optical=optical,
            )
            rid, ev, box = self._submit("tikz", args)
            pending.append((idx, rid, ev, box))

        glyphs: dict[int, list[RenderedGlyph]] = {}
        errors: dict[int, str] = {}
        for idx, rid, ev, box in pending:
            reply = self._await(rid, ev, box, timeout)
            res_glyphs, err = _parse_tikz_reply(reply)
            if err or not res_glyphs:
                errors[idx] = err or "TikZ render failed"
            else:
                glyphs[idx] = res_glyphs
        return glyphs, errors

    def close(self) -> None:
        with self._lock:
            self._closed = True
            proc = self._proc
            self._proc = None
        if proc is None:
            return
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


class RemoteRenderer:
    """Renderer facade used by CLI modes, delegating all LaTeX -> PNG work to `ltx-render`."""

    def __init__(
        self,
        client: RenderClient,
        *,
        fg: str,
        optical: OpticalInfo,
        font_arg: str = "auto",
        weight_arg: float | None = None,
        is_light: bool = False,
        preamble: str = "",
        no_cache: bool = False,
        typst_mode: bool = False,
    ) -> None:
        self.client = client
        self.fg = fg
        self.optical = optical
        self.font_arg = font_arg
        self.weight_arg = weight_arg
        self.is_light = is_light
        self.preamble = preamble.strip()
        self.no_cache = no_cache
        self.typst_mode = typst_mode
        self.baseline_ratio = optical.baseline_ratio
        self.weight = optical.weight
        self.inline_dpi_factor = optical.inline_dpi_factor
        self.display_dpi_factor = optical.display_dpi_factor
        self.preamble_hash = (
            "default"
            if not self.preamble and optical.font_name == "cm"
            else hashlib.sha256(f"{optical.font_name}|{self.preamble}".encode("utf-8")).hexdigest()[:16]
        )

    def with_preamble(self, extra_macros: str) -> RemoteRenderer:
        combined = "\n".join(p for p in (self.preamble, extra_macros.strip()) if p)
        return RemoteRenderer(
            self.client,
            fg=self.fg,
            optical=self.optical,
            font_arg=self.font_arg,
            weight_arg=self.weight_arg,
            is_light=self.is_light,
            preamble=combined,
            no_cache=self.no_cache,
            typst_mode=self.typst_mode,
        )

    def with_typst(self, enabled: bool = True) -> RemoteRenderer:
        return RemoteRenderer(
            self.client,
            fg=self.fg,
            optical=self.optical,
            font_arg=self.font_arg,
            weight_arg=self.weight_arg,
            is_light=self.is_light,
            preamble=self.preamble,
            no_cache=self.no_cache,
            typst_mode=enabled,
        )

    def render_batch(self, specs: Sequence[RenderSpec]) -> tuple[dict[str, RenderedGlyph], dict[str, str]]:
        return self.client.render_batch(
            specs,
            fg=self.fg,
            preamble=self.preamble,
            font=self.font_arg,
            weight=self.weight_arg,
            optical=self.optical.enabled,
            is_light=self.is_light,
            no_cache=self.no_cache,
        )

    def _with_extra_preamble(self, code: str) -> str:
        if not self.preamble or "\\documentclass" in code:
            return code
        return f"{self.preamble}\n{code}"

    def render_tikz(
        self,
        code: str,
        *,
        dpi: int,
        fg: str | None = None,
        bg: str | None = None,
        card: bool = False,
        raw_colors: bool = False,
        border: float | None = None,
        libraries: Sequence[str] | None = None,
    ) -> tuple[list[RenderedGlyph], str | None]:
        eff_fg = fg or self.fg
        if self.client.has_tikz():
            return self.client.render_tikz(
                self._with_extra_preamble(code),
                dpi=dpi,
                fg=eff_fg,
                bg=bg,
                card=card,
                light=self.is_light,
                raw_colors=raw_colors,
                font=self.font_arg,
                weight=self.weight_arg,
                optical=self.optical.enabled,
                border=border,
                libraries=libraries,
            )
        # Fallback to `ltx-render` if the standalone `tikz` tool is unavailable
        spec = RenderSpec(code, True, True, dpi, eff_fg, self.preamble_hash)
        glyphs, errors = self.render_batch([spec])
        key = spec_key(spec)
        gl = glyphs.get(key)
        if gl is None:
            return [], errors.get(key, "TikZ render failed")
        return [gl], None

    def render_tikz_batch(
        self,
        items: Sequence[tuple[str, int]],
        *,
        fg: str | None = None,
        bg: str | None = None,
        card: bool = False,
        raw_colors: bool = False,
    ) -> tuple[dict[int, list[RenderedGlyph]], dict[int, str]]:
        if not items:
            return {}, {}
        eff_fg = fg or self.fg
        if self.client.has_tikz():
            prep = [(self._with_extra_preamble(code), dpi) for code, dpi in items]
            return self.client.render_tikz_batch(
                prep,
                fg=eff_fg,
                bg=bg,
                card=card,
                light=self.is_light,
                raw_colors=raw_colors,
                font=self.font_arg,
                weight=self.weight_arg,
                optical=self.optical.enabled,
            )
        # Fallback to `ltx-render` if the standalone `tikz` tool is unavailable
        specs = [RenderSpec(code, True, True, dpi, eff_fg, self.preamble_hash) for code, dpi in items]
        glyphs_map, err_map = self.render_batch(specs)
        out_g: dict[int, list[RenderedGlyph]] = {}
        out_e: dict[int, str] = {}
        for idx, spec in enumerate(specs):
            key = spec_key(spec)
            gl = glyphs_map.get(key)
            if gl is not None:
                out_g[idx] = [gl]
            else:
                out_e[idx] = err_map.get(key, "TikZ render failed")
        return out_g, out_e

    def render_export(
        self,
        expr: str,
        *,
        display: bool,
        is_env: bool,
        dpi: int,
        fg: str | None = None,
        bg: str | None = None,
        card: bool = False,
        weight: float | None = None,
    ) -> tuple[Path | None, str | None]:
        return self.client.render_export(
            expr,
            display=display,
            is_env=is_env,
            dpi=dpi,
            fg=fg or self.fg,
            bg=bg,
            card=card,
            weight=weight,
            font=self.font_arg,
            optical=self.optical.enabled,
            preamble=self.preamble,
            no_cache=self.no_cache,
        )
