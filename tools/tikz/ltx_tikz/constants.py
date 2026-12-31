"""Constants, paths, defaults, and TeX allowlists for the standalone `tikz` tool."""

from __future__ import annotations

import re
from pathlib import Path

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
TIKZ_HISTORY_FILE = CACHE_DIR / "tikz_history"

RICH_VERSION = 4
TIKZ_CACHE_VERSION = 2

DEFAULT_FG = "#e3dcc8"
DEFAULT_BG = "#1a1e1c"
DEFAULT_ACCENT = "#8ec07c"
DEFAULT_FG_DARK = "#7d8b82"
DEFAULT_BORDER = "#3d5343"
DEFAULT_LIGHT_FG = "#1a1a1a"
DEFAULT_LIGHT_BG = "#ffffff"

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
    "amsmath", "amssymb", "amsfonts", "mathtools", "bm", "varwidth",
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
ENV_BEGIN_RE = re.compile(r"\\begin\{([A-Za-z*]+)\}")

UNSAFE_TEX_RE = re.compile(
    r"\\(?:write18|write|immediate|openin|openout|closein|closeout|"
    r"newwrite|newread|read|readline|input|@input|@@input|@iinput|"
    r"include|@include|InputIfFileExists|IfFileExists|"
    r"verbatiminput|VerbatimInput|BVerbatimInput|LVerbatimInput|"
    r"lstinputlisting|inputminted|includegraphics|pgfimage|pgfuseimage|pgfdeclareimage|"
    r"pgfplotstableread|import|subimport|subfile|"
    r"directlua|luaexec|latelua|pdffiledump|pdffilemoddate|pdffilesize|"
    r"pdfmdfivesum|pdfobj|pdfrefobj|pdfximage|pdfrefximage|pdfliteral|"
    r"pdfcatalog|pdfinfo|pdfnames|pdfpageattr|pdfpagesattr|pdfannot|pdfmapline|pdfmapfile|"
    r"pdfprimitive|primitive|scantokens|everyeof|special|catcode|csname|"
    r"UseName|@nameuse|makeatletter|ExplSyntaxOn|"
    r"usepackage|RequirePackage|documentclass|LoadClass)(?![A-Za-z@])"
    r"|\^\^(?:[0-9a-f]{2}|[\x40-\x7f])"
)
