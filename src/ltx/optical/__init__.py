"""Optical font matching, terminal font measurement, and stroke-weight compensation."""

from __future__ import annotations

from ltx.optical.fonts import MATH_FONTS, MathFont, available_math_fonts
from ltx.optical.profile import (
    OpticalProfile,
    apply_stroke_weight,
    format_font_info,
    resolve_optical_profile,
)
from ltx.optical.term_font import DEFAULT_TERM_FONT, TermFontMetrics, load_term_font_metrics

__all__ = [
    "DEFAULT_TERM_FONT",
    "MATH_FONTS",
    "MathFont",
    "OpticalProfile",
    "TermFontMetrics",
    "apply_stroke_weight",
    "available_math_fonts",
    "format_font_info",
    "load_term_font_metrics",
    "resolve_optical_profile",
]
