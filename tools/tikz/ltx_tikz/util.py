"""Low-level helpers for ltx_tikz: lazy Pillow import, locks, atomic IO, preambles, and TeX guards."""

from __future__ import annotations

import os
import shutil
import struct
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ltx_tikz.constants import UNSAFE_TEX_RE, USER_PREAMBLE

if TYPE_CHECKING:
    from concurrent.futures import ThreadPoolExecutor

_image_mod: Any = None
_image_draw_mod: Any = None
_pil_lock = threading.Lock()

_preamble_lock = threading.Lock()
_preamble_sig: tuple[object, ...] | None = None
_preamble_val = ""

_UNSAFE_TEX_ENV_VARS = (
    "TEXMFCNF",
    "TEXINPUTS",
    "TEXMFOUTPUT",
    "TEXMF_OUTPUT_DIRECTORY",
    "shell_escape",
    "shell_escape_commands",
)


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


def prune_cache_dir(directory: Path, max_files: int) -> None:
    try:
        files = [p for p in directory.iterdir() if p.is_file() and not p.name.startswith(".")]
        if len(files) <= max_files:
            return
        timed: list[tuple[float, Path]] = []
        for p in files:
            try:
                timed.append((p.stat().st_mtime, p))
            except OSError:
                continue
        if len(timed) <= max_files:
            return
        timed.sort(key=lambda item: item[0])
        for _, p in timed[: len(timed) - max_files]:
            p.unlink(missing_ok=True)
    except OSError:
        pass


def load_preamble_files(extra_path: Path | None, *, font_preamble: str = "", cached: bool = False) -> str:
    """Load user preamble + optional extra preamble file (optionally mtime-cached)."""
    global _preamble_sig, _preamble_val
    sig = (
        font_preamble.strip(),
        stat_sig(USER_PREAMBLE),
        extra_path,
        stat_sig(extra_path) if extra_path is not None else None,
    )
    if cached:
        with _preamble_lock:
            if _preamble_sig == sig:
                return _preamble_val
    parts: list[str] = []
    if font_preamble.strip():
        parts.append(font_preamble.strip())
    if sig[1] is not None:
        try:
            parts.append(USER_PREAMBLE.read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            pass
    if extra_path is not None and sig[3] is not None:
        try:
            parts.append(extra_path.read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            pass
    val = "\n".join(p.strip() for p in parts if p.strip())
    if cached:
        with _preamble_lock:
            _preamble_sig = sig
            _preamble_val = val
    return val


def is_vector_path(path: Path | None) -> bool:
    return path is not None and path.suffix.lower() in (".pdf", ".svg")


def auto_dpi(cell_height: int, scale: float) -> int:
    return max(96, min(600, round(6.5 * cell_height * scale)))


def safe_tex_env() -> dict[str, str]:
    env = os.environ.copy()
    for var in _UNSAFE_TEX_ENV_VARS:
        env.pop(var, None)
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
