"""Concurrent NDJSON stdio server and batch processor for ltx-render."""

from __future__ import annotations

import io
import json
import math
import os
import select
import shutil
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

from ltx_render.constants import (
    ALLOWED_BASE_PACKAGES,
    BASE_PACKAGES,
    CACHE_DIR,
    DEFAULT_LIGHT_BG,
    DEFAULT_LIGHT_FG,
    USER_PREAMBLE,
)
from ltx_render.theme import is_dark_hex, load_theme, normalize_hex
from ltx_render.types import RenderedGlyph, RenderSpec, spec_key, strip_outer_delims
from ltx_render.util import check_unsafe_preamble, compile_workers, is_diagram_expr, new_pool, stat_sig

if TYPE_CHECKING:
    from concurrent.futures import Future, ThreadPoolExecutor

    from ltx_render.engine import LatexRenderer
    from ltx_render.optical import OpticalProfile

MAX_SOURCE_LEN = 50_000
VALID_OPS = frozenset({"ping", "latex", "batch", "slots", "font_info", "rebuild_fmt", "clear_cache"})

_preamble_lock = threading.Lock()
_preamble_sig: tuple[object, ...] | None = None
_preamble_val = ""


@dataclass
class WorkerState:
    rebuild_latex: bool = False
    default_font: str = "auto"
    default_weight: float | None = None
    default_optical: bool = True
    use_user_preamble: bool = True
    lock: threading.Lock = field(default_factory=threading.Lock)
    renderers: dict[tuple[str, str, bool, bool], LatexRenderer] = field(default_factory=dict)


