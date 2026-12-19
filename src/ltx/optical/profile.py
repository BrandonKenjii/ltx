"""Optical DPI/weight profile resolution and alpha-gamma stroke compensation."""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass
from typing import Any

from ltx.constants import BASELINE_RATIO
from ltx.optical.fonts import AUTO_FONT_ORDER, MATH_FONTS, MathFont, available_math_fonts
from ltx.optical.term_font import DEFAULT_TERM_FONT, TermFontMetrics, load_term_font_metrics
from ltx.util import clamp, get_pil

_lut_lock = threading.Lock()
_weight_luts: dict[int, list[int]] = {}


@dataclass(frozen=True)
class OpticalProfile:
    font: MathFont
    term: TermFontMetrics
    inline_dpi_factor: float
    display_dpi_factor: float
    weight: float
    baseline_ratio: float
    enabled: bool = True

    def inline_dpi(self, cell_height: float, scale: float = 1.0) -> int:
        return max(72, min(600, round(self.inline_dpi_factor * cell_height * scale)))

    def display_dpi(self, cell_height: float, scale: float = 1.0) -> int:
        return max(96, min(600, round(self.display_dpi_factor * cell_height * scale)))


def _select_math_font(
    font_arg: str | None, avail: set[str], term: TermFontMetrics, optical: bool
) -> tuple[MathFont | None, str | None]:
    fname = (font_arg or "auto").strip().lower()
    if fname == "auto":
        if not optical or term.stroke_ratio <= 0.072:
            return MATH_FONTS["cm"], None
        cands = [MATH_FONTS[n] for n in AUTO_FONT_ORDER if n in avail]
        chosen = min(cands, key=lambda mf: (abs(mf.stroke_ratio - term.stroke_ratio), AUTO_FONT_ORDER.index(mf.name)))
        return chosen, None

    mf = MATH_FONTS.get(fname)
    if mf is None:
        opts = ", ".join(("auto", *MATH_FONTS.keys()))
        return None, f"unknown math font {font_arg!r} (valid: {opts})"
    if fname not in avail:
        missing = ", ".join(mf.probe)
        return None, f"math font {fname!r} is not installed (requires {missing})"
    return mf, None


def _compute_weight(weight_arg: float | None, term: TermFontMetrics, chosen: MathFont, is_light: bool) -> float:
    if weight_arg is not None:
        return round(clamp(weight_arg, 0.7, 2.0), 3)
    ratio = term.stroke_ratio / max(0.03, chosen.stroke_ratio)
    if ratio <= 1.05:
        return 1.0
    raw_w = 1.0 + 0.50 * math.log2(ratio)
    if is_light:
        return round(clamp(1.0 + (raw_w - 1.0) * 0.65, 1.0, 1.30), 2)
    return round(clamp(raw_w, 1.0, 1.50), 2)


def resolve_optical_profile(
    font_arg: str | None = "auto",
    weight_arg: float | None = None,
    *,
    optical: bool = True,
    is_light: bool = False,
) -> tuple[OpticalProfile | None, str | None]:
    """Resolve math font, optical DPI factors, stroke weight, and baseline ratio."""
    if weight_arg is not None and (not math.isfinite(weight_arg) or weight_arg < 0.7 or weight_arg > 2.0):
        return None, "weight must be between 0.7 and 2.0"

    avail = available_math_fonts()
    term = load_term_font_metrics() if optical else DEFAULT_TERM_FONT
    chosen, err = _select_math_font(font_arg, avail, term, optical)
    if err or chosen is None:
        return None, err

    if not optical:
        w = round(clamp(weight_arg, 0.7, 2.0), 3) if weight_arg is not None else 1.0
        return OpticalProfile(
            font=chosen,
            term=term,
            inline_dpi_factor=5.2,
            display_dpi_factor=6.5,
            weight=w,
            baseline_ratio=BASELINE_RATIO,
            enabled=False,
        ), None

    x_fac = term.x_ratio * 72.0 / chosen.x_pt
    cap_fac = term.cap_ratio * 72.0 / chosen.cap_pt
    inline_fac = clamp(0.65 * x_fac + 0.35 * cap_fac, 3.2, 8.0)
    display_fac = clamp(inline_fac * 1.25, 4.5, 9.5)
    w = _compute_weight(weight_arg, term, chosen, is_light)

    return OpticalProfile(
        font=chosen,
        term=term,
        inline_dpi_factor=inline_fac,
        display_dpi_factor=display_fac,
        weight=w,
        baseline_ratio=term.baseline_ratio,
        enabled=True,
    ), None


def format_font_info(opt: OpticalProfile, avail: set[str]) -> str:
    t = opt.term
    f = opt.font
    src = t.path or "fallback"
    return (
        f"terminal_font={t.family} ({src}, detected={t.detected})\n"
        f"cell_height_pct={t.cell_height_pct:g}% baseline_shift_pct={t.baseline_shift_pct:g}%\n"
        f"metrics: x_ratio={t.x_ratio:.3f} cap_ratio={t.cap_ratio:.3f} baseline_ratio={opt.baseline_ratio:.3f} stroke_ratio={t.stroke_ratio:.3f}\n"
        f"math_font={f.name} (x_pt={f.x_pt:.2f} cap_pt={f.cap_pt:.2f} stroke_ratio={f.stroke_ratio:.3f})\n"
        f"optical={opt.enabled} inline_dpi_factor={opt.inline_dpi_factor:.2f} display_dpi_factor={opt.display_dpi_factor:.2f} weight={opt.weight:.2f}\n"
        f"available_fonts={','.join(sorted(avail))}"
    )


def apply_stroke_weight(im: Any, weight: float) -> Any:
    """Apply subtle alpha-gamma weight compensation without altering RGB hues."""
    if abs(weight - 1.0) < 0.01:
        return im
    w = clamp(weight, 0.7, 2.0)
    key = round(w * 1000)
    with _lut_lock:
        lut = _weight_luts.get(key)
    if lut is None:
        inv = 1.0 / w
        lut = [min(255, max(0, round(255.0 * ((i / 255.0) ** inv)))) for i in range(256)]
        with _lut_lock:
            _weight_luts[key] = lut
    r, g, b, a = im.split()
    img_mod, _ = get_pil()
    return img_mod.merge("RGBA", (r, g, b, a.point(lut)))
