"""Shared constants, paths, defaults, and scanner patterns for ltx / texcat / texmd."""

from __future__ import annotations

import re
from pathlib import Path

HOME = Path.home()
THEME_DIR = HOME / ".config" / "theme"
CACHE_DIR = HOME / ".cache" / "ltx"
HISTORY_FILE = CACHE_DIR / "history"

DEFAULT_FG = "#e3dcc8"
DEFAULT_BG = "#1a1e1c"
DEFAULT_ACCENT = "#8ec07c"
DEFAULT_FG_DARK = "#7d8b82"
DEFAULT_BORDER = "#3d5343"
DEFAULT_LIGHT_BG = "#ffffff"

BASELINE_RATIO = 0.77
MAX_INLINE_MATH_LEN = 2000
MAX_INLINE_HEIGHT_RATIO = 1.65
EXPORT_DPI = 600
TARGET_COMPOSITE_CELL_PX = 64.0

MATH_FONT_NAMES = (
    "cm", "mlmodern", "stix2", "newpx", "mathpazo",
    "newtx", "mathptmx", "euler", "sfmath", "sansmath",
)

TIKZ_ENVS = frozenset({
    "tikzpicture", "tikzcd", "pgfpicture", "circuitikz", "forest",
})
PGFPLOTS_ENVS = frozenset({
    "axis", "semilogxaxis", "semilogyaxis", "loglogaxis", "polaraxis", "groupplot",
})
ALL_DIAGRAM_ENVS = TIKZ_ENVS | PGFPLOTS_ENVS

MATH_ENVS = frozenset({
    "equation", "equation*",
    "align", "align*",
    "alignat", "alignat*",
    "gather", "gather*",
    "multline", "multline*",
    "flalign", "flalign*",
    "eqnarray", "eqnarray*",
    "displaymath",
    "cd", "CD",
}) | ALL_DIAGRAM_ENVS

ANSI_RE = re.compile(
    r"\x1b(?:"
    r"\[[0-?]*[ -/]*[@-~]"             # CSI
    r"|\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC
    r"|_[^\x1b]*\x1b\\"                # APC (e.g. existing Kitty graphics)
    r"|P[^\x1b]*\x1b\\"                # DCS
    r"|[@-Z\\-_]"                      # 2-byte escape
    r")"
)
SGR_RE = re.compile(r"\x1b\[[0-9;:]*m")

ENV_BEGIN_RE = re.compile(r"\\begin\{([A-Za-z*]+)\}")
