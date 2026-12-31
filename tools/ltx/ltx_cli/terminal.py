"""Terminal capability detection, ANSI/column tracking, Kitty protocol, and clipboard."""

from __future__ import annotations

import base64
import fcntl
import hashlib
import os
import shutil
import signal
import struct
import subprocess
import sys
import termios
import tty
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from ltx_cli.constants import ANSI_RE, SGR_RE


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
    """Strip ANSI escape sequences, returning (plain, idx_map)."""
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
            if term_cols > 0 and col >= term_cols:
                col %= term_cols
        else:
            dw = char_display_width(ch)
            if term_cols > 0 and dw > 0 and col + dw > term_cols:
                col = dw if dw < term_cols else 0
            else:
                col += dw
                if term_cols > 0 and col >= term_cols:
                    col %= term_cols
    return col


def clip_ansi_line(line: str, max_cols: int) -> str:
    """Clip an ANSI-styled line to at most `max_cols` visible cells, preserving escapes."""
    if max_cols <= 0 or not line:
        return ""
    out: list[str] = []
    col = 0
    pos = 0
    clipped = False
    n = len(line)
    while pos < n:
        m = ANSI_RE.search(line, pos)
        text_end = m.start() if m else n
        if text_end > pos:
            for ch in line[pos:text_end]:
                if ch in ("\r", "\n"):
                    continue
                if ch == "\t":
                    step = 8 - (col % 8)
                    if col + step > max_cols:
                        clipped = True
                        break
                    out.append(" " * step)
                    col += step
                    continue
                dw = char_display_width(ch)
                if dw == 0:
                    if not clipped and col > 0:
                        out.append(ch)
                    continue
                if col + dw > max_cols:
                    clipped = True
                    break
                out.append(ch)
                col += dw
            if clipped:
                break
        if m is None:
            break
        out.append(m.group(0))
        pos = m.end()
    res = "".join(out)
    if clipped and "\x1b[" in res:
        res += "\x1b[0m"
    return res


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


# Official Kitty Unicode placeholder row/column/MSB diacritics (297 entries).
_KITTY_PLACEHOLDER = "\U0010EEEE"
_KITTY_ID_MSB = 0x4C  # 'L' namespace byte to avoid colliding with ltx.nvim/snacks.image
_KITTY_DIACRITICS: tuple[str, ...] = tuple(
    chr(int(hx, 16))
    for hx in (
        "0305,030D,030E,0310,0312,033D,033E,033F,0346,034A,034B,034C,0350,0351,0352,0357,"
        "035B,0363,0364,0365,0366,0367,0368,0369,036A,036B,036C,036D,036E,036F,0483,0484,"
        "0485,0486,0487,0592,0593,0594,0595,0597,0598,0599,059C,059D,059E,059F,05A0,05A1,"
        "05A8,05A9,05AB,05AC,05AF,05C4,0610,0611,0612,0613,0614,0615,0616,0617,0657,0658,"
        "0659,065A,065B,065D,065E,06D6,06D7,06D8,06D9,06DA,06DB,06DC,06DF,06E0,06E1,06E2,"
        "06E4,06E7,06E8,06EB,06EC,0730,0732,0733,0735,0736,073A,073D,073F,0740,0741,0743,"
        "0745,0747,0749,074A,07EB,07EC,07ED,07EE,07EF,07F0,07F1,07F3,0816,0817,0818,0819,"
        "081B,081C,081D,081E,081F,0820,0821,0822,0823,0825,0826,0827,0829,082A,082B,082C,"
        "082D,0951,0953,0954,0F82,0F83,0F86,0F87,135D,135E,135F,17DD,193A,1A17,1A75,1A76,"
        "1A77,1A78,1A79,1A7A,1A7B,1A7C,1B6B,1B6D,1B6E,1B6F,1B70,1B71,1B72,1B73,1CD0,1CD1,"
        "1CD2,1CDA,1CDB,1CE0,1DC0,1DC1,1DC3,1DC4,1DC5,1DC6,1DC7,1DC8,1DC9,1DCB,1DCC,1DD1,"
        "1DD2,1DD3,1DD4,1DD5,1DD6,1DD7,1DD8,1DD9,1DDA,1DDB,1DDC,1DDD,1DDE,1DDF,1DE0,1DE1,"
        "1DE2,1DE3,1DE4,1DE5,1DE6,1DFE,20D0,20D1,20D4,20D5,20D6,20D7,20DB,20DC,20E1,20E7,"
        "20E9,20F0,2CEF,2CF0,2CF1,2DE0,2DE1,2DE2,2DE3,2DE4,2DE5,2DE6,2DE7,2DE8,2DE9,2DEA,"
        "2DEB,2DEC,2DED,2DEE,2DEF,2DF0,2DF1,2DF2,2DF3,2DF4,2DF5,2DF6,2DF7,2DF8,2DF9,2DFA,"
        "2DFB,2DFC,2DFD,2DFE,2DFF,A66F,A67C,A67D,A6F0,A6F1,A8E0,A8E1,A8E2,A8E3,A8E4,A8E5,"
        "A8E6,A8E7,A8E8,A8E9,A8EA,A8EB,A8EC,A8ED,A8EE,A8EF,A8F0,A8F1,AAB0,AAB2,AAB3,AAB7,"
        "AAB8,AABE,AABF,AAC1,FE20,FE21,FE22,FE23,FE24,FE25,FE26,10A0F,10A38,1D185,1D186,"
        "1D187,1D188,1D189,1D1AA,1D1AB,1D1AC,1D1AD,1D242,1D243,1D244"
    ).split(",")
)
_KITTY_MAX_GRID = len(_KITTY_DIACRITICS)


