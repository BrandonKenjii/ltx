"""Terminal cell-grid placement and PNG card/export wrapping for TikZ diagrams."""

from __future__ import annotations

import hashlib
import io
import math
import os
import threading
from pathlib import Path
from typing import Any

from ltx_tikz.constants import DEFAULT_BORDER, RENDER_DIR, RICH_VERSION
from ltx_tikz.render_client import RenderedGlyph
from ltx_tikz.terminal import TermMetrics
from ltx_tikz.theme import hex_to_rgb, is_dark_hex, load_theme
from ltx_tikz.util import atomic_tmp, clamp, get_pil, png_size_bytes, png_size_file

_lut_lock = threading.Lock()
_weight_luts: dict[int, list[int]] = {}


def apply_stroke_weight(im: Any, weight: float) -> Any:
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


def _bg_rgba(bg_hex: str | None) -> tuple[int, int, int, int]:
    if not bg_hex:
        return (0, 0, 0, 0)
    return (*hex_to_rgb(bg_hex), 255)


def _encode_png(im: Any) -> bytes:
    buf = io.BytesIO()
    im.save(buf, format="PNG", compress_level=1, optimize=False)
    return buf.getvalue()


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


def write_render_png(
    glyph: RenderedGlyph,
    bg_hex: str | None,
    card: bool,
    theme: dict[str, str],
    no_cache: bool,
    *,
    pad: int | None = None,
    weight: float = 1.0,
) -> tuple[Path, tuple[int, int]]:
    if not card and not bg_hex and pad == 0 and abs(weight - 1.0) < 0.01 and glyph.png_path.is_file():
        return glyph.png_path, (glyph.w, glyph.h)

    RENDER_DIR.mkdir(parents=True, exist_ok=True)
    extra_parts: list[str] = []
    if pad is not None:
        extra_parts.append(f"{pad}|None")
    if abs(weight - 1.0) >= 0.01:
        extra_parts.append(f"w={weight:.3f}")
    extra = ("|" + "|".join(extra_parts)) if extra_parts else ""
    key = hashlib.sha256(
        f"render-v{RICH_VERSION}|{glyph.png_path.name}|{bg_hex or ''}|{card}|"
        f"{theme.get('BG', '')}|{theme.get('BG_SELECTED', '')}{extra}".encode("utf-8")
    ).hexdigest()[:24]
    out_path = RENDER_DIR / f"{key}.png"

    if not no_cache and out_path.is_file():
        sz = png_size_file(out_path)
        if sz is None:
            img_mod, _ = get_pil()
            with img_mod.open(out_path) as im:
                sz = im.size
        return out_path, sz

    built = render_export_png(glyph, bg_hex=bg_hex, card=card, theme=theme, pad=pad, weight=weight)
    tmp = atomic_tmp(RENDER_DIR, key, "png")
    tmp.write_bytes(built)
    os.replace(tmp, out_path)

    sz = png_size_bytes(built)
    if sz is None:
        img_mod, _ = get_pil()
        with img_mod.open(out_path) as im:
            sz = im.size
    return out_path, sz
