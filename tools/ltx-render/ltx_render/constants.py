"""Shared constants, paths, defaults, TeX allowlists, and regexes for ltx-render."""

from __future__ import annotations

import re
from pathlib import Path

VERSION = 2
HOME = Path.home()
THEME_DIR = HOME / ".config" / "theme"
USER_PREAMBLE = HOME / ".config" / "ltx" / "preamble.tex"
CACHE_DIR = HOME / ".cache" / "ltx"
IMG_CACHE_DIR = CACHE_DIR / "img"
FMT_DIR = CACHE_DIR / "fmt"
RENDER_DIR = CACHE_DIR / "renders"

RICH_VERSION = 4
SLOT_CACHE_VERSION = 1
FONT_CACHE_VERSION = 1

DEFAULT_FG = "#e3dcc8"
DEFAULT_BG = "#1a1e1c"
DEFAULT_ACCENT = "#8ec07c"
DEFAULT_FG_DARK = "#7d8b82"
DEFAULT_BORDER = "#3d5343"
DEFAULT_LIGHT_FG = "#1a1a1a"
DEFAULT_LIGHT_BG = "#ffffff"

# JetBrainsMono baseline fraction inside cell height (tuned for cell_height 108%)
BASELINE_RATIO = 0.77
MAX_INLINE_HEIGHT_RATIO = 1.65

BASE_PACKAGES = "amsmath,amssymb,amsfonts,mathtools,bm"
BASE_PACKAGES_NO_AMSSYMB = "amsmath,amsfonts,mathtools,bm"
ALLOWED_BASE_PACKAGES = frozenset({BASE_PACKAGES, BASE_PACKAGES_NO_AMSSYMB})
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
    "amsmath", "amssymb", "amsfonts", "mathtools", "bm", "varwidth",
    "xcolor", "cancel", "tikz", "tikz-cd", "pgf", "standalone", "inputenc",
})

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

_DIAGRAM_ENVS_ALT = "|".join(sorted(ALL_DIAGRAM_ENVS))

RICH_TEX_RE = re.compile(
    rf"\\(?:begin\{{(?:{_DIAGRAM_ENVS_ALT})\}}|"
    r"tikz|cancel|bcancel|xcancel|cancelto|"
    r"color|textcolor|colorbox|fcolorbox|pagecolor|definecolor|colorlet|"
    r"rotatebox|scalebox|resizebox|reflectbox|"
    r"usetikzlibrary|pgf|addplot|ctikzset|forestset|tdplot|tkz|chemfig|Tree(?![A-Za-z]))"
)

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

_DANGEROUS_CORE_CMDS = (
    r"write18|write|immediate|openin|openout|closein|closeout|"
    r"newwrite|newread|read|readline|input|@input|@@input|@iinput|"
    r"include|@include|InputIfFileExists|IfFileExists|"
    r"verbatiminput|VerbatimInput|BVerbatimInput|LVerbatimInput|"
    r"lstinputlisting|inputminted|includegraphics|pgfimage|pgfuseimage|pgfdeclareimage|"
    r"pgfplotstableread|import|subimport|subfile|"
    r"directlua|luaexec|latelua|pdffiledump|pdffilemoddate|pdffilesize|"
    r"pdfmdfivesum|pdfobj|pdfrefobj|pdfximage|pdfrefximage|pdfliteral|"
    r"pdfcatalog|pdfinfo|pdfnames|pdfpageattr|pdfpagesattr|pdfannot|pdfmapline|pdfmapfile|"
    r"pdfprimitive|primitive|scantokens|everyeof|special|catcode|csname|"
    r"UseName|@nameuse|makeatletter|ExplSyntaxOn"
)

UNSAFE_TEX_RE = re.compile(
    rf"\\(?:{_DANGEROUS_CORE_CMDS}|usepackage|RequirePackage|documentclass|LoadClass)(?![A-Za-z@])"
    r"|\^\^(?:[0-9a-f]{2}|[\x40-\x7f])"
)

# Preambles may include legitimate \usepackage declarations, but must still block
# file/shell I/O, Lua escapes, lexer manipulation, raw PDF injection, and class changes.
UNSAFE_PREAMBLE_RE = re.compile(
    rf"\\(?:{_DANGEROUS_CORE_CMDS}|RequirePackage|documentclass|LoadClass)(?![A-Za-z@])"
    r"|\^\^(?:[0-9a-f]{2}|[\x40-\x7f])"
)
