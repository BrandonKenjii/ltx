"""Terminal cell-grid canvas placement and PNG card/transparent export."""

from __future__ import annotations

import io
import math
from typing import Any

from ltx.constants import BASELINE_RATIO, DEFAULT_BORDER, MAX_INLINE_HEIGHT_RATIO
from ltx.optical.profile import apply_stroke_weight
from ltx.render.types import RenderedGlyph
from ltx.terminal import TermMetrics
from ltx.theme import hex_to_rgb, is_dark_hex, load_theme
from ltx.util import get_pil


def _bg_rgba(bg_hex: str | None) -> tuple[int, int, int, int]:
    if not bg_hex:
        return (0, 0, 0, 0)
    return (*hex_to_rgb(bg_hex), 255)


def _encode_png(im: Any) -> bytes:
    buf = io.BytesIO()
    im.save(buf, format="PNG", compress_level=1, optimize=False)
    return buf.getvalue()


def _baseline_paste_y(canvas_h: int, im_h: int, glyph: RenderedGlyph, height: int, br: float, ch: float) -> int:
    if glyph.has_baseline:
        return max(0, min(canvas_h - im_h, round(br * ch) - height))
    return max(0, (canvas_h - im_h) // 2)


def layout_inline_glyph(
    glyph: RenderedGlyph,
    tm: TermMetrics,
    bg_hex: str | None = None,
    *,
    baseline_ratio: float | None = None,
    weight: float = 1.0,
) -> tuple[bytes, int, int, bool]:
    """Return (png_bytes, cols, rows, promoted_to_display) padded to exact cell multiples."""
    img_mod, _ = get_pil()
    with img_mod.open(glyph.png_path) as raw_im:
        im = raw_im.convert("RGBA")

    ch, cw = tm.ch, tm.cw
    max_w = max(cw * 2, (tm.cols - 2) * cw)
    pad_x = 2
    height = glyph.height

    # Auto-promote very tall inline expressions (e.g. matrices, displaystyle integrals)
    if im.height > ch * MAX_INLINE_HEIGHT_RATIO or im.width + pad_x * 2 > max_w:
        png, cols, rows = layout_display_glyph(glyph, tm, bg_hex=bg_hex, indent=2, weight=weight)
        return png, cols, rows, True

    im = apply_stroke_weight(im, weight)
    avail_h = max(8, ch - 2)
    if im.height > avail_h:
        ratio = avail_h / im.height
        im = im.resize(
            (max(1, round(im.width * ratio)), max(1, round(im.height * ratio))),
            img_mod.Resampling.LANCZOS,
        )
        height = round(height * ratio)

    cols = max(1, math.ceil((im.width + pad_x * 2) / cw))
    canvas_w, canvas_h = cols * cw, ch
    canvas = img_mod.new("RGBA", (canvas_w, canvas_h), _bg_rgba(bg_hex))
    br = BASELINE_RATIO if baseline_ratio is None else baseline_ratio
    paste_x = max(0, (canvas_w - im.width) // 2)
    paste_y = _baseline_paste_y(canvas_h, im.height, glyph, height, br, ch)
    canvas.alpha_composite(im, (paste_x, paste_y))
    return _encode_png(canvas), cols, 1, False


def layout_inline_cell_png(
    glyph: RenderedGlyph,
    cw: float,
    ch: float,
    *,
    bg_hex: str | None = None,
    baseline_ratio: float = BASELINE_RATIO,
    weight: float = 1.0,
) -> tuple[bytes, int, int] | None:
    """Pad an inline glyph onto an exact (cols*cw) x ch canvas aligned to the terminal baseline.

    Returns None when the glyph is too tall for a single row so callers can fall back to
    multi-row display placement without squashing tall matrices or integrals.
    """
    if cw <= 0 or ch < 8:
        return None
    img_mod, _ = get_pil()
    with img_mod.open(glyph.png_path) as raw_im:
        im = raw_im.convert("RGBA") if raw_im.mode != "RGBA" else raw_im.copy()

    height = glyph.height
    if im.height > ch * MAX_INLINE_HEIGHT_RATIO:
        return None

    im = apply_stroke_weight(im, weight)
    canvas_h = max(8, math.floor(ch))
    if im.height > canvas_h:
        ratio = max(8, canvas_h - 1) / im.height
        im = im.resize(
            (max(1, round(im.width * ratio)), max(1, round(im.height * ratio))),
            img_mod.Resampling.LANCZOS,
        )
        height = round(height * ratio)

    pad_x = 0 if im.width <= cw else 1
    cols = max(1, math.ceil((im.width + pad_x * 2 - 1e-6) / cw))
    canvas_w = max(im.width, math.floor(cols * cw))
    canvas = img_mod.new("RGBA", (canvas_w, canvas_h), _bg_rgba(bg_hex))
    paste_x = max(0, (canvas_w - im.width) // 2)
    paste_y = _baseline_paste_y(canvas_h, im.height, glyph, height, baseline_ratio, ch)
    canvas.alpha_composite(im, (paste_x, paste_y))
    return _encode_png(canvas), canvas_w, canvas_h


def measure_glyph_cells(
    glyph: RenderedGlyph,
    tm: TermMetrics,
    *,
    display: bool,
    indent: int = 2,
    center: bool = False,
    pad: tuple[int, int] = (6, 6),
    reserve_rows: int = 3,
) -> tuple[int, int, bool]:
    """Compute (cols, rows, promoted_to_display) without encoding a PNG."""
    cw, ch = tm.cw, tm.ch
    if not display:
        max_w = max(cw * 2, (tm.cols - 2) * cw)
        if glyph.h > ch * MAX_INLINE_HEIGHT_RATIO or glyph.w + 4 > max_w:
            c, r, _ = measure_glyph_cells(
                glyph, tm, display=True, indent=2, center=False, pad=pad, reserve_rows=reserve_rows,
            )
            return c, r, True
        avail_h = max(8, ch - 2)
        w = max(1, round(glyph.w * (avail_h / glyph.h))) if glyph.h > avail_h else glyph.w
        return max(1, (w + 4 + cw - 1) // cw), 1, False

    pad_x, pad_y = pad
    eff_indent = 0 if center else indent
    max_w = max(cw * 8, (tm.cols - eff_indent - 1) * cw - pad_x * 2)
    max_h = max(ch * 4, (tm.rows - reserve_rows) * ch - pad_y * 2)
    scale = min(1.0, max_w / max(1, glyph.w), max_h / max(1, glyph.h))
    w = max(1, round(glyph.w * scale)) if scale < 1.0 else glyph.w
    h = max(1, round(glyph.h * scale)) if scale < 1.0 else glyph.h
    return max(1, (w + pad_x * 2 + cw - 1) // cw), max(1, (h + pad_y * 2 + ch - 1) // ch), False


def layout_display_glyph(
    glyph: RenderedGlyph,
    tm: TermMetrics,
    bg_hex: str | None = None,
    indent: int = 2,
    pad: tuple[int, int] = (6, 6),
    reserve_rows: int = 3,
    *,
    weight: float = 1.0,
) -> tuple[bytes, int, int]:
    """Return (png_bytes, cols, rows) for a display math block fitted inside terminal width."""
    img_mod, _ = get_pil()
    with img_mod.open(glyph.png_path) as raw_im:
        im = raw_im.convert("RGBA")
    im = apply_stroke_weight(im, weight)

    cw, ch = tm.cw, tm.ch
    pad_x, pad_y = pad
    max_w = max(cw * 8, (tm.cols - indent - 1) * cw - pad_x * 2)
    max_h = max(ch * 4, (tm.rows - reserve_rows) * ch - pad_y * 2)

    scale = min(1.0, max_w / max(1, im.width), max_h / max(1, im.height))
    if scale < 1.0:
        im = im.resize(
            (max(1, round(im.width * scale)), max(1, round(im.height * scale))),
            img_mod.Resampling.LANCZOS,
        )

    cols = max(1, math.ceil((im.width + pad_x * 2) / cw))
    rows = max(1, math.ceil((im.height + pad_y * 2) / ch))
    canvas_w, canvas_h = cols * cw, rows * ch
    canvas = img_mod.new("RGBA", (canvas_w, canvas_h), _bg_rgba(bg_hex))
    canvas.alpha_composite(im, (max(0, (canvas_w - im.width) // 2), max(0, (canvas_h - im.height) // 2)))
    return _encode_png(canvas), cols, rows


def _make_card(img_mod: Any, draw_mod: Any, im: Any, bg_hex: str | None, theme: dict[str, str] | None) -> Any:
    pal = theme or load_theme()
    bg = bg_hex or pal["BG"]
    border = pal.get("BG_SELECTED", DEFAULT_BORDER) if is_dark_hex(bg) else "#d0d4dc"
    pad_x, pad_y = 32, 24
    cw, ch = im.width + pad_x * 2, im.height + pad_y * 2
    canvas = img_mod.new("RGBA", (cw, ch), (0, 0, 0, 0))
    draw_mod.Draw(canvas).rounded_rectangle(
        (1, 1, cw - 2, ch - 2),
        radius=18,
        fill=(*hex_to_rgb(bg), 255),
        outline=(*hex_to_rgb(border), 255),
        width=2,
    )
    canvas.alpha_composite(im, (pad_x, pad_y))
    return canvas


def render_export_png(
    glyph: RenderedGlyph,
    bg_hex: str | None = None,
    card: bool = False,
    theme: dict[str, str] | None = None,
    *,
    pad: int | None = None,
    crop: bool | None = None,
    weight: float = 1.0,
) -> bytes:
    if not card and not bg_hex and pad == 0 and abs(weight - 1.0) < 0.01 and (crop is False or not glyph.has_baseline):
        return glyph.png_path.read_bytes()
    img_mod, draw_mod = get_pil()
    with img_mod.open(glyph.png_path) as raw_im:
        im = raw_im.convert("RGBA") if raw_im.mode != "RGBA" else raw_im
        im.load()
        should_crop = glyph.has_baseline if crop is None else crop
        if should_crop:
            bbox = im.getbbox()
            if bbox:
                im = im.crop(bbox)
        im = apply_stroke_weight(im, weight)
        if card:
            out_im = _make_card(img_mod, draw_mod, im, bg_hex, theme)
        elif bg_hex:
            p = 20 if pad is None else max(0, pad)
            canvas = img_mod.new("RGBA", (im.width + p * 2, im.height + p * 2), _bg_rgba(bg_hex))
            canvas.alpha_composite(im, (p, p))
            out_im = canvas
        else:
            p = 8 if pad is None else max(0, pad)
            if p == 0:
                out_im = im
            else:
                canvas = img_mod.new("RGBA", (im.width + p * 2, im.height + p * 2), (0, 0, 0, 0))
                canvas.alpha_composite(im, (p, p))
                out_im = canvas
        return _encode_png(out_im)
