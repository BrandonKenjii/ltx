"""Backwards-compatible `ltx --worker` NDJSON proxy forwarding to `ltx-render` and `tikz`."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from pathlib import Path

from ltx_cli.render_client import find_tool_bin


class _ChildWorker:
    def __init__(self, name: str, cmd: list[str], on_reply: object, env: dict[str, str] | None = None) -> None:
        self.name = name
        self._cmd = cmd
        self._on_reply = on_reply
        self._env = env
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._reader: threading.Thread | None = None

    def _start(self) -> subprocess.Popen[bytes]:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        proc = subprocess.Popen(
            self._cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=sys.stderr,
            env=self._env,
        )
        self._proc = proc
        self._reader = threading.Thread(target=self._pump_stdout, args=(proc,), name=f"ltx-proxy-{self.name}", daemon=True)
        self._reader.start()
        return proc

    def _pump_stdout(self, proc: subprocess.Popen[bytes]) -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            if line.strip():
                self._on_reply(line)  # type: ignore[operator]

    def forward(self, raw_line: bytes) -> str | None:
        with self._lock:
            try:
                proc = self._start()
                assert proc.stdin is not None
                proc.stdin.write(raw_line if raw_line.endswith(b"\n") else raw_line + b"\n")
                proc.stdin.flush()
                return None
            except OSError as exc:
                return f"failed to forward to {self.name}: {exc}"

    def close(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
            reader = self._reader
            self._reader = None
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                proc.kill()
        if reader is not None:
            reader.join(timeout=2.0)


def run_worker_proxy(
    extra_preamble_path: Path | None,
    *,
    no_cache: bool,
    rebuild_fmt: bool,
    default_font: str = "auto",
    default_weight: float | None = None,
    default_optical: bool = True,
) -> int:
    """Proxy legacy `ltx --worker` requests to standalone `ltx-render --worker` and `tikz --worker`."""
    send_lock = threading.Lock()
    out_stream = sys.stdout.buffer
    closed = threading.Event()

    def write_raw(line: bytes) -> None:
        if closed.is_set():
            return
        with send_lock:
            if closed.is_set():
                return
            try:
                out_stream.write(line if line.endswith(b"\n") else line + b"\n")
                out_stream.flush()
            except BrokenPipeError:
                closed.set()

    def send_json(payload: object) -> None:
        write_raw((json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))

    common_flags: list[str] = ["--worker"]
    if extra_preamble_path is not None:
        common_flags.extend(["--preamble", str(extra_preamble_path)])
    if no_cache:
        common_flags.append("--no-cache")
    if rebuild_fmt:
        common_flags.append("--rebuild-fmt")
    if default_font and default_font != "auto":
        common_flags.extend(["--font", default_font])
    if default_weight is not None:
        common_flags.extend(["--weight", str(default_weight)])
    if not default_optical:
        common_flags.append("--no-optical")

    render_bin = find_tool_bin("ltx-render", "LTX_RENDER_BIN", "ltx-render/bin/ltx-render")
    tikz_bin = find_tool_bin("tikz", "LTX_TIKZ_BIN", "tikz/bin/tikz")

    latex_worker = _ChildWorker("ltx-render", [render_bin, *common_flags], write_raw) if render_bin else None
    tikz_worker = _ChildWorker("tikz", [tikz_bin, *common_flags], write_raw) if tikz_bin else None
    import os

    typst_env = os.environ.copy()
    pkg_root = str(Path(__file__).resolve().parents[1])
    typst_env["PYTHONPATH"] = f"{pkg_root}{os.pathsep}{typst_env['PYTHONPATH']}" if typst_env.get("PYTHONPATH") else pkg_root
    typst_flags = ["--typst", "--worker"] + (["--no-cache"] if no_cache else []) + (["--weight", str(default_weight)] if default_weight is not None else [])
    typst_worker = _ChildWorker("typst", [sys.executable, "-m", "ltx_cli", *typst_flags], write_raw, env=typst_env)

    try:
        for raw_line in sys.stdin.buffer:
            if closed.is_set():
                break
            text = raw_line.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            try:
                msg = json.loads(text)
            except json.JSONDecodeError:
                send_json({"id": None, "ok": False, "error": "parse error"})
                continue
            if not isinstance(msg, dict):
                send_json({"id": None, "ok": False, "error": "invalid request"})
                continue
            req_id = msg.get("id")
            op = msg.get("op")
            if not isinstance(op, str):
                send_json({"id": req_id, "ok": False, "error": "missing op"})
                continue
            if op == "ping":
                send_json({"id": req_id, "ok": True})
                continue
            if op == "tikz":
                if tikz_worker is None:
                    send_json({"id": req_id, "ok": False, "error": "tikz executable not found"})
                    continue
                err = tikz_worker.forward(raw_line)
                if err:
                    send_json({"id": req_id, "ok": False, "error": err})
                continue
            if op == "typst":
                if typst_worker is None:
                    send_json({"id": req_id, "ok": False, "error": "ltx executable not found"})
                    continue
                err = typst_worker.forward(raw_line)
                if err:
                    send_json({"id": req_id, "ok": False, "error": err})
                continue
            if op in ("latex", "batch", "slots", "font_info", "rebuild_fmt", "clear_cache"):
                if latex_worker is None:
                    send_json({"id": req_id, "ok": False, "error": "ltx-render executable not found"})
                    continue
                err = latex_worker.forward(raw_line)
                if err:
                    send_json({"id": req_id, "ok": False, "error": err})
                continue
            send_json({"id": req_id, "ok": False, "error": f"unknown op: {op}"})
    except (KeyboardInterrupt, BrokenPipeError):
        closed.set()
        return 0
    finally:
        if latex_worker is not None:
            latex_worker.close()
        if tikz_worker is not None:
            tikz_worker.close()
        if typst_worker is not None:
            typst_worker.close()
    return 0
