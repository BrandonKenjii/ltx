"""Shared constants, paths, defaults, TeX allowlists, and regexes for ltx."""

from __future__ import annotations

import re
from pathlib import Path

VERSION = 2
HOME = Path.home()
THEME_DIR = HOME / ".config" / "theme"
USER_PREAMBLE = HOME / ".config" / "ltx" / "preamble.tex"
CACHE_DIR = HOME / ".cache" / "ltx"
IMG_CACHE_DIR = CACHE_DIR / "img"
PDF_CACHE_DIR = CACHE_DIR / "pdf"
LAYER_CACHE_DIR = CACHE_DIR / "layers"
PLOT_CACHE_DIR = CACHE_DIR / "plots"
FMT_DIR = CACHE_DIR / "fmt"
RENDER_DIR = CACHE_DIR / "renders"
HISTORY_FILE = CACHE_DIR / "history"
TIKZ_HISTORY_FILE = CACHE_DIR / "tikz_history"

RICH_VERSION = 3
TIKZ_CACHE_VERSION = 1
FONT_CACHE_VERSION = 1

MCP_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
MCP_SERVER_VERSION = "1.0.0"
MCP_MAX_SOURCE_LEN = 50_000
MCP_HISTORY_LIMIT = 50

DEFAULT_FG = "#e3dcc8"
DEFAULT_BG = "#1a1e1c"
DEFAULT_ACCENT = "#8ec07c"
DEFAULT_FG_DARK = "#7d8b82"
DEFAULT_BORDER = "#3d5343"
DEFAULT_LIGHT_FG = "#1a1a1a"
DEFAULT_LIGHT_BG = "#ffffff"

# JetBrainsMono baseline fraction inside cell height (tuned for cell_height 108%)
BASELINE_RATIO = 0.77
MAX_INLINE_MATH_LEN = 2000
MAX_INLINE_HEIGHT_RATIO = 1.65  # taller inline spans (e.g. matrices) auto-promote
MAX_INLINE_ROWS = 1

BASE_PACKAGES = "amsmath,amssymb,amsfonts,mathtools,bm"
BASE_PACKAGES_NO_AMSSYMB = "amsmath,amsfonts,mathtools,bm"
DEFAULT_TIKZ_LIBS = ("arrows.meta", "positioning", "calc")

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

PRELOADED_RICH_PACKAGES = frozenset({
    "amsmath", "amssymb", "amsfonts", "mathtools", "bm",
    "xcolor", "cancel", "tikz", "tikz-cd", "pgf", "standalone", "inputenc",
})
SAFE_TIKZ_PACKAGES = PRELOADED_RICH_PACKAGES | frozenset({
    "pgfplots", "circuitikz", "forest", "tikz-3dplot", "tikz-qtree",
    "tikz-network", "tikzsymbols", "tkz-euclide", "tkz-base", "tkz-fct",
    "tkz-graph", "tkz-berge", "chemfig", "stmaryrd", "mathrsfs", "dsfont",
    "bbm", "nicefrac", "siunitx", "physics", "ulem", "contour", "array",
    "booktabs", "multirow", "colortbl", "ifthen", "xstring", "relsize",
    "pifont", "fontenc", "lmodern",
})

TIKZ_LIB_RE = re.compile(r"^[A-Za-z0-9._-]+$")
PKG_OPTS_RE = re.compile(r"^[A-Za-z0-9_.,=\s+-]*$")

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

RICH_TEX_RE = re.compile(
    r"\\(?:begin\{(?:tikzcd|tikzpicture|pgfpicture|circuitikz|forest|"
    r"axis|semilogxaxis|semilogyaxis|loglogaxis|polaraxis|groupplot)\}|"
    r"tikz|cancel|bcancel|xcancel|cancelto|"
    r"color|textcolor|colorbox|fcolorbox|pagecolor|definecolor|"
    r"rotatebox|scalebox|resizebox|reflectbox|includegraphics|"
    r"usetikzlibrary|pgf|addplot|ctikzset|forestset|tdplot|tkz|chemfig)"
)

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

UNICODE_MATH_MAP = str.maketrans({
    "\u2212": "-",            # minus sign
    "\u00d7": r" \times ",    # multiplication sign
    "\u00b7": r" \cdot ",     # middle dot
    "\u2264": r" \le ",       # <=
    "\u2265": r" \ge ",       # >=
    "\u2260": r" \ne ",       # !=
    "\u2248": r" \approx ",
    "\u2261": r" \equiv ",
    "\u221e": r" \infty ",
    "\u2192": r" \to ",
    "\u21d2": r" \Rightarrow ",
    "\u21d4": r" \Leftrightarrow ",
    "\u2208": r" \in ",
    "\u2209": r" \notin ",
    "\u2282": r" \subset ",
    "\u2286": r" \subseteq ",
    "\u222a": r" \cup ",
    "\u2229": r" \cap ",
    "\u2205": r" \emptyset ",
    "\u2200": r" \forall ",
    "\u2203": r" \exists ",
    "\u00b1": r" \pm ",
    "\u2213": r" \mp ",
    "\u2026": r" \dots ",
    "\u22ef": r" \cdots ",
})

ENV_BEGIN_RE = re.compile(r"\\begin\{([A-Za-z*]+)\}")

UNSAFE_TEX_RE = re.compile(
    r"\\(?:write18|write|immediate|openin|openout|closein|closeout|"
    r"newwrite|newread|read|readline|input|@@input|include|InputIfFileExists|"
    r"IfFileExists|verbatiminput|lstinputlisting|includegraphics|"
    r"directlua|luaexec|latelua|pdffiledump|pdffilemoddate|pdffilesize|"
    r"pdfmdfivesum|pdfobj|pdfximage|special|catcode|csname|usepackage|"
    r"RequirePackage|documentclass|LoadClass)\b"
)
