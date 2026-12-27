"""Core rendering data types, delimiter stripping, and preview document wrapping."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from ltx_render.constants import ENV_BEGIN_RE, MATH_ENVS, VERSION
from ltx_render.util import sanitize_expr

_TAG_CMD_RE = re.compile(r"\\tag\*?\s*\{")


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
    payload = f"v{VERSION}|{spec.display}|{spec.is_env}|{spec.dpi}|{spec.fg}|{spec.preamble_hash}|{spec.expr}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def wrap_preview(spec: RenderSpec) -> str:
    expr = sanitize_expr(spec.expr)
    if spec.is_env:
        return f"\\begin{{preview}}\\begin{{varwidth}}{{44em}}{expr}\\end{{varwidth}}\\end{{preview}}"
    if spec.display:
        if _TAG_CMD_RE.search(expr):
            return f"\\begin{{preview}}\\begin{{varwidth}}{{44em}}\\begin{{equation*}}{expr}\\end{{equation*}}\\end{{varwidth}}\\end{{preview}}"
        return f"\\begin{{preview}}$\\displaystyle {expr}$\\end{{preview}}"
    return f"\\begin{{preview}}${expr}$\\end{{preview}}"


def strip_outer_delims(expr: str) -> tuple[str, bool | None, bool]:
    """If expr is a single wrapped LaTeX span, return (inner, forced_display, is_env)."""
    s = expr.strip()
    if s.startswith("$$") and s.endswith("$$") and len(s) > 4:
        return s[2:-2].strip(), True, False
    if s.startswith(r"\[") and s.endswith(r"\]") and len(s) > 4:
        return s[2:-2].strip(), True, False
    if s.startswith(r"\(") and s.endswith(r"\)") and len(s) > 4:
        return s[2:-2].strip(), False, False
    if s.startswith("$") and s.endswith("$") and len(s) > 2 and not s.startswith("$$"):
        if "$" not in s[1:-1].replace(r"\$", ""):
            return s[1:-1].strip(), False, False
    em = ENV_BEGIN_RE.match(s)
    if em and em.group(1) in MATH_ENVS and s.endswith(f"\\end{{{em.group(1)}}}"):
        return s, True, True
    return s, None, False
