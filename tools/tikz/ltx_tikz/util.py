"""Low-level helpers for ltx_tikz: lazy Pillow import, locks, PNG probes, and TeX guards."""

from __future__ import annotations

import os
import struct
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ltx_tikz.constants import UNSAFE_TEX_RE

if TYPE_CHECKING:
    from concurrent.futures import ThreadPoolExecutor

_image_mod: Any = None
_image_draw_mod: Any = None
_pil_lock = threading.Lock()


def new_pool(max_workers: int, prefix: str = "ltx-tikz") -> ThreadPoolExecutor:
    from concurrent.futures import ThreadPoolExecutor

    return ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix=prefix)


def get_pil() -> tuple[Any, Any]:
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


def check_unsafe(expr: str) -> str | None:
    m = UNSAFE_TEX_RE.search(expr)
    if m:
        return f"blocked unsafe TeX command: {m.group(0)}"
    return None


def is_escaped(text: str, pos: int) -> bool:
    n = 0
    i = pos - 1
    while i >= 0 and text[i] == "\\":
        n += 1
        i -= 1
    return (n % 2) == 1
