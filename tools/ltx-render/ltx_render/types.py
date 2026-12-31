"""Core rendering data types, delimiter stripping, and preview document wrapping."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from ltx_render.constants import ENV_BEGIN_RE, MATH_ENVS, RICH_VERSION, VERSION
from ltx_render.util import sanitize_expr

TAG_CMD_RE = re.compile(r"\\tag\*?\s*\{")
_UNESCAPED_DOLLAR_RE = re.compile(r"(?<!\\)(?:\\\\)*\$")
_UNESCAPED_DD_RE = re.compile(r"(?<!\\)(?:\\\\)*\$\$")
_UNESCAPED_RBRACK_RE = re.compile(r"(?<!\\)(?:\\\\)*\\\]")
_UNESCAPED_RPAREN_RE = re.compile(r"(?<!\\)(?:\\\\)*\\\)")


def _ends_escaped(s: str, token_pos: int) -> bool:
    n = 0
    i = token_pos - 1
    while i >= 0 and s[i] == "\\":
        n += 1
        i -= 1
    return (n % 2) == 1


def _is_single_math_env(s: str) -> bool:
    em = ENV_BEGIN_RE.match(s)
    if not (em and em.group(1) in MATH_ENVS):
        return False
    env = em.group(1)
    begin_tok = f"\\begin{{{env}}}"
    end_tok = f"\\end{{{env}}}"
    if not s.endswith(end_tok):
        return False
    depth = 1
    pos = em.end()
    n = len(s)
    while pos < n and depth > 0:
        nb = s.find(begin_tok, pos)
        while nb != -1 and _ends_escaped(s, nb):
            nb = s.find(begin_tok, nb + 1)
        ne = s.find(end_tok, pos)
        while ne != -1 and _ends_escaped(s, ne):
            ne = s.find(end_tok, ne + 1)
        if ne == -1:
            return False
        if nb != -1 and nb < ne:
            depth += 1
            pos = nb + len(begin_tok)
        else:
            depth -= 1
            pos = ne + len(end_tok)
    return depth == 0 and pos == n


@dataclass(frozen=True)
class RenderSpec:
    expr: str
    display: bool
    is_env: bool
    dpi: int
    fg: str
    preamble_hash: str


@dataclass(frozen=True)
class RenderedGlyph:
    png_path: Path
    w: int
    h: int
    depth: int       # pixels below baseline (from dvipng, 0 for pdflatex)
    height: int      # pixels above baseline
    has_baseline: bool


def spec_key(spec: RenderSpec) -> str:
    payload = f"v{VERSION}-r{RICH_VERSION}|{spec.display}|{spec.is_env}|{spec.dpi}|{spec.fg}|{spec.preamble_hash}|{spec.expr}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def wrap_preview(spec: RenderSpec) -> str:
    expr = sanitize_expr(spec.expr)
    if spec.is_env:
        return f"\\begin{{preview}}\\begin{{varwidth}}{{44em}}{expr}\n\\end{{varwidth}}\\end{{preview}}"
    if spec.display:
        if TAG_CMD_RE.search(expr):
            return (
                f"\\begin{{preview}}\\begin{{varwidth}}{{44em}}"
                f"\\begin{{equation*}}{expr}\n\\end{{equation*}}\\end{{varwidth}}\\end{{preview}}"
            )
        return f"\\begin{{preview}}$\\displaystyle {expr}\n$\\end{{preview}}"
    return f"\\begin{{preview}}${expr}\n$\\end{{preview}}"


def strip_outer_delims(expr: str) -> tuple[str, bool | None, bool]:
    """If expr is a single wrapped LaTeX span, return (inner, forced_display, is_env)."""
    s = expr.strip()
    if s.startswith("$$") and s.endswith("$$") and len(s) > 4 and not _ends_escaped(s, len(s) - 2):
        inner = s[2:-2].strip()
        if not _UNESCAPED_DD_RE.search(inner):
            return inner, True, _is_single_math_env(inner)
    if s.startswith(r"\[") and s.endswith(r"\]") and len(s) > 4 and not _ends_escaped(s, len(s) - 2):
        inner = s[2:-2].strip()
        if not _UNESCAPED_RBRACK_RE.search(inner):
            return inner, True, _is_single_math_env(inner)
    if s.startswith(r"\(") and s.endswith(r"\)") and len(s) > 4 and not _ends_escaped(s, len(s) - 2):
        inner = s[2:-2].strip()
        if not _UNESCAPED_RPAREN_RE.search(inner):
            return inner, False, False
    if (
        s.startswith("$")
        and s.endswith("$")
        and len(s) > 2
        and not s.startswith("$$")
        and not _ends_escaped(s, len(s) - 1)
    ):
        inner = s[1:-1]
        if not _UNESCAPED_DOLLAR_RE.search(inner):
            return inner.strip(), False, False
    if _is_single_math_env(s):
        return s, True, True
    return s, None, False
