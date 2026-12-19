"""Core rendering data types and preview document wrapping."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from ltx.constants import VERSION
from ltx.util import sanitize_expr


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
        return f"\\begin{{preview}}$\\displaystyle {expr}$\\end{{preview}}"
    return f"\\begin{{preview}}${expr}$\\end{{preview}}"
