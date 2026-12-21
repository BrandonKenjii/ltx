"""TikZ PDF/PNG compilation, deduplicated in-flight locking, and vector export."""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import threading
from pathlib import Path

from ltx.constants import BASE_PACKAGES, DEFAULT_LIGHT_BG, DEFAULT_LIGHT_FG, PDF_CACHE_DIR, RICH_VERSION
from ltx.render.cache import load_cache_entry, save_cache_entry
from ltx.render.pdf import compile_rich_pdf, pdf_to_svg, rasterize_pdf
from ltx.render.types import RenderedGlyph
from ltx.theme import is_dark_hex
from ltx.tikz.incremental import (
    SlotPlan,
    plan_slots,
    prepare_pgfplots_cache,
    save_layer_template,
    save_pgfplots_captures,
    slot_preamble,
    try_patch_from_layer_cache,
)
from ltx.util import atomic_tmp, get_pil, named_lock

_inflight_tikz_guard = threading.Lock()
_inflight_tikz: dict[str, threading.Lock] = {}
_inflight_pdf_guard = threading.Lock()
_inflight_pdf: dict[str, threading.Lock] = {}


def tikz_cache_key(
    body: str,
    preamble: str,
    dpi: int,
    fg: str,
    border: float,
    theme: dict[str, str],
    adapt_dark: bool,
    map_white: bool,
    page_bg: str | None,
) -> str:
    payload = (
        f"tikz-v{RICH_VERSION}|{dpi}|{fg}|{border:.2f}|"
        f"{theme.get('BG','')}|{theme.get('ACCENT','')}|{theme.get('FG_DARK','')}|{theme.get('BG_SELECTED','')}|"
        f"{adapt_dark}|{map_white}|{page_bg or ''}|{preamble}\x00{body}"
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def resolve_tikz_colors(
    theme: dict[str, str],
    fg_arg: str | None,
    bg_arg: str | None,
    light: bool,
    raw_colors: bool,
    for_display: bool,
    card: bool,
) -> tuple[str, str | None, bool, bool, str | None]:
    """Return (fg, bg, adapt_dark, map_white, page_bg)."""
    if light:
        fg = fg_arg or DEFAULT_LIGHT_FG
        bg = bg_arg or DEFAULT_LIGHT_BG
    else:
        fg = fg_arg or theme["FG"]
        bg = bg_arg

    eff_bg = bg if bg is not None else theme["BG"]
    adapt_dark = (not light) and (not raw_colors) and is_dark_hex(eff_bg)
    # Map white -> ltxbg when compositing over a dark surface (terminal, --card, or dark --bg)
    map_white = adapt_dark and (for_display or card or (bg is not None and is_dark_hex(bg)))
    page_bg = bg if (bg is not None and not card) else None
    return fg, bg, adapt_dark, map_white, page_bg


def _copy_cached_pdf(cached_pdf: Path, local_pdf: Path) -> Path | None:
    if not cached_pdf.is_file():
        return None
    try:
        shutil.copy2(cached_pdf, local_pdf)
        return local_pdf
    except OSError:
        return None


def _obtain_pdf(
    tp: Path,
    td: str,
    pdf_key: str,
    body: str,
    preamble: str,
    fg: str,
    border: float,
    theme: dict[str, str],
    fmt_path: Path | None,
    *,
    adapt_dark: bool,
    map_white: bool,
    page_bg: str | None,
    no_cache: bool,
    want_compressed_pdf: bool,
    warm_addon_fmt: bool,
    base_packages: str,
    slot_plan: SlotPlan | None = None,
) -> tuple[Path | None, str]:
    cached_pdf = PDF_CACHE_DIR / f"{pdf_key}.pdf"
    local_pdf = tp / "doc.pdf"
    use_pdf_cache = (not no_cache) and (not want_compressed_pdf)
    if use_pdf_cache:
        hit = _copy_cached_pdf(cached_pdf, local_pdf)
        if hit is not None:
            return hit, ""

    if not shutil.which("pdflatex"):
        return None, "pdflatex is not installed (required for TikZ rendering)"

    pdf_lock = named_lock(_inflight_pdf, _inflight_pdf_guard, pdf_key)
    with pdf_lock:
        if use_pdf_cache:
            hit = _copy_cached_pdf(cached_pdf, local_pdf)
            if hit is not None:
                return hit, ""

        use_slots = (slot_plan is not None) and (not no_cache) and (not want_compressed_pdf)
        base_body = slot_plan.tagged_body if (use_slots and slot_plan is not None) else body
        plot_plan = prepare_pgfplots_cache(base_body, preamble, tp) if not no_cache else None
        compile_body = plot_plan.body if plot_plan is not None else base_body
        pre_extras: list[str] = []
        if use_slots:
            pre_extras.append(slot_preamble())
        if plot_plan is not None and plot_plan.preamble_extra:
            pre_extras.append(plot_plan.preamble_extra)
        compile_pre = ("\n".join(pre_extras) + "\n" + preamble).strip() if pre_extras else preamble
        instrumented = use_slots or (plot_plan is not None)

        pdf, err = compile_rich_pdf(
            compile_body, compile_pre, fg, border, fmt_path, td,
            theme=theme, adapt_dark=adapt_dark, map_white=map_white, page_bg=page_bg,
            timeout=30, compress_pdf=want_compressed_pdf, warm_addon_fmt=warm_addon_fmt,
            base_packages=base_packages,
        )
        used_instrumented = instrumented
        if pdf is None and instrumented:
            # Never let slot/plot instrumentation break a valid TikZ compile
            used_instrumented = False
            pdf, err = compile_rich_pdf(
                body, preamble, fg, border, fmt_path, td,
                theme=theme, adapt_dark=adapt_dark, map_white=map_white, page_bg=page_bg,
                timeout=30, compress_pdf=want_compressed_pdf, warm_addon_fmt=warm_addon_fmt,
                base_packages=base_packages,
            )
        if pdf is None:
            return None, err

        if used_instrumented:
            if plot_plan is not None:
                save_pgfplots_captures(plot_plan, tp)
            if use_slots and slot_plan is not None:
                save_layer_template(
                    slot_plan, pdf, preamble, fg, border, theme,
                    adapt_dark=adapt_dark, map_white=map_white, page_bg=page_bg,
                    base_packages=base_packages,
                )

        if use_pdf_cache:
            try:
                PDF_CACHE_DIR.mkdir(parents=True, exist_ok=True)
                tmp_pdf = atomic_tmp(PDF_CACHE_DIR, pdf_key, "pdf")
                shutil.copy2(pdf, tmp_pdf)
                os.replace(tmp_pdf, cached_pdf)
            except OSError:
                pass
        return pdf, ""


def _export_vector(pdf: Path, tp: Path, td: str, vector_out: Path) -> str | None:
    ext = vector_out.suffix.lower()
    vector_out.parent.mkdir(parents=True, exist_ok=True)
    if ext == ".pdf":
        src_file = pdf
    elif ext == ".svg":
        svg_tmp = tp / "doc.svg"
        serr = pdf_to_svg(pdf, svg_tmp, td)
        if serr is not None:
            return serr
        src_file = svg_tmp
    else:
        return f"unsupported vector export format: {ext}"
    tmp_vec = atomic_tmp(vector_out.parent, vector_out.stem, ext.lstrip("."))
    shutil.copy2(src_file, tmp_vec)
    os.replace(tmp_vec, vector_out)
    return None


def _compile_tikz_once(
    body: str,
    preamble: str,
    dpi: int,
    fg: str,
    border: float,
    theme: dict[str, str],
    fmt_path: Path | None,
    *,
    adapt_dark: bool,
    map_white: bool,
    page_bg: str | None,
    no_cache: bool,
    need_glyph: bool,
    vector_out: Path | None,
    warm_addon_fmt: bool,
    base_packages: str = BASE_PACKAGES,
) -> tuple[RenderedGlyph | None, str]:
    key = tikz_cache_key(body, preamble, dpi, fg, border, theme, adapt_dark, map_white, page_bg)
    if need_glyph and not no_cache and vector_out is None:
        cached = load_cache_entry(key)
        if cached is not None:
            return cached, ""

    want_compressed_pdf = vector_out is not None and vector_out.suffix.lower() == ".pdf"
    pdf_key = tikz_cache_key(body, preamble, 0, fg, border, theme, adapt_dark, map_white, page_bg)

    img_lock = named_lock(_inflight_tikz, _inflight_tikz_guard, key)
    with img_lock:
        if need_glyph and not no_cache and vector_out is None:
            cached = load_cache_entry(key)
            if cached is not None:
                return cached, ""

        slot_plan = plan_slots(body) if (need_glyph and not no_cache and vector_out is None) else None
        if slot_plan is not None:
            patched = try_patch_from_layer_cache(
                slot_plan, key, preamble, dpi, fg, border, theme,
                adapt_dark=adapt_dark, map_white=map_white, page_bg=page_bg,
                base_packages=base_packages,
            )
            if patched is not None:
                return patched, ""

        with tempfile.TemporaryDirectory(prefix="ltx-tikz-") as td:
            tp = Path(td)
            pdf, err = _obtain_pdf(
                tp, td, pdf_key, body, preamble, fg, border, theme, fmt_path,
                adapt_dark=adapt_dark, map_white=map_white, page_bg=page_bg,
                no_cache=no_cache, want_compressed_pdf=want_compressed_pdf,
                warm_addon_fmt=warm_addon_fmt, base_packages=base_packages,
                slot_plan=slot_plan,
            )
            if pdf is None:
                return None, err

            if vector_out is not None:
                verr = _export_vector(pdf, tp, td, vector_out)
                if verr is not None:
                    return None, verr

            if not need_glyph:
                return None, ""
            if not no_cache:
                cached = load_cache_entry(key)
                if cached is not None:
                    return cached, ""

            png = tp / "doc.png"
            rerr = rasterize_pdf(pdf, png, dpi, td)
            if rerr is not None:
                return None, rerr

            img_mod, _ = get_pil()
            with img_mod.open(png) as raw_im:
                im = raw_im.convert("RGBA") if raw_im.mode != "RGBA" else raw_im.copy()
                if page_bg is None:
                    bbox = im.getbbox()
                    if not bbox:
                        return None, "empty render"
                    im = im.crop(bbox)
                elif im.width == 0 or im.height == 0:
                    return None, "empty render"
                return save_cache_entry(key, im, depth=0, height=im.height, has_baseline=False), ""


def compile_tikz_diagram(
    body: str,
    preamble: str,
    dpi: int,
    fg: str,
    border: float,
    theme: dict[str, str],
    fmt_path: Path | None,
    *,
    adapt_dark: bool = True,
    map_white: bool = True,
    page_bg: str | None = None,
    no_cache: bool = False,
    need_glyph: bool = True,
    vector_out: Path | None = None,
    fallback_preamble: str | None = None,
    warm_addon_fmt: bool = False,
    base_packages: str = BASE_PACKAGES,
) -> tuple[RenderedGlyph | None, str]:
    """Compile a single TikZ diagram, caching PDFs/PNGs and optionally writing PDF/SVG."""
    glyph, err = _compile_tikz_once(
        body, preamble, dpi, fg, border, theme, fmt_path,
        adapt_dark=adapt_dark, map_white=map_white, page_bg=page_bg,
        no_cache=no_cache, need_glyph=need_glyph, vector_out=vector_out,
        warm_addon_fmt=warm_addon_fmt, base_packages=base_packages,
    )
    if err and fallback_preamble is not None and fallback_preamble != preamble:
        return _compile_tikz_once(
            body, fallback_preamble, dpi, fg, border, theme, fmt_path,
            adapt_dark=adapt_dark, map_white=map_white, page_bg=page_bg,
            no_cache=no_cache, need_glyph=need_glyph, vector_out=vector_out,
            warm_addon_fmt=False, base_packages=base_packages,
        )
    return glyph, err