def active_fg_sgr(text: str) -> str:
    """Return the last active foreground SGR sequence in `text`, or '' if default."""
    fg = ""
    for m in SGR_RE.finditer(text):
        params = m.group(0)[2:-1]
        if not params:
            fg = ""
            continue
        tokens = params.split(";")
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if ":" in tok:
                sub = tok.split(":")
                try:
                    head = int(sub[0] or "0")
                except ValueError:
                    i += 1
                    continue
                if head == 38:
                    fg = f"\x1b[{tok}m"
                i += 1
                continue
            try:
                code = int(tok or "0")
            except ValueError:
                i += 1
                continue
            if code in (0, 39):
                fg = ""
            elif 30 <= code <= 37 or 90 <= code <= 97:
                fg = f"\x1b[{code}m"
            elif code == 38 and i + 1 < len(tokens):
                try:
                    mode = int(tokens[i + 1])
                except ValueError:
                    i += 1
                    continue
                if mode == 5 and i + 2 < len(tokens):
                    fg = f"\x1b[38;5;{tokens[i + 2]}m"
                    i += 2
                elif mode == 2 and i + 4 < len(tokens):
                    fg = f"\x1b[38;2;{tokens[i + 2]};{tokens[i + 3]};{tokens[i + 4]}m"
                    i += 4
            i += 1
    return fg


def kitty_image_id(png_bytes: bytes, cols: int, rows: int) -> tuple[int, int]:
    """Return (full_32bit_id, low_24bit_id) derived deterministically from PNG content and grid size."""
    digest = hashlib.blake2b(png_bytes + f":{cols}x{rows}".encode("ascii"), digest_size=3).digest()
    low24 = int.from_bytes(digest, "big") or 1
    return (_KITTY_ID_MSB << 24) | low24, low24


def kitty_placeholder_grid(
    low24: int,
    cols: int,
    rows: int,
    *,
    pad_cols: int = 0,
    restore_fg: str = "",
) -> str:
    """Build a Kitty Unicode placeholder grid (`U+10EEEE`) that reflows with terminal text."""
    c_max = max(1, min(_KITTY_MAX_GRID, cols))
    r_max = max(1, min(_KITTY_MAX_GRID, rows))
    r_c = (low24 >> 16) & 0xFF
    g_c = (low24 >> 8) & 0xFF
    b_c = low24 & 0xFF
    msb_d = _KITTY_DIACRITICS[_KITTY_ID_MSB]
    fg_seq = f"\x1b[38;2;{r_c};{g_c};{b_c}m"
    end_seq = f"\x1b[39m{restore_fg}"
    pad = " " * max(0, pad_cols)
    out_rows: list[str] = []
    for row in range(r_max):
        rd = _KITTY_DIACRITICS[row]
        cells = "".join(f"{_KITTY_PLACEHOLDER}{rd}{_KITTY_DIACRITICS[col]}{msb_d}" for col in range(c_max))
        out_rows.append(f"{pad}{fg_seq}{cells}{end_seq}")
    return "\n".join(out_rows)