def load_preamble(extra_preamble_path: Path | None, *, include_user: bool = True) -> str:
    global _preamble_sig, _preamble_val
    user_sig = stat_sig(USER_PREAMBLE) if include_user else None
    sig = (
        include_user,
        user_sig,
        extra_preamble_path,
        stat_sig(extra_preamble_path) if extra_preamble_path is not None else None,
    )
    with _preamble_lock:
        if _preamble_sig == sig:
            return _preamble_val
    parts: list[str] = []
    if include_user and user_sig is not None:
        try:
            parts.append(USER_PREAMBLE.read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            pass
    if extra_preamble_path is not None and sig[3] is not None:
        try:
            parts.append(extra_preamble_path.read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            pass
    val = "\n".join(p.strip() for p in parts if p.strip())
    with _preamble_lock:
        _preamble_sig = sig
        _preamble_val = val
    return val


def get_renderer(
    state: WorkerState,
    preamble: str,
    no_cache: bool,
    optical: OpticalProfile | None = None,
    *,
    warm_addon_fmt: bool = True,
    force_rebuild: bool = False,
) -> LatexRenderer:
    from ltx_render.engine import LatexRenderer
    from ltx_render.fonts import MATH_FONTS

    mf = optical.font if optical is not None else MATH_FONTS["cm"]
    rkey = (mf.name, preamble.strip(), no_cache, warm_addon_fmt)
    with state.lock:
        rebuild = force_rebuild or state.rebuild_latex
        if rebuild:
            state.renderers.clear()
            state.rebuild_latex = False
        renderer = state.renderers.get(rkey)
        if renderer is None:
            if len(state.renderers) > 16:
                state.renderers.clear()
            renderer = LatexRenderer(
                preamble=preamble, no_cache=no_cache, rebuild_fmt=rebuild,
                warm_addon_fmt=warm_addon_fmt, math_font=mf, optical=optical,
            )
            state.renderers[rkey] = renderer
        return renderer


def _ok(result: dict[str, object]) -> dict[str, object]:
    return {"ok": True, "result": result}


def _err(message: str) -> dict[str, object]:
    return {"ok": False, "error": message}


def _opt_bool(args: dict[str, object], name: str, default: bool) -> bool:
    if name not in args or args[name] is None:
        return default
    val = args[name]
    if not isinstance(val, bool):
        raise ValueError(f"{name} must be a boolean")
    return val


def _opt_bool_or_none(args: dict[str, object], name: str) -> bool | None:
    if name not in args or args[name] is None:
        return None
    val = args[name]
    if not isinstance(val, bool):
        raise ValueError(f"{name} must be a boolean")
    return val


def _opt_int(args: dict[str, object], name: str, default: int, lo: int, hi: int) -> int:
    if name not in args or args[name] is None:
        return default
    val = args[name]
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"{name} must be an integer")
    if val < lo or val > hi:
        raise ValueError(f"{name} must be between {lo} and {hi}")
    return val


def _opt_int_or_none(args: dict[str, object], name: str, lo: int, hi: int) -> int | None:
    if name not in args or args[name] is None:
        return None
    return _opt_int(args, name, lo, lo, hi)


def _opt_float(args: dict[str, object], name: str, lo: float, hi: float) -> float | None:
    if name not in args or args[name] is None:
        return None
    val = args[name]
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{name} must be a number")
    fval = float(val)
    if not math.isfinite(fval) or fval < lo or fval > hi:
        raise ValueError(f"{name} must be between {lo:g} and {hi:g}")
    return fval


def _opt_hex(args: dict[str, object], name: str) -> str | None:
    if name not in args or args[name] is None:
        return None
    val = args[name]
    if not isinstance(val, str):
        raise ValueError(f"{name} must be a hex color string")
    return normalize_hex(val)


def _opt_str(args: dict[str, object], name: str) -> str | None:
    if name not in args or args[name] is None:
        return None
    val = args[name]
    if not isinstance(val, str):
        raise ValueError(f"{name} must be a string")
    return val


def _validate_req_preamble(req_preamble: str | None) -> str | None:
    if not req_preamble:
        return None
    if len(req_preamble) > MAX_SOURCE_LEN:
        return f"preamble exceeds maximum length of {MAX_SOURCE_LEN} characters"
    return check_unsafe_preamble(req_preamble)


def _resolve_req_optical(
    args: dict[str, object],
    state: WorkerState,
    *,
    is_light: bool,
    allow_weight: bool = True,
) -> tuple[OpticalProfile | None, float | None, str | None]:
    from ltx_render.optical import resolve_optical_profile

    font_raw = _opt_str(args, "font")
    font_arg = font_raw if font_raw is not None else state.default_font
    optical_flag = _opt_bool(args, "optical", state.default_optical)
    weight_arg: float | None = None
    if allow_weight:
        weight_arg = _opt_float(args, "weight", 0.7, 2.0)
        if weight_arg is None:
            weight_arg = state.default_weight
    opt, oerr = resolve_optical_profile(font_arg, weight_arg, optical=optical_flag, is_light=is_light)
    if oerr or opt is None:
        return None, weight_arg, oerr or "invalid optical font configuration"
    return opt, weight_arg, None


def _glyph_to_dict(glyph: RenderedGlyph) -> dict[str, object]:
    return {
        "ok": True,
        "path": str(glyph.png_path),
        "w": glyph.w,
        "h": glyph.h,
        "depth": glyph.depth,
        "height": glyph.height,
        "has_baseline": glyph.has_baseline,
    }


@dataclass(frozen=True)
class _ParsedLatexReq:
    inner: str
    disp: bool
    is_env: bool
    card: bool
    dpi: int
    fg: str
    bg: str | None
    theme: dict[str, str]
    optical: OpticalProfile
    renderer: LatexRenderer
    spec: RenderSpec
    key: str
    no_cache: bool
    raw_glyph: bool = False
    explicit_weight: float | None = None
    pad: int | None = None
    crop: bool | None = None
    cell_width: float | None = None
    cell_height: float | None = None


def _combine_preamble(base: str, extra_inline: str | None) -> str:
    parts = [p for p in (base.strip(), (extra_inline or "").strip()) if p]
    return "\n".join(parts)


def _parse_latex_req(
    args: dict[str, object],
    extra_preamble_path: Path | None,
    default_no_cache: bool,
    theme: dict[str, str],
    state: WorkerState,
) -> tuple[_ParsedLatexReq | None, dict[str, object] | None]:
    raw = args.get("latex")
    if not isinstance(raw, str) or not raw.strip():
        return None, _err("latex must be a non-empty string")
    if len(raw) > MAX_SOURCE_LEN:
        return None, _err(f"latex exceeds maximum length of {MAX_SOURCE_LEN} characters")

    try:
        card = _opt_bool(args, "card", True)
        light = _opt_bool(args, "light", False)
        raw_expr = _opt_bool(args, "raw_expr", False)
        raw_glyph = _opt_bool(args, "raw_glyph", False)
        use_user_preamble = _opt_bool(args, "use_user_preamble", state.use_user_preamble)
        no_cache = _opt_bool(args, "no_cache", default_no_cache)
        dpi_arg = _opt_int_or_none(args, "dpi", 36, 600)
        pad_arg = _opt_int_or_none(args, "pad", 0, 256)
        crop_arg = _opt_bool_or_none(args, "crop")
        fg_arg = _opt_hex(args, "fg")
        bg_arg = _opt_hex(args, "bg")
        display_arg = _opt_bool_or_none(args, "display")
        is_env_arg = _opt_bool_or_none(args, "is_env")
        scale = _opt_float(args, "scale", 0.3, 4.0) or 1.0
        cell_w = _opt_float(args, "cell_width", 2.0, 256.0)
        cell_h = _opt_float(args, "cell_height", 8.0, 256.0)
        req_preamble = _opt_str(args, "preamble")
        fg = fg_arg or (DEFAULT_LIGHT_FG if light else theme["FG"])
        bg = bg_arg or (DEFAULT_LIGHT_BG if light else None)
        eff_light = light or (bg is not None and not is_dark_hex(bg)) or (fg_arg is not None and is_dark_hex(fg))
        opt, eff_weight_arg, oerr = _resolve_req_optical(args, state, is_light=eff_light)
    except ValueError as exc:
        return None, _err(str(exc))

    pre_err = _validate_req_preamble(req_preamble)
    if pre_err is not None:
        return None, _err(pre_err)
    if oerr or opt is None:
        return None, _err(oerr or "invalid optical font configuration")

    if raw_expr:
        inner = raw.strip()
        forced_disp: bool | None = None
        detected_env = False
    else:
        inner, forced_disp, detected_env = strip_outer_delims(raw)
    if not inner:
        return None, _err("latex expression is empty")
    is_env = detected_env if is_env_arg is None else is_env_arg
    disp = display_arg if display_arg is not None else (True if forced_disp is None else forced_disp)
    is_disp_like = disp or is_env
    if dpi_arg is not None:
        dpi = dpi_arg
    elif cell_h is not None:
        dpi = opt.display_dpi(cell_h, scale) if is_disp_like else opt.inline_dpi(cell_h, scale)
    else:
        dpi = 300

    base_pre = load_preamble(extra_preamble_path, include_user=use_user_preamble)
    full_pre = _combine_preamble(base_pre, req_preamble)
    renderer = get_renderer(state, full_pre, no_cache, optical=opt)
    spec = RenderSpec(inner, is_disp_like, is_env, dpi, fg, renderer.preamble_hash)
    return _ParsedLatexReq(
        inner=inner,
        disp=disp,
        is_env=is_env,
        card=card,
        dpi=dpi,
        fg=fg,
        bg=bg,
        theme=theme,
        optical=opt,
        renderer=renderer,
        spec=spec,
        key=spec_key(spec),
        no_cache=no_cache,
        raw_glyph=raw_glyph,
        explicit_weight=eff_weight_arg,
        pad=pad_arg,
        crop=crop_arg,
        cell_width=cell_w,
        cell_height=cell_h,
    ), None


def _finish_latex_req(req: _ParsedLatexReq, glyph: RenderedGlyph) -> dict[str, object]:
    if req.raw_glyph:
        path_str = str(glyph.png_path)
        return _ok({
            "path": path_str,
            "paths": [path_str],
            "width": glyph.w,
            "height": glyph.h,
            "dpi": req.dpi,
            "depth": glyph.depth,
            "glyph_height": glyph.height,
            "has_baseline": glyph.has_baseline,
        })

    from ltx_render.postprocess import write_render_png

    eff_weight = 1.0 if (is_diagram_expr(req.inner, req.is_env) and req.explicit_weight is None) else req.optical.weight
    align_inline = (
        not req.card
        and not req.disp
        and not req.is_env
        and req.cell_width is not None
        and req.cell_height is not None
    )
    if req.pad is not None or req.crop is not None:
        pad = req.pad
        crop = req.crop
    elif not req.card and req.bg is None:
        pad = 2 if (req.disp or req.is_env) else 0
        crop = None if (req.disp or req.is_env) else False
    else:
        pad = None
        crop = None

    out_path, (w, h) = write_render_png(
        glyph, req.bg, req.card, req.theme, req.no_cache,
        pad=pad, crop=crop, weight=eff_weight,
        cell_width=req.cell_width if align_inline else None,
        cell_height=req.cell_height if align_inline else None,
        baseline_ratio=req.optical.baseline_ratio if align_inline else None,
    )
    path_str = str(out_path)
    return _ok({
        "path": path_str,
        "paths": [path_str],
        "width": w,
        "height": h,
        "dpi": req.dpi,
        "depth": glyph.depth,
        "glyph_height": glyph.height,
        "has_baseline": glyph.has_baseline,
    })


def handle_render_latex_batch(
    items: Sequence[tuple[object, dict[str, object]]],
    extra_preamble_path: Path | None,
    no_cache: bool,
    state: WorkerState,
    emit: Callable[[object, dict[str, object]], None],
) -> None:
    """Serve cached LaTeX requests immediately and compile all misses batched per font/renderer."""
    theme = load_theme()

    groups: dict[tuple[str, bool], tuple[LatexRenderer, list[tuple[object, _ParsedLatexReq]], list[RenderSpec]]] = {}
    for req_id, args in items:
        req, err_res = _parse_latex_req(args, extra_preamble_path, no_cache, theme, state)
        if err_res is not None or req is None:
            emit(req_id, err_res or _err("invalid latex request"))
            continue
        cached = req.renderer.lookup_cached(req.spec)
        if cached is not None:
            emit(req_id, _finish_latex_req(req, cached))
            continue
        gkey = (req.renderer.preamble_hash, req.no_cache)
        bucket = groups.setdefault(gkey, (req.renderer, [], []))
        bucket[1].append((req_id, req))
        bucket[2].append(req.spec)

    for renderer, pending, specs in groups.values():
        glyphs, errors = renderer.render_batch(specs)
        for req_id, req in pending:
            glyph = glyphs.get(req.key)
            if glyph is None:
                emit(req_id, _err(errors.get(req.key, "LaTeX render failed")))
            else:
                emit(req_id, _finish_latex_req(req, glyph))


def handle_batch(
    args: dict[str, object],
    extra_preamble_path: Path | None,
    default_no_cache: bool,
    state: WorkerState,
) -> dict[str, object]:
    """Compile an explicit batch of LaTeX RenderSpecs in one batched engine call."""
    raw_items = args.get("items")
    if not isinstance(raw_items, list):
        return _err("items must be a list")

    try:
        theme = load_theme()
        default_fg = _opt_hex(args, "fg") or theme["FG"]
        is_light = _opt_bool(args, "is_light", is_dark_hex(default_fg))
        no_cache = _opt_bool(args, "no_cache", default_no_cache)
        use_user_preamble = _opt_bool(args, "use_user_preamble", state.use_user_preamble)
        warm_addon_fmt = _opt_bool(args, "warm_addon_fmt", False)
        req_preamble = _opt_str(args, "preamble")
        opt, _, oerr = _resolve_req_optical(args, state, is_light=is_light)
    except ValueError as exc:
        return _err(str(exc))

    pre_err = _validate_req_preamble(req_preamble)
    if pre_err is not None:
        return _err(pre_err)
    if oerr or opt is None:
        return _err(oerr or "invalid optical font configuration")

    from ltx_render.optical import optical_to_dict

    base_pre = load_preamble(extra_preamble_path, include_user=use_user_preamble)
    full_pre = _combine_preamble(base_pre, req_preamble)
    renderer = get_renderer(state, full_pre, no_cache, optical=opt, warm_addon_fmt=warm_addon_fmt)

    specs: list[RenderSpec | None] = []
    item_errors: dict[int, str] = {}
    for idx, entry in enumerate(raw_items):
        if not isinstance(entry, dict):
            specs.append(None)
            item_errors[idx] = "batch item must be an object"
            continue
        expr = entry.get("expr")
        if not isinstance(expr, str) or not expr.strip():
            specs.append(None)
            item_errors[idx] = "expr must be a non-empty string"
            continue
        if len(expr) > MAX_SOURCE_LEN:
            specs.append(None)
            item_errors[idx] = f"expr exceeds maximum length of {MAX_SOURCE_LEN} characters"
            continue
        try:
            disp = _opt_bool(entry, "display", True)
            is_env = _opt_bool(entry, "is_env", False)
            dpi = _opt_int(entry, "dpi", 200, 36, 600)
            ifg = _opt_hex(entry, "fg") or default_fg
        except ValueError as exc:
            specs.append(None)
            item_errors[idx] = str(exc)
            continue
        specs.append(
            RenderSpec(
                expr=expr, display=(disp or is_env), is_env=is_env,
                dpi=dpi, fg=ifg, preamble_hash=renderer.preamble_hash,
            )
        )

    valid_specs = [s for s in specs if s is not None]
    glyphs, errors = renderer.render_batch(valid_specs) if valid_specs else ({}, {})

    out_results: list[dict[str, object]] = []
    for idx, spec in enumerate(specs):
        if spec is None:
            out_results.append({"ok": False, "error": item_errors.get(idx, "invalid item")})
            continue
        key = spec_key(spec)
        glyph = glyphs.get(key)
        if glyph is not None:
            out_results.append(_glyph_to_dict(glyph))
        else:
            out_results.append({"ok": False, "error": errors.get(key, "LaTeX render failed")})

    return _ok({"results": out_results, "optical": optical_to_dict(opt)})


def handle_slots(args: dict[str, object]) -> dict[str, object]:
    """Batch-compile TeX hbox label slots with exact TeX box metrics (used by tikz)."""
    raw_items = args.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        return _err("items must be a non-empty list")
    try:
        preamble = _opt_str(args, "preamble") or ""
        base_packages = _opt_str(args, "base_packages") or BASE_PACKAGES
    except ValueError as exc:
        return _err(str(exc))

    pre_err = _validate_req_preamble(preamble)
    if pre_err is not None:
        return _err(pre_err)
    if base_packages not in ALLOWED_BASE_PACKAGES:
        return _err("invalid base_packages")

    reqs: list[tuple[str, int, str, str]] = []
    for entry in raw_items:
        if not isinstance(entry, dict):
            return _err("slot item must be an object")
        try:
            text = _opt_str(entry, "text")
            if not text or not text.strip():
                return _err("slot text must be a non-empty string")
            if len(text) > MAX_SOURCE_LEN:
                return _err(f"slot text exceeds maximum length of {MAX_SOURCE_LEN} characters")
            dpi = _opt_int(entry, "dpi", 200, 36, 600)
            fg = _opt_hex(entry, "fg")
            if fg is None:
                return _err("slot fg must be a hex color string")
            size_cmd = _opt_str(entry, "size_cmd") or ""
            if len(size_cmd) > 256:
                return _err("slot size_cmd exceeds maximum length")
        except ValueError as exc:
            return _err(str(exc))
        reqs.append((text, dpi, fg, size_cmd))

    from ltx_render.slots import compile_slot_glyphs

    compiled = compile_slot_glyphs(reqs, preamble, base_packages=base_packages)
    if compiled is None:
        return _err("slot compilation failed")

    out_results: list[dict[str, object]] = []
    for req in reqs:
        sg = compiled.get(req)
        if sg is None:
            return _err("incomplete slot compilation result")
        out_results.append({
            "ok": True,
            "path": str(sg.glyph.png_path),
            "w": sg.glyph.w,
            "h": sg.glyph.h,
            "depth": sg.glyph.depth,
            "height": sg.glyph.height,
            "has_baseline": sg.glyph.has_baseline,
            "w_pt": sg.w_pt,
            "h_pt": sg.h_pt,
            "d_pt": sg.d_pt,
        })
    return _ok({"results": out_results})


def handle_font_info(args: dict[str, object], state: WorkerState) -> dict[str, object]:
    """Resolve optical font profile and available math fonts."""
    try:
        is_light = _opt_bool(args, "is_light", False)
        opt, _, oerr = _resolve_req_optical(args, state, is_light=is_light)
    except ValueError as exc:
        return _err(str(exc))
    if oerr or opt is None:
        return _err(oerr or "invalid optical font configuration")

    from ltx_render.optical import optical_to_dict

    return _ok(optical_to_dict(opt))


def handle_rebuild_fmt(
    args: dict[str, object],
    extra_preamble_path: Path | None,
    state: WorkerState,
) -> dict[str, object]:
    """Rebuild precompiled fast LaTeX and/or rich pdflatex `.fmt` files."""
    try:
        rich_only = _opt_bool(args, "rich_only", False)
        use_user_preamble = _opt_bool(args, "use_user_preamble", state.use_user_preamble)
        req_preamble = _opt_str(args, "preamble")
        opt, _, oerr = (None, None, None) if rich_only else _resolve_req_optical(
            args, state, is_light=False, allow_weight=False
        )
    except ValueError as exc:
        return _err(str(exc))

    pre_err = _validate_req_preamble(req_preamble)
    if pre_err is not None:
        return _err(pre_err)

    from ltx_render.formats import ensure_rich_format, rebuild_existing_addon_fmts
    from ltx_render.slots import clear_fmt_memo

    clear_fmt_memo()
    if rich_only:
        rfmt = ensure_rich_format(rebuild=True)
        if rfmt is None:
            return _err("failed to build precompiled rich LaTeX format")
        rebuild_existing_addon_fmts()
        return _ok({"fast_fmt": None, "rich_fmt": str(rfmt)})

    if oerr or opt is None:
        return _err(oerr or "invalid optical font configuration")

    base_pre = load_preamble(extra_preamble_path, include_user=use_user_preamble)
    full_pre = _combine_preamble(base_pre, req_preamble)
    renderer = get_renderer(state, full_pre, no_cache=False, optical=opt, force_rebuild=True)
    fmt = renderer.get_fmt()
    if fmt is None:
        return _err("failed to build precompiled LaTeX format")
    rfmt = ensure_rich_format(rebuild=True)
    rebuild_existing_addon_fmts()
    return _ok({"fast_fmt": str(fmt), "rich_fmt": str(rfmt) if rfmt is not None else None})


def handle_clear_cache(state: WorkerState) -> dict[str, object]:
    from ltx_render.fonts import clear_font_cache
    from ltx_render.formats import clear_addon_state
    from ltx_render.optical import clear_term_cache
    from ltx_render.slots import clear_fmt_memo

    if CACHE_DIR.exists():
        shutil.rmtree(CACHE_DIR, ignore_errors=True)
    with state.lock:
        state.renderers.clear()
    clear_fmt_memo()
    clear_addon_state()
    clear_font_cache()
    clear_term_cache()
    return _ok({"cache_dir": str(CACHE_DIR)})


def parse_request(msg: object) -> tuple[object, str | None, dict[str, object] | None, dict[str, object] | None]:
    """Validate an incoming worker request. Returns (req_id, op, args, error_reply_or_none)."""
    if not isinstance(msg, dict):
        return None, None, None, {"id": None, "ok": False, "error": "invalid request"}
    req_id = msg.get("id")
    op = msg.get("op")
    if not isinstance(op, str):
        return req_id, None, None, {"id": req_id, "ok": False, "error": "missing op"}
    if op == "ping":
        return req_id, op, {}, None
    if op not in VALID_OPS:
        return req_id, None, None, {"id": req_id, "ok": False, "error": f"unknown op: {op}"}
    args = msg.get("args")
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return req_id, None, None, {"id": req_id, "ok": False, "error": "args must be an object"}
    return req_id, op, args, None


class _LineReader:
    """Buffered NDJSON stdin reader with optional select() timeout for micro-batching."""

    def __init__(self, stream: BinaryIO) -> None:
        self._stream = stream
        self.raw_buf = bytearray()
        self.deferred: deque[bytes] = deque()
        self._eof = False
        try:
            self._fd: int | None = stream.fileno()
        except (AttributeError, OSError, io.UnsupportedOperation):
            self._fd = None

    def read_line(self, timeout: float | None) -> bytes | None:
        if self._fd is None:
            if timeout is not None:
                return None
            ln = self._stream.readline()
            return ln if ln else None
        while True:
            nl = self.raw_buf.find(b"\n")
            if nl != -1:
                ln = bytes(self.raw_buf[: nl + 1])
                del self.raw_buf[: nl + 1]
                return ln
            if self._eof:
                if self.raw_buf:
                    ln = bytes(self.raw_buf)
                    self.raw_buf.clear()
                    return ln
                return None
            if timeout is not None or self._fd < 1024:
                try:
                    r, _, _ = select.select([self._fd], [], [], timeout)
                except InterruptedError:
                    continue
                except (OSError, ValueError):
                    if timeout is not None:
                        return None
                else:
                    if not r:
                        return None
            try:
                chunk = os.read(self._fd, 65536)
            except InterruptedError:
                continue
            except OSError:
                self._eof = True
                return None
            if not chunk:
                self._eof = True
                continue
            self.raw_buf.extend(chunk)

    def pop_line(self, timeout: float | None) -> bytes | None:
        if self.deferred:
            return self.deferred.popleft()
        return self.read_line(timeout)


def _try_parse_latex_line(raw: bytes) -> tuple[tuple[object, dict[str, object]] | None, bool]:
    """Return ((req_id, args), False) for op='latex', (None, True) on invalid JSON, else (None, False)."""
    text = raw.decode("utf-8", errors="replace").strip()
    if not text:
        return None, False
    try:
        msg = json.loads(text)
    except json.JSONDecodeError:
        return None, True
    rid, op, args, err = parse_request(msg)
    if err is None and op == "latex" and args is not None:
        return (rid, args), False
    return None, False


def _collect_latex_batch(
    reader: _LineReader, first_id: object, first_args: dict[str, object]
) -> list[tuple[object, dict[str, object]]]:
    """Micro-batch contiguous back-to-back latex requests without crossing non-latex barriers."""
    batch: list[tuple[object, dict[str, object]]] = [(first_id, first_args)]
    while reader.deferred and len(batch) < 64:
        nxt = reader.deferred.popleft()
        if not nxt.strip():
            continue
        parsed, _ = _try_parse_latex_line(nxt)
        if parsed is not None:
            batch.append(parsed)
        else:
            reader.deferred.appendleft(nxt)
            return batch

    deadline = time.monotonic() + 0.004
    while len(batch) < 64:
        wait_s = max(0.0, deadline - time.monotonic())
        nxt = reader.read_line(wait_s)
        if not nxt:
            break
        if not nxt.strip():
            continue
        parsed, _ = _try_parse_latex_line(nxt)
        if parsed is not None:
            batch.append(parsed)
        else:
            reader.deferred.append(nxt)
            break
    return batch


def run_worker(
    extra_preamble_path: Path | None,
    *,
    no_cache: bool = False,
    rebuild_fmt: bool = False,
    default_font: str = "auto",
    default_weight: float | None = None,
    default_optical: bool = True,
    use_user_preamble: bool = True,
) -> int:
    """Serve LaTeX render requests concurrently over NDJSON stdio."""
    reader = _LineReader(sys.stdin.buffer)
    out_stream = sys.stdout.buffer
    orig_stdout = sys.stdout
    state = WorkerState(
        rebuild_latex=rebuild_fmt,
        default_font=default_font,
        default_weight=default_weight,
        default_optical=default_optical,
        use_user_preamble=use_user_preamble,
    )
    send_lock = threading.Lock()
    closed = threading.Event()
    pool: ThreadPoolExecutor | None = None
    active_lock = threading.Lock()
    active_futs: set[Future[None]] = set()

    def get_pool() -> ThreadPoolExecutor:
        nonlocal pool
        if pool is None:
            pool = new_pool(compile_workers(8), prefix="ltx-render-worker")
        return pool

    def submit_tracked(fn: Callable[..., None], *fargs: object) -> None:
        fut = get_pool().submit(fn, *fargs)
        with active_lock:
            active_futs.add(fut)
        fut.add_done_callback(lambda f: _discard_fut(f))

    def _discard_fut(fut: Future[None]) -> None:
        with active_lock:
            active_futs.discard(fut)

    def drain_inflight() -> None:
        while True:
            with active_lock:
                snap = list(active_futs)
            if not snap:
                return
            for f in snap:
                try:
                    f.result()
                except Exception:
                    pass

    def send(payload: object) -> None:
        if closed.is_set():
            return
        line = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        with send_lock:
            if closed.is_set():
                return
            try:
                out_stream.write(line)
                out_stream.flush()
            except OSError:
                closed.set()

    def emit_reply(req_id: object, reply: dict[str, object]) -> None:
        send({"id": req_id, **reply})

    def run_latex_batch(batch: list[tuple[object, dict[str, object]]]) -> None:
        sent_ids: set[int] = set()

        def _emit(idx: object, res: dict[str, object]) -> None:
            i = int(idx)  # type: ignore[arg-type]
            sent_ids.add(i)
            emit_reply(batch[i][0], res)

        try:
            indexed_items = [(i, args) for i, (_, args) in enumerate(batch)]
            handle_render_latex_batch(indexed_items, extra_preamble_path, no_cache, state, _emit)
        except Exception as exc:
            for i, (rid, _) in enumerate(batch):
                if i not in sent_ids:
                    send({"id": rid, "ok": False, "error": str(exc)})

    def run_op(req_id: object, fn: Callable[[], dict[str, object]]) -> None:
        try:
            emit_reply(req_id, fn())
        except Exception as exc:
            send({"id": req_id, "ok": False, "error": str(exc)})

    # Keep stdout strictly reserved for NDJSON responses while renderers run
    sys.stdout = sys.stderr
    try:
        while not closed.is_set():
            raw_line = reader.pop_line(None)
            if not raw_line:
                break
            text = raw_line.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            try:
                msg = json.loads(text)
            except json.JSONDecodeError:
                send({"id": None, "ok": False, "error": "parse error"})
                continue

            req_id, op, args, err = parse_request(msg)
            if err is not None:
                send(err)
                continue
            if op == "ping":
                send({"id": req_id, "ok": True})
            elif op == "latex" and args is not None:
                batch = _collect_latex_batch(reader, req_id, args)
                submit_tracked(run_latex_batch, batch)
            elif op == "batch" and args is not None:
                submit_tracked(run_op, req_id, lambda a=args: handle_batch(a, extra_preamble_path, no_cache, state))
            elif op == "slots" and args is not None:
                submit_tracked(run_op, req_id, lambda a=args: handle_slots(a))
            elif op == "font_info" and args is not None:
                run_op(req_id, lambda a=args: handle_font_info(a, state))
            elif op == "rebuild_fmt" and args is not None:
                drain_inflight()
                run_op(req_id, lambda a=args: handle_rebuild_fmt(a, extra_preamble_path, state))
            elif op == "clear_cache":
                drain_inflight()
                run_op(req_id, lambda: handle_clear_cache(state))
    except (KeyboardInterrupt, BrokenPipeError):
        closed.set()
        return 0
    finally:
        if pool is not None:
            pool.shutdown(wait=not closed.is_set(), cancel_futures=closed.is_set())
        sys.stdout = orig_stdout
    return 0


def run_batch_stdin(
    extra_preamble_path: Path | None,
    *,
    no_cache: bool = False,
    rebuild_fmt: bool = False,
    default_font: str = "auto",
    default_weight: float | None = None,
    default_optical: bool = True,
    use_user_preamble: bool = True,
) -> int:
    """Read a single JSON batch request from stdin, compile all items, print JSON reply, and exit."""
    raw = sys.stdin.read().strip()
    if not raw:
        sys.stdout.write(json.dumps(_err("empty batch input")) + "\n")
        return 1
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        sys.stdout.write(json.dumps(_err(f"invalid JSON: {exc}")) + "\n")
        return 1
    if not isinstance(payload, dict):
        sys.stdout.write(json.dumps(_err("batch input must be a JSON object")) + "\n")
        return 1
    state = WorkerState(
        rebuild_latex=rebuild_fmt,
        default_font=default_font,
        default_weight=default_weight,
        default_optical=default_optical,
        use_user_preamble=use_user_preamble,
    )
    res = handle_batch(payload, extra_preamble_path, no_cache, state)
    sys.stdout.write(json.dumps(res, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()
    return 0 if res.get("ok") else 1
