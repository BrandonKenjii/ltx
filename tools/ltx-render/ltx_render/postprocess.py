"""PNG post-processing: transparent/colored padding, rounded cards, stroke weight, and cell alignment."""

from __future__ import annotations

import hashlib
import io
import math
from pathlib import Path
from typing import Any

from ltx_render.constants import BASELINE_RATIO, DEFAULT_BORDER, MAX_INLINE_HEIGHT_RATIO, RENDER_DIR, RICH_VERSION
from ltx_render.optical import apply_stroke_weight
from ltx_render.theme import hex_to_rgb, is_dark_hex, load_theme
from ltx_render.types import RenderedGlyph
from ltx_render.util import atomic_write_bytes, get_pil, png_size_bytes, png_size_file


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
    """Render a glyph into final PNG bytes with optional cropping, weight, background, padding, or card."""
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


def render_postprocessed_png(
    glyph: RenderedGlyph,
    bg_hex: str | None,
    card: bool,
    theme: dict[str, str],
    *,
    pad: int | None = None,
    crop: bool | None = None,
    weight: float = 1.0,
    cell_width: float | None = None,
    cell_height: float | None = None,
    baseline_ratio: float | None = None,
) -> bytes:
    """Build final post-processed PNG bytes (inline baseline canvas when requested, else export PNG)."""
    if (
        not card
        and cell_width is not None
        and cell_height is not None
        and cell_width > 0
        and cell_height >= 8
    ):
        br = BASELINE_RATIO if baseline_ratio is None else baseline_ratio
        res = layout_inline_cell_png(
            glyph, float(cell_width), float(cell_height),
            bg_hex=bg_hex, baseline_ratio=br, weight=weight,
        )
        if res is not None:
            return res[0]
    return render_export_png(glyph, bg_hex=bg_hex, card=card, theme=theme, pad=pad, crop=crop, weight=weight)


def write_render_png(
    glyph: RenderedGlyph,
    bg_hex: str | None,
    card: bool,
    theme: dict[str, str],
    no_cache: bool,
    *,
    pad: int | None = None,
    crop: bool | None = None,
    weight: float = 1.0,
    cell_width: float | None = None,
    cell_height: float | None = None,
    baseline_ratio: float | None = None,
) -> tuple[Path, tuple[int, int]]:
    """Persist a post-processed render PNG into RENDER_DIR (or reuse cache) and return (path, (w, h))."""
    use_cell_inline = (
        not card
        and cell_width is not None
        and cell_height is not None
        and cell_width > 0
        and cell_height >= 8
    )
    if (
        not use_cell_inline
        and not card
        and not bg_hex
        and pad == 0
        and abs(weight - 1.0) < 0.01
        and (crop is False or not glyph.has_baseline)
        and glyph.png_path.is_file()
    ):
        return glyph.png_path, (glyph.w, glyph.h)

    RENDER_DIR.mkdir(parents=True, exist_ok=True)
    extra_parts: list[str] = []
    if pad is not None or crop is not None:
        extra_parts.append(f"{pad}|{crop}")
    if abs(weight - 1.0) >= 0.01:
        extra_parts.append(f"w={weight:.3f}")
    if use_cell_inline:
        br = BASELINE_RATIO if baseline_ratio is None else baseline_ratio
        extra_parts.append(f"cell={cell_width:.2f}x{cell_height:.2f}@{br:.4f}")
    extra = ("|" + "|".join(extra_parts)) if extra_parts else ""
    key = hashlib.sha256(
        f"render-v{RICH_VERSION}|{glyph.png_path.name}|{bg_hex or ''}|{card}|"
        f"{theme.get('BG', '')}|{theme.get('BG_SELECTED', '')}{extra}".encode("utf-8")
    ).hexdigest()[:24]
    out_path = RENDER_DIR / f"{key}.png"

    if not no_cache and out_path.is_file():
        sz = png_size_file(out_path)
        if sz is not None:
            return out_path, sz
        try:
            img_mod, _ = get_pil()
            with img_mod.open(out_path) as im:
                sz = im.size
            if sz[0] > 0 and sz[1] > 0:
                return out_path, sz
        except Exception:
            out_path.unlink(missing_ok=True)

    built = render_postprocessed_png(
        glyph, bg_hex, card, theme,
        pad=pad, crop=crop, weight=weight,
        cell_width=cell_width if use_cell_inline else None,
        cell_height=cell_height if use_cell_inline else None,
        baseline_ratio=baseline_ratio,
    )
    atomic_write_bytes(out_path, built, stem=key, ext="png")

    sz = png_size_bytes(built)
    if sz is None:
        img_mod, _ = get_pil()
        with img_mod.open(out_path) as im:
            sz = im.size
    return out_path, sz