def _encode_kitty_chunks(png_bytes: bytes, first_header: str) -> str:
    """Chunk base64-encoded PNG data into Kitty graphics APC escape sequences."""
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
            parts.append(f"\x1b_G{first_header},m={more};{chunk}\x1b\\")
            first = False
        else:
            parts.append(f"\x1b_Gm={more};{chunk}\x1b\\")
    return "".join(parts)


def kitty_image_seq(
    png_bytes: bytes,
    cols: int,
    rows: int,
    *,
    pad_cols: int = 0,
    restore_fg: str = "",
    sent_ids: set[int] | None = None,
    use_placeholders: bool | None = None,
) -> str:
    """Encode PNG bytes for Kitty.

    Single-row inline images (and `tmux` / overlay redraws) use Unicode placeholders (`U=1`)
    so they reflow with surrounding text. Multi-row display images in normal scrollback use
    classic direct placement (`a=T`) so narrowing the terminal never wraps/tears rows apart.
    """
    c_max = max(1, min(_KITTY_MAX_GRID, cols))
    r_max = max(1, min(_KITTY_MAX_GRID, rows))
    if use_placeholders is None:
        use_placeholders = r_max == 1 or bool(os.environ.get("TMUX"))

    if not use_placeholders:
        pad = " " * max(0, pad_cols)
        seq = _encode_kitty_chunks(png_bytes, f"a=T,f=100,t=d,q=2,c={c_max},r={r_max}")
        return f"{pad}{seq}"

    full_id, low24 = kitty_image_id(png_bytes, c_max, r_max)
    prefix = ""
    if sent_ids is None or full_id not in sent_ids:
        prefix = _encode_kitty_chunks(
            png_bytes,
            f"a=T,U=1,C=1,f=100,t=d,q=2,i={full_id},c={c_max},r={r_max}",
        )
        if sent_ids is not None:
            sent_ids.add(full_id)
    grid = kitty_placeholder_grid(low24, c_max, r_max, pad_cols=pad_cols, restore_fg=restore_fg)
    return f"{prefix}{grid}"


def copy_png_to_clipboard(png_bytes: bytes) -> bool:
    if os.environ.get("WAYLAND_DISPLAY"):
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
                if res.returncode == 0:
                    return True
            except (OSError, subprocess.TimeoutExpired):
                pass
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
            if res.returncode == 0:
                return True
        except (OSError, subprocess.TimeoutExpired):
            pass
    return False


@contextmanager
def cbreak_tty_with_winch(*, watch_winch: bool = True) -> Iterator[tuple[int, int]]:
    """Open `/dev/tty` in cbreak mode with an optional non-blocking SIGWINCH wakeup pipe."""
    tfd = os.open("/dev/tty", os.O_RDONLY)
    old_attrs: list[object] | None = None
    r_pipe = w_pipe = -1
    prev_handler = None
    try:
        old_attrs = termios.tcgetattr(tfd)
        if watch_winch:
            r_pipe, w_pipe = os.pipe()
            os.set_blocking(r_pipe, False)
            os.set_blocking(w_pipe, False)

            def _on_winch(_signum: int, _frame: object) -> None:
                try:
                    os.write(w_pipe, b"\x01")
                except OSError:
                    pass

            prev_handler = signal.signal(signal.SIGWINCH, _on_winch)
        tty.setcbreak(tfd)
        yield tfd, r_pipe
    finally:
        if prev_handler is not None:
            signal.signal(signal.SIGWINCH, prev_handler)
        for fd in (r_pipe, w_pipe):
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
        if old_attrs is not None:
            try:
                termios.tcsetattr(tfd, termios.TCSADRAIN, old_attrs)
            except termios.error:
                pass
        try:
            os.close(tfd)
        except OSError:
            pass


@contextmanager
def readline_history(history_file: Path, max_entries: int = 500) -> Iterator[None]:
    """Load readline history on entry and persist it on exit if readline is available."""
    try:
        import readline

        history_file.parent.mkdir(parents=True, exist_ok=True)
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
