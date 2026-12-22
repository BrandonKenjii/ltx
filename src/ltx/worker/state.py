"""Shared worker caches (preamble, renderer pool, rich .fmt) and rendered PNG output."""

from __future__ import annotations

import hashlib
import os
import threading
from pathlib import Path
from typing import TYPE_CHECKING

from ltx.constants import BASELINE_RATIO, RENDER_DIR, RICH_VERSION, USER_PREAMBLE
from ltx.util import atomic_tmp, get_pil, png_size_bytes, png_size_file, stat_sig

if TYPE_CHECKING:
    from ltx.optical.profile import OpticalProfile
    from ltx.render.engine import LatexRenderer
    from ltx.render.types import RenderedGlyph

_preamble_lock = threading.Lock()
_preamble_sig: tuple[object, ...] | None = None
_preamble_val = ""


def load_preamble(extra_preamble_path: Path | None) -> str:
    global _preamble_sig, _preamble_val
    sig = (
        stat_sig(USER_PREAMBLE),
        extra_preamble_path,
        stat_sig(extra_preamble_path) if extra_preamble_path is not None else None,
    )
    with _preamble_lock:
        if _preamble_sig == sig:
            return _preamble_val
    parts: list[str] = []
    if sig[0] is not None:
        try:
            parts.append(USER_PREAMBLE.read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            pass
    if extra_preamble_path is not None and sig[2] is not None:
        try:
            parts.append(extra_preamble_path.read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            pass
    val = "\n".join(p.strip() for p in parts if p.strip())
    with _preamble_lock:
        _preamble_sig = sig
        _preamble_val = val
    return val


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
        if sz is None:
            img_mod, _ = get_pil()
            with img_mod.open(out_path) as im:
                sz = im.size
        return out_path, sz

    from ltx.render.layout import layout_inline_cell_png, render_export_png

    built: bytes | None = None
    if use_cell_inline:
        br = BASELINE_RATIO if baseline_ratio is None else baseline_ratio
        res = layout_inline_cell_png(
            glyph, float(cell_width or 0), float(cell_height or 0),
            bg_hex=bg_hex, baseline_ratio=br, weight=weight,
        )
        if res is not None:
            built = res[0]
    if built is None:
        built = render_export_png(glyph, bg_hex=bg_hex, card=card, theme=theme, pad=pad, crop=crop, weight=weight)
    tmp = atomic_tmp(RENDER_DIR, key, "png")
    tmp.write_bytes(built)
    os.replace(tmp, out_path)

    sz = png_size_bytes(built)
    if sz is None:
        img_mod, _ = get_pil()
        with img_mod.open(out_path) as im:
            sz = im.size
    return out_path, sz


def state_lock(state: dict[str, object]) -> threading.Lock:
    lk = state.get("_lock")
    if isinstance(lk, threading.Lock):
        return lk
    lk = threading.Lock()
    state["_lock"] = lk
    return lk


def get_renderer(
    state: dict[str, object],
    fg: str,
    preamble: str,
    no_cache: bool,
    optical: OpticalProfile | None = None,
) -> LatexRenderer:
    from ltx.optical.fonts import MATH_FONTS
    from ltx.render.engine import LatexRenderer

    mf = optical.font if optical is not None else MATH_FONTS["cm"]
    rkey = (mf.name, preamble.strip(), no_cache)
    with state_lock(state):
        rebuild = bool(state.get("rebuild_latex"))
        renderers: dict[tuple[str, str, bool], LatexRenderer] = state.setdefault("renderers", {})  # type: ignore[assignment]
        if rebuild:
            renderers.clear()
            state["rebuild_latex"] = False
        renderer = renderers.get(rkey)
        if renderer is None:
            if len(renderers) > 16:
                renderers.clear()
            renderer = LatexRenderer(
                fg=fg, preamble=preamble, no_cache=no_cache, rebuild_fmt=rebuild,
                warm_addon_fmt=True, math_font=mf, optical=optical,
            )
            renderers[rkey] = renderer
        else:
            renderer.fg = fg
        return renderer


def get_rich_fmt(state: dict[str, object]) -> Path | None:
    from ltx.render.formats import ensure_rich_format

    lk = state_lock(state)
    with lk:
        if state.get("rich_fmt_checked") and not state.get("rebuild_rich"):
            return state.get("rich_fmt")  # type: ignore[return-value]
        rebuild = bool(state.get("rebuild_rich"))
        state["rebuild_rich"] = False
    fmt_path = ensure_rich_format(rebuild=rebuild)
    with lk:
        state["rich_fmt"] = fmt_path
        state["rich_fmt_checked"] = True
        return fmt_path
