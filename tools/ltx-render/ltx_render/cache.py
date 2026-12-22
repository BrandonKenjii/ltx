"""Atomic on-disk cache for rendered PNG glyphs and baseline metadata."""

from __future__ import annotations

import json
import os
from typing import Any

from ltx_render.constants import IMG_CACHE_DIR
from ltx_render.types import RenderedGlyph
from ltx_render.util import atomic_tmp


def save_cache_entry(key: str, im: Any, depth: int, height: int, has_baseline: bool) -> RenderedGlyph:
    IMG_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    png_path = IMG_CACHE_DIR / f"{key}.png"
    meta_path = IMG_CACHE_DIR / f"{key}.json"
    tmp_png = atomic_tmp(IMG_CACHE_DIR, key, "png")
    tmp_meta = atomic_tmp(IMG_CACHE_DIR, key, "json")
    im.save(tmp_png, format="PNG", compress_level=1, optimize=False)
    meta = {"w": im.width, "h": im.height, "depth": depth, "height": height, "has_baseline": has_baseline}
    tmp_meta.write_text(json.dumps(meta, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp_png, png_path)
    os.replace(tmp_meta, meta_path)
    return RenderedGlyph(png_path=png_path, **meta)


def load_cache_entry(key: str) -> RenderedGlyph | None:
    png_path = IMG_CACHE_DIR / f"{key}.png"
    meta_path = IMG_CACHE_DIR / f"{key}.json"
    if not (png_path.is_file() and meta_path.is_file()):
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        return RenderedGlyph(
            png_path=png_path,
            w=int(meta["w"]),
            h=int(meta["h"]),
            depth=int(meta["depth"]),
            height=int(meta["height"]),
            has_baseline=bool(meta["has_baseline"]),
        )
    except Exception:
        return None
