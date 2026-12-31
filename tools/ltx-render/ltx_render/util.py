"""Low-level helpers for ltx-render: lazy Pillow import, locks, atomic IO, PNG probes, and TeX guards."""

from __future__ import annotations

import os
import shutil
import struct
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ltx_render.constants import (
    ALL_DIAGRAM_ENVS,
    ENV_BEGIN_RE,
    RICH_TEX_RE,
    UNICODE_MATH_MAP,
    UNSAFE_PREAMBLE_RE,
    UNSAFE_TEX_RE,
)

if TYPE_CHECKING:
    from concurrent.futures import ThreadPoolExecutor

_image_mod: Any = None
_image_draw_mod: Any = None
_pil_lock = threading.Lock()

_UNSAFE_TEX_ENV_VARS = (
    "TEXMFCNF",
    "TEXINPUTS",
    "TEXMFOUTPUT",
    "TEXMF_OUTPUT_DIRECTORY",
    "shell_escape",
    "shell_escape_commands",
)


def new_pool(max_workers: int, prefix: str = "ltx-render") -> ThreadPoolExecutor:
    """Create a thread pool while deferring `concurrent.futures` import until needed."""
    from concurrent.futures import ThreadPoolExecutor

    return ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix=prefix)


def get_pil() -> tuple[Any, Any]:
    """Lazily import Pillow so cache-hit and metadata paths skip import cost."""
    global _image_mod, _image_draw_mod
    if _image_mod is None or _image_draw_mod is None:
        with _pil_lock:
            if _image_mod is None or _image_draw_mod is None:
                from PIL import Image, ImageDraw

                _image_mod = Image
                _image_draw_mod = ImageDraw
    return _image_mod, _image_draw_mod


def png_size_bytes(data: bytes) -> tuple[int, int] | None:
    if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n":
        w, h = struct.unpack(">II", data[16:24])
        if w > 0 and h > 0:
            return w, h
    return None


def png_size_file(path: Path) -> tuple[int, int] | None:
    try:
        with open(path, "rb") as f:
            hdr = f.read(24)
        return png_size_bytes(hdr)
    except OSError:
        return None


def compile_workers(task_count: int = 8) -> int:
    env_val = os.environ.get("LTX_WORKERS", "").strip()
    if env_val.isascii() and env_val.isdigit() and int(env_val) > 0:
        cap = int(env_val)
    else:
        cap = min(8, os.cpu_count() or 1)
    return max(1, min(cap, max(1, task_count)))


def stat_sig(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def clamp(val: float, lo: float, hi: float) -> float:
    return lo if val < lo else (hi if val > hi else val)


@contextmanager
def keyed_lock(
    table: dict[str, tuple[threading.Lock, int]],
    guard: threading.Lock,
    name: str,
) -> Iterator[None]:
    """Acquire a reference-counted per-key lock that safely evicts when unreferenced."""
    with guard:
        entry = table.get(name)
        if entry is None:
            lk = threading.Lock()
            table[name] = (lk, 1)
        else:
            lk, count = entry
            table[name] = (lk, count + 1)
    lk.acquire()
    try:
        yield
    finally:
        lk.release()
        with guard:
            cur = table.get(name)
            if cur is not None:
                cur_lk, count = cur
                if count <= 1:
                    table.pop(name, None)
                else:
                    table[name] = (cur_lk, count - 1)


def atomic_tmp(directory: Path, stem: str, ext: str) -> Path:
    return directory / f".{stem}.{os.getpid()}.{threading.get_ident()}.{ext}"


def atomic_write_bytes(path: Path, data: bytes, stem: str | None = None, ext: str | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = atomic_tmp(path.parent, stem or path.stem, ext or (path.suffix.lstrip(".") or "tmp"))
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def atomic_write_text(path: Path, text: str, stem: str | None = None, ext: str | None = None) -> None:
    atomic_write_bytes(path, text.encode("utf-8"), stem=stem, ext=ext)


def atomic_copy(src: Path, dst: Path, stem: str | None = None, ext: str | None = None) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = atomic_tmp(dst.parent, stem or dst.stem, ext or (dst.suffix.lstrip(".") or "tmp"))
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def safe_tex_env() -> dict[str, str]:
    env = os.environ.copy()
    for var in _UNSAFE_TEX_ENV_VARS:
        env.pop(var, None)
    env["openout_any"] = "p"
    env["openin_any"] = "p"
    env["max_print_line"] = "10000"
    return env


def sanitize_expr(expr: str) -> str:
    return expr.translate(UNICODE_MATH_MAP).strip()


def is_diagram_expr(expr: str, is_env: bool) -> bool:
    if not is_env:
        return False
    em = ENV_BEGIN_RE.match(expr.strip())
    return bool(em and em.group(1) in ALL_DIAGRAM_ENVS)


def check_unsafe(expr: str) -> str | None:
    m = UNSAFE_TEX_RE.search(expr)
    if m:
        return f"blocked unsafe TeX command: {m.group(0)}"
    return None


def check_unsafe_preamble(preamble: str) -> str | None:
    if not preamble:
        return None
    m = UNSAFE_PREAMBLE_RE.search(preamble)
    if m:
        return f"blocked unsafe preamble command: {m.group(0)}"
    return None


def needs_rich_engine(expr: str) -> bool:
    return bool(RICH_TEX_RE.search(expr))
