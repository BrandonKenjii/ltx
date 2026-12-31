"""Terminal cell-grid canvas placement for PNG glyphs produced by `ltx-render`."""

from __future__ import annotations

import io
import math
import threading
from typing import Any

from ltx_cli.constants import BASELINE_RATIO, DEFAULT_BORDER, MAX_INLINE_HEIGHT_RATIO
from ltx_cli.render_client import RenderedGlyph
from ltx_cli.terminal import TermMetrics
from ltx_cli.theme import hex_to_rgb, is_dark_hex, load_theme

_image_mod: Any = None
_image_draw_mod: Any = None
_pil_lock = threading.Lock()
_lut_lock = threading.Lock()
_weight_luts: dict[int, list[int]] = {}


def get_pil() -> tuple[Any, Any]:
    """Lazily import Pillow."""
    global _image_mod, _image_draw_mod
    if _image_mod is None or _image_draw_mod is None:
        with _pil_lock:
            if _image_mod is None or _image_draw_mod is None:
                from PIL import Image, ImageDraw

                _image_mod = Image
                _image_draw_mod = ImageDraw
    return _image_mod, _image_draw_mod


def _clamp(val: float, lo: float, hi: float) -> float:
    return lo if val < lo else (hi if val > hi else val)


def apply_stroke_weight(im: Any, weight: float) -> Any:
    """Apply subtle alpha-gamma weight compensation without altering RGB hues."""
    if abs(weight - 1.0) < 0.01:
        return im
    w = _clamp(weight, 0.7, 2.0)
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


def _layout_display_image(
    im: Any,
    tm: TermMetrics,
    bg_hex: str | None = None,
    indent: int = 2,
    pad: tuple[int, int] = (6, 6),
    reserve_rows: int = 3,
    *,
    weight: float = 1.0,
) -> tuple[bytes, int, int]:
    img_mod, _ = get_pil()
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


def layout_inline_glyph(
    glyph: RenderedGlyph,
    tm: TermMetrics,
    bg_hex: str | None = None,
    *,
    baseline_ratio: float | None = None,
    weight: float = 1.0,
    allow_promote: bool = True,
    max_cols: int | None = None,
    indent: int = 2,
    center: bool = True,
) -> tuple[bytes, int, int, bool]:
    """Return (png_bytes, cols, rows, promoted_to_display) padded to exact cell multiples."""
    img_mod, _ = get_pil()
    with img_mod.open(glyph.png_path) as raw_im:
        im = raw_im.convert("RGBA")

    ch, cw = tm.ch, tm.cw
    max_w = max(cw * 2, (tm.cols - 2) * cw)
    pad_x = 2
    height = glyph.height

    if allow_promote and (im.height > ch * MAX_INLINE_HEIGHT_RATIO or im.width + pad_x * 2 > max_w):
        png, cols, rows = _layout_display_image(
            im, tm, bg_hex=bg_hex, indent=0 if center else indent, weight=weight,
        )
        return png, cols, rows, True

    im = apply_stroke_weight(im, weight)
    avail_h = max(8, ch - 2)
    cap_w = max(cw - pad_x * 2, max_cols * cw - pad_x * 2) if max_cols is not None else max_w - pad_x * 2
    ratio = 1.0
    if im.height > avail_h:
        ratio = min(ratio, avail_h / im.height)
    if im.width > cap_w:
        ratio = min(ratio, cap_w / im.width)
    if ratio < 1.0:
        im = im.resize(
            (max(1, round(im.width * ratio)), max(1, round(im.height * ratio))),
            img_mod.Resampling.LANCZOS,
        )
        height = round(height * ratio)

    cols = max(1, math.ceil((im.width + pad_x * 2) / cw))
    if max_cols is not None:
        cols = min(cols, max(1, max_cols))
    canvas_w, canvas_h = cols * cw, ch
    canvas = img_mod.new("RGBA", (canvas_w, canvas_h), _bg_rgba(bg_hex))
    br = BASELINE_RATIO if baseline_ratio is None else baseline_ratio
    paste_x = max(0, (canvas_w - im.width) // 2)
    paste_y = _baseline_paste_y(canvas_h, im.height, glyph, height, br, ch)
    canvas.alpha_composite(im, (paste_x, paste_y))
    return _encode_png(canvas), cols, 1, False


def measure_glyph_cells(
    glyph: RenderedGlyph,
    tm: TermMetrics,
    *,
    display: bool,
    indent: int = 2,
    center: bool = True,
    pad: tuple[int, int] = (6, 6),
    reserve_rows: int = 3,
    allow_promote: bool = True,
    max_cols: int | None = None,
) -> tuple[int, int, bool]:
    """Compute (cols, rows, promoted_to_display) without encoding a PNG."""
    cw, ch = tm.cw, tm.ch
    if not display:
        max_w = max(cw * 2, (tm.cols - 2) * cw)
        if allow_promote and (glyph.h > ch * MAX_INLINE_HEIGHT_RATIO or glyph.w + 4 > max_w):
            c, r, _ = measure_glyph_cells(
                glyph, tm, display=True, indent=indent, center=center, pad=pad, reserve_rows=reserve_rows,
            )
            return c, r, True
        avail_h = max(8, ch - 2)
        cap_w = max(cw - 4, max_cols * cw - 4) if max_cols is not None else max_w - 4
        ratio = 1.0
        if glyph.h > avail_h:
            ratio = min(ratio, avail_h / max(1, glyph.h))
        if glyph.w > cap_w:
            ratio = min(ratio, cap_w / max(1, glyph.w))
        w = max(1, round(glyph.w * ratio)) if ratio < 1.0 else glyph.w
        cols = max(1, (w + 4 + cw - 1) // cw)
        if max_cols is not None:
            cols = min(cols, max(1, max_cols))
        return cols, 1, False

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
    return _layout_display_image(
        im, tm, bg_hex=bg_hex, indent=indent, pad=pad, reserve_rows=reserve_rows, weight=weight,
    )


def _make_card(
    img_mod: Any,
    draw_mod: Any,
    im: Any,
    bg_hex: str | None,
    theme: dict[str, str] | None,
    *,
    scale: float = 1.0,
) -> Any:
    pal = theme or load_theme()
    bg = bg_hex or pal["BG"]
    border = pal.get("BG_SELECTED", DEFAULT_BORDER) if is_dark_hex(bg) else "#d0d4dc"
    s = max(1.0, float(scale))
    pad_x, pad_y = round(32 * s), round(24 * s)
    radius = round(18 * s)
    border_w = max(2, round(2 * s))
    half = border_w // 2
    cw, ch = im.width + pad_x * 2, im.height + pad_y * 2
    canvas = img_mod.new("RGBA", (cw, ch), (0, 0, 0, 0))
    draw_mod.Draw(canvas).rounded_rectangle(
        (half, half, cw - 1 - half, ch - 1 - half),
        radius=radius,
        fill=(*hex_to_rgb(bg), 255),
        outline=(*hex_to_rgb(border), 255),
        width=border_w,
    )
    canvas.alpha_composite(im, (pad_x, pad_y))
    return canvas
