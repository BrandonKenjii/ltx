"""Terminal capability detection, ANSI/column tracking, Kitty protocol, and clipboard."""

from __future__ import annotations

import base64
import fcntl
import os
import shutil
import struct
import subprocess
import sys
import termios
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from ltx.constants import ANSI_RE, CACHE_DIR, SGR_RE


@dataclass(frozen=True)
class TermMetrics:
    rows: int
    cols: int
    cw: int
    ch: int
    is_kitty: bool


def detect_kitty(force: bool = False) -> bool:
    if force:
        return True
    if not sys.stdout.isatty():
        return False
    term = os.environ.get("TERM", "")
    if term == "dumb":
        return False
    if term in ("xterm-kitty", "kitty") or os.environ.get("KITTY_WINDOW_ID"):
        return True
    return False


def get_term_metrics(force_kitty: bool = False) -> TermMetrics:
    """Query terminal grid dimensions and pixel cell size via TIOCGWINSZ."""
    rows, cols, xpx, ypx = 36, 120, 0, 0
    fds: list[int] = []
    tty_fd: int | None = None
    for stream in (sys.stdout, sys.stderr, sys.stdin):
        try:
            if stream.isatty():
                fds.append(stream.fileno())
        except Exception:
            pass
    if not fds:
        try:
            tty_fd = os.open("/dev/tty", os.O_RDONLY)
            fds.append(tty_fd)
        except OSError:
            pass
    try:
        for fd in fds:
            try:
                buf = fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\x00" * 8)
                r, c, x, y = struct.unpack("HHHH", buf)
                if r > 0 and c > 0:
                    rows, cols = r, c
                if x > 0 and y > 0:
                    xpx, ypx = x, y
                    break
            except OSError:
                continue
    finally:
        if tty_fd is not None:
            os.close(tty_fd)

    if xpx > 0 and ypx > 0 and cols > 0 and rows > 0:
        cw = max(4, round(xpx / cols))
        ch = max(8, round(ypx / rows))
    else:
        # Sensible fallback for 12pt JetBrainsMono at 1.5x scale (108% cell height)
        cw, ch = 15, 34

    return TermMetrics(rows=rows, cols=cols, cw=cw, ch=ch, is_kitty=detect_kitty(force_kitty))


def char_display_width(ch: str) -> int:
    if not ch or ch in ("\n", "\r"):
        return 0
    cat = unicodedata.category(ch)
    if cat in ("Mn", "Me", "Cf", "Cc") or unicodedata.combining(ch):
        return 0
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 2
    cp = ord(ch)
    if 0x1F300 <= cp <= 0x1FAFF or 0x2600 <= cp <= 0x27BF or 0x231A <= cp <= 0x23FF:
        return 2
    return 1


def strip_ansi_with_map(raw: str) -> tuple[str, list[int]]:
    """Strip ANSI escape sequences, returning (plain, idx_map).

    idx_map[i] is the starting char index in `raw` of `plain[i]`, with
    len(idx_map) == len(plain) + 1 and idx_map[-1] == len(raw).
    """
    plain_parts: list[str] = []
    idx_map: list[int] = []
    pos = 0
    for m in ANSI_RE.finditer(raw):
        start, end = m.span()
        if start > pos:
            plain_parts.append(raw[pos:start])
            idx_map.extend(range(pos, start))
        pos = end
    if pos < len(raw):
        plain_parts.append(raw[pos:])
        idx_map.extend(range(pos, len(raw)))
    idx_map.append(len(raw))
    return "".join(plain_parts), idx_map


def extract_sgr(raw: str) -> str:
    return "".join(SGR_RE.findall(raw))


def _advance_plain_col(seg: str, col: int, term_cols: int) -> int:
    for ch in seg:
        if ch == "\n" or ch == "\r":
            col = 0
        elif ch == "\t":
            col = ((col // 8) + 1) * 8
        else:
            col += char_display_width(ch)
        if col >= term_cols and term_cols > 0:
            col %= term_cols
    return col


def advance_col(raw: str, col: int, term_cols: int) -> int:
    pos = 0
    for m in ANSI_RE.finditer(raw):
        s, e = m.span()
        if s > pos:
            col = _advance_plain_col(raw[pos:s], col, term_cols)
        pos = e
    if pos < len(raw):
        col = _advance_plain_col(raw[pos:], col, term_cols)
    return col


def kitty_image_seq(png_bytes: bytes, cols: int, rows: int) -> str:
    """Encode PNG bytes as a chunked Kitty graphics protocol transmit-and-display sequence."""
    b64 = base64.b64encode(png_bytes).decode("ascii")
    chunk_size = 4096
    parts: list[str] = []
    total = len(b64)
    offset = 0
    first = True
    while offset < total:
        chunk = b64[offset : offset + chunk_size]
        offset += chunk_size
        more = 1 if offset < total else 0
        if first:
            parts.append(f"\x1b_Ga=T,f=100,t=d,q=2,c={cols},r={rows},m={more};{chunk}\x1b\\")
            first = False
        else:
            parts.append(f"\x1b_Gm={more};{chunk}\x1b\\")
    return "".join(parts)


def copy_png_to_clipboard(png_bytes: bytes) -> bool:
    wl_copy = shutil.which("wl-copy")
    if wl_copy:
        try:
            res = subprocess.run(
                [wl_copy, "-t", "image/png"],
                input=png_bytes,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
            return res.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False
    xclip = shutil.which("xclip")
    if xclip:
        try:
            res = subprocess.run(
                [xclip, "-selection", "clipboard", "-t", "image/png"],
                input=png_bytes,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
            return res.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False
    return False


@contextmanager
def readline_history(history_file: Path, max_entries: int = 500) -> Iterator[None]:
    """Load readline history on entry and persist it on exit if readline is available."""
    try:
        import readline

        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        if history_file.is_file():
            readline.read_history_file(history_file)
        readline.set_history_length(max_entries)
    except Exception:
        readline = None
    try:
        yield
    finally:
        if readline is not None:
            try:
                readline.write_history_file(history_file)
            except OSError:
                pass
