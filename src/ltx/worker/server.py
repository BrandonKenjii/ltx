"""Concurrent NDJSON stdio loop for the persistent ltx render worker (`ltx --worker`)."""

from __future__ import annotations

import io
import json
import os
import select
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

from ltx.util import compile_workers, new_pool
from ltx.worker.handlers import (
    handle_render_latex_batch,
    handle_render_tikz,
    parse_request,
)

if TYPE_CHECKING:
    from concurrent.futures import ThreadPoolExecutor


class _LineReader:
    """Buffered NDJSON stdin reader with optional select() timeout for micro-batching."""

    def __init__(self, stream: BinaryIO) -> None:
        self._stream = stream
        self.raw_buf = bytearray()
        self.deferred: deque[bytes] = deque()
        self._eof = False
        try:
            self._fd: int | None = stream.fileno()
        except (AttributeError, OSError, io.UnsupportedOperation):
            self._fd = None

    def read_line(self, timeout: float | None) -> bytes | None:
        if self._fd is None:
            if timeout is not None:
                return None
            ln = self._stream.readline()
            return ln if ln else None
        while True:
            nl = self.raw_buf.find(b"\n")
            if nl != -1:
                ln = bytes(self.raw_buf[: nl + 1])
                del self.raw_buf[: nl + 1]
                return ln
            if self._eof:
                if self.raw_buf:
                    ln = bytes(self.raw_buf)
                    self.raw_buf.clear()
                    return ln
                return None
            try:
                r, _, _ = select.select([self._fd], [], [], timeout)
            except (InterruptedError, OSError, ValueError):
                return None
            if not r:
                return None
            try:
                chunk = os.read(self._fd, 65536)
            except InterruptedError:
                continue
            except OSError:
                self._eof = True
                return None
            if not chunk:
                self._eof = True
                continue
            self.raw_buf.extend(chunk)

    def pop_line(self, timeout: float | None) -> bytes | None:
        if self.deferred:
            return self.deferred.popleft()
        return self.read_line(timeout)


def _try_parse_latex_line(raw: bytes) -> tuple[tuple[object, dict[str, object]] | None, bool]:
    """Return ((req_id, args), False) for op='latex', (None, True) on invalid JSON, else (None, False)."""
    text = raw.decode("utf-8", errors="replace").strip()
    if not text:
        return None, False
    try:
        msg = json.loads(text)
    except json.JSONDecodeError:
        return None, True
    rid, op, args, err = parse_request(msg)
    if err is None and op == "latex" and args is not None:
        return (rid, args), False
    return None, False


def _collect_latex_batch(
    reader: _LineReader, first_id: object, first_args: dict[str, object]
) -> list[tuple[object, dict[str, object]]]:
    """Micro-batch back-to-back latex requests into one latex+dvipng run."""
    batch: list[tuple[object, dict[str, object]]] = [(first_id, first_args)]
    for _ in range(len(reader.deferred)):
        if len(batch) >= 64:
            break
        nxt = reader.deferred.popleft()
        if not nxt.strip():
            continue
        parsed, _ = _try_parse_latex_line(nxt)
        if parsed is not None:
            batch.append(parsed)
        else:
            reader.deferred.append(nxt)

    deadline = time.monotonic() + 0.004
    while len(batch) < 64:
        wait_s = max(0.0, deadline - time.monotonic())
        nxt = reader.read_line(wait_s)
        if not nxt:
            break
        if not nxt.strip():
            continue
        parsed, bad_json = _try_parse_latex_line(nxt)
        if parsed is not None:
            batch.append(parsed)
        else:
            reader.deferred.append(nxt)
            if bad_json or (wait_s == 0.0 and b"\n" not in reader.raw_buf):
                break
    return batch


def run_worker(
    extra_preamble_path: Path | None,
    *,
    no_cache: bool,
    rebuild_fmt: bool,
    default_font: str = "auto",
    default_weight: float | None = None,
    default_optical: bool = True,
) -> int:
    """Serve latex and tikz render requests concurrently over NDJSON stdio."""
    reader = _LineReader(sys.stdin.buffer)
    out_stream = sys.stdout.buffer
    orig_stdout = sys.stdout
    state: dict[str, object] = {
        "rebuild_latex": rebuild_fmt,
        "rebuild_rich": rebuild_fmt,
        "default_font": default_font,
        "default_weight": default_weight,
        "default_optical": default_optical,
        "_lock": threading.Lock(),
    }
    send_lock = threading.Lock()
    closed = threading.Event()
    pool: ThreadPoolExecutor | None = None

    def get_pool() -> ThreadPoolExecutor:
        nonlocal pool
        if pool is None:
            pool = new_pool(compile_workers(8), prefix="ltx-worker")
        return pool

    def send(payload: object) -> None:
        if closed.is_set():
            return
        line = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        with send_lock:
            if closed.is_set():
                return
            try:
                out_stream.write(line)
                out_stream.flush()
            except BrokenPipeError:
                closed.set()

    def emit_reply(req_id: object, reply: dict[str, object]) -> None:
        send({"id": req_id, **reply})

    def run_latex_batch(batch: list[tuple[object, dict[str, object]]]) -> None:
        sent_ids: set[int] = set()

        def _emit(idx: object, res: dict[str, object]) -> None:
            i = int(idx)  # type: ignore[arg-type]
            sent_ids.add(i)
            emit_reply(batch[i][0], res)

        try:
            indexed_items = [(i, args) for i, (_, args) in enumerate(batch)]
            handle_render_latex_batch(indexed_items, extra_preamble_path, no_cache, state, _emit)
        except Exception as exc:
            for i, (rid, _) in enumerate(batch):
                if i not in sent_ids:
                    send({"id": rid, "ok": False, "error": str(exc)})

    def run_tikz_one(req_id: object, args: dict[str, object]) -> None:
        try:
            emit_reply(req_id, handle_render_tikz(args, extra_preamble_path, no_cache, state))
        except Exception as exc:
            send({"id": req_id, "ok": False, "error": str(exc)})

    # Keep stdout strictly reserved for NDJSON responses while renderers run
    sys.stdout = sys.stderr
    try:
        while not closed.is_set():
            raw_line = reader.pop_line(None)
            if not raw_line:
                break
            text = raw_line.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            try:
                msg = json.loads(text)
            except json.JSONDecodeError:
                send({"id": None, "ok": False, "error": "parse error"})
                continue

            req_id, op, args, err = parse_request(msg)
            if err is not None:
                send(err)
                continue
            if op == "ping":
                send({"id": req_id, "ok": True})
            elif op == "tikz" and args is not None:
                get_pool().submit(run_tikz_one, req_id, args)
            elif op == "latex" and args is not None:
                batch = _collect_latex_batch(reader, req_id, args)
                get_pool().submit(run_latex_batch, batch)
    except (KeyboardInterrupt, BrokenPipeError):
        closed.set()
        return 0
    finally:
        if pool is not None:
            pool.shutdown(wait=not closed.is_set(), cancel_futures=closed.is_set())
        sys.stdout = orig_stdout
    return 0
