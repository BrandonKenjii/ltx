"""Theme palette loading (with mtime caching) and hex/ANSI color helpers."""

from __future__ import annotations

import re
import threading
from pathlib import Path

from ltx_cli.constants import (
    DEFAULT_ACCENT,
    DEFAULT_BG,
    DEFAULT_BORDER,
    DEFAULT_FG,
    DEFAULT_FG_DARK,
    THEME_DIR,
)

_THEME_LINE_RE = re.compile(r'^([A-Z0-9_]+)="(#[0-9a-fA-F]{6})"')
_HEX_CHARS = frozenset("0123456789abcdefABCDEF")

_cache_lock = threading.Lock()
_cache_sig: tuple[object, ...] | None = None
_cache_val: dict[str, str] | None = None


def _stat_sig(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _default_palette() -> dict[str, str]:
    return {
        "FG": DEFAULT_FG,
        "BG": DEFAULT_BG,
        "ACCENT": DEFAULT_ACCENT,
        "FG_DARK": DEFAULT_FG_DARK,
        "BG_SELECTED": DEFAULT_BORDER,
    }


def load_theme() -> dict[str, str]:
    """Read the active ~/.config/theme palette, caching by file mtime and size."""
    global _cache_sig, _cache_val
    cur_file = THEME_DIR / "current"
    cur_sig = _stat_sig(cur_file)
    if cur_sig is None:
        return _default_palette()

    with _cache_lock:
        cached_sig = _cache_sig
        cached_val = _cache_val
    if cached_sig is not None and cached_val is not None and cached_sig[0] == cur_sig:
        conf_path = cached_sig[1]
        if isinstance(conf_path, Path) and _stat_sig(conf_path) == cached_sig[2]:
            return dict(cached_val)

    pal = _default_palette()
    try:
        slug = cur_file.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return pal

    conf = THEME_DIR / "themes" / f"{slug}.conf"
    conf_sig = _stat_sig(conf)
    if conf_sig is not None:
        try:
            for line in conf.read_text(encoding="utf-8", errors="ignore").splitlines():
                m = _THEME_LINE_RE.match(line.strip())
                if m and m.group(1) in pal:
                    pal[m.group(1)] = m.group(2)
        except OSError:
            return pal

    with _cache_lock:
        _cache_sig = (cur_sig, conf, conf_sig)
        _cache_val = dict(pal)
    return pal


def normalize_hex(value: str) -> str:
    v = value.strip().lstrip("#")
    if len(v) == 3 and all(c in _HEX_CHARS for c in v):
        v = "".join(c * 2 for c in v)
    if len(v) != 6 or not all(c in _HEX_CHARS for c in v):
        raise ValueError(f"Invalid hex color: {value!r}")
    return f"#{v.lower()}"


def hex_to_rgb(h: str) -> tuple[int, int, int]:
    v = h.lstrip("#")
    return int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16)


def is_dark_hex(h: str) -> bool:
    r, g, b = hex_to_rgb(h)
    return (0.2126 * r + 0.7152 * g + 0.0722 * b) < 140


def ansi_fg(h: str) -> str:
    r, g, b = hex_to_rgb(h)
    return f"\x1b[38;2;{r};{g};{b}m"


def ansi_bg(h: str) -> str:
    r, g, b = hex_to_rgb(h)
    return f"\x1b[48;2;{r};{g};{b}m"


def build_ansi_palette(theme: dict[str, str] | None = None, *, is_light: bool = False) -> dict[str, str]:
    """Build shared ANSI styling escapes for Markdown and Typst terminal renderers."""
    pal = theme or load_theme()
    acc_hex = pal.get("ACCENT", DEFAULT_ACCENT)
    dim_hex = pal.get("FG_DARK", DEFAULT_FG_DARK)
    bg_sel_hex = pal.get("BG_SELECTED", DEFAULT_BORDER)

    acc = ansi_fg(acc_hex)
    dim = ansi_fg(dim_hex)
    code_fg = ansi_fg("#b31d28" if is_light else "#e69875")
    code_bg = ansi_bg("#eef0f4" if is_light else bg_sel_hex)
    h1_fg = ansi_fg("#ffffff" if is_dark_hex(acc_hex) else "#1a1a1a")
    h1_bg = ansi_bg(acc_hex)
    return {
        "acc": acc,
        "dim": dim,
        "code_sgr": f"{code_fg}{code_bg}",
        "h1_fg": h1_fg,
        "h1_bg": h1_bg,
        "rst": "\x1b[0m",
    }
