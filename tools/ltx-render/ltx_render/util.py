"""Low-level helpers for ltx-render: lazy Pillow import, locks, PNG probes, and TeX guards."""

from __future__ import annotations

import os
import struct
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ltx_render.constants import ALL_DIAGRAM_ENVS, ENV_BEGIN_RE, RICH_TEX_RE, UNICODE_MATH_MAP, UNSAFE_TEX_RE

if TYPE_CHECKING:
    from concurrent.futures import ThreadPoolExecutor

_image_mod: Any = None
_image_draw_mod: Any = None
_pil_lock = threading.Lock()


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
    if env_val.isdigit() and int(env_val) > 0:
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


def named_lock(table: dict[str, threading.Lock], guard: threading.Lock, name: str) -> threading.Lock:
    """Return a per-key lock, pruning idle entries once the table grows past 512."""
    with guard:
        lk = table.get(name)
        if lk is None:
            if len(table) > 512:
                for k in list(table):
                    if not table[k].locked():
                        del table[k]
            lk = threading.Lock()
            table[name] = lk
        return lk


def atomic_tmp(directory: Path, stem: str, ext: str) -> Path:
    return directory / f".{stem}.{os.getpid()}.{threading.get_ident()}.{ext}"


def safe_tex_env() -> dict[str, str]:
    env = os.environ.copy()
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


def needs_rich_engine(expr: str, is_env: bool) -> bool:
    if is_env:
        em = ENV_BEGIN_RE.match(expr)
        if em and em.group(1) in ALL_DIAGRAM_ENVS:
            return True
    return bool(RICH_TEX_RE.search(expr))
