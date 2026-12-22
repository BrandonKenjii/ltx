"""Request validation and render handlers for the persistent ltx stdio worker."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ltx.constants import (
    BASE_PACKAGES,
    BASE_PACKAGES_NO_AMSSYMB,
    DEFAULT_LIGHT_BG,
    DEFAULT_LIGHT_FG,
    RENDER_DIR,
)
from ltx.theme import normalize_hex
from ltx.util import compile_workers, is_diagram_expr, new_pool
from ltx.worker.state import get_renderer, get_rich_fmt, load_preamble, state_lock, write_render_png

if TYPE_CHECKING:
    from ltx.optical.profile import OpticalProfile
    from ltx.render.engine import LatexRenderer
    from ltx.render.types import RenderedGlyph, RenderSpec

MAX_SOURCE_LEN = 50_000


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


def _opt_int(args: dict[str, object], name: str, default: int, lo: int, hi: int) -> int:
    if name not in args or args[name] is None:
        return default
    val = args[name]
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"{name} must be an integer")
    if val < lo or val > hi:
        raise ValueError(f"{name} must be between {lo} and {hi}")
    return val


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
    cell_width: float | None = None
    cell_height: float | None = None


def _parse_latex_req(
    args: dict[str, object],
    preamble: str,
    no_cache: bool,
    theme: dict[str, str],
    state: dict[str, object],
) -> tuple[_ParsedLatexReq | None, dict[str, object] | None]:
    raw = args.get("latex")
    if not isinstance(raw, str) or not raw.strip():
        return None, _err("latex must be a non-empty string")
    if len(raw) > MAX_SOURCE_LEN:
        return None, _err(f"latex exceeds maximum length of {MAX_SOURCE_LEN} characters")

    try:
        card = _opt_bool(args, "card", True)
        light = _opt_bool(args, "light", False)
        dpi_arg = None if args.get("dpi") is None else _opt_int(args, "dpi", 300, 72, 600)
        fg_arg = _opt_hex(args, "fg")
        bg_arg = _opt_hex(args, "bg")
        display_arg = None if args.get("display") is None else _opt_bool(args, "display", True)
        optical_flag = _opt_bool(args, "optical", bool(state.get("default_optical", True)))
        weight_arg = _opt_float(args, "weight", 0.7, 2.0)
        if weight_arg is None and state.get("default_weight") is not None:
            weight_arg = float(state["default_weight"])  # type: ignore[arg-type]
        scale = _opt_float(args, "scale", 0.3, 4.0) or 1.0
        cell_w = _opt_float(args, "cell_width", 2.0, 256.0)
        cell_h = _opt_float(args, "cell_height", 8.0, 256.0)
        font_raw = args.get("font")
        if font_raw is not None and not isinstance(font_raw, str):
            raise ValueError("font must be a string")
        font_arg = font_raw if font_raw is not None else str(state.get("default_font") or "auto")
    except ValueError as exc:
        return None, _err(str(exc))

    from ltx.optical.profile import resolve_optical_profile
    from ltx.render.types import RenderSpec, spec_key
    from ltx.scanner import strip_outer_delims
    from ltx.theme import is_dark_hex

    fg = fg_arg or (DEFAULT_LIGHT_FG if light else theme["FG"])
    bg = bg_arg or (DEFAULT_LIGHT_BG if light else None)
    eff_light = light or (bg is not None and not is_dark_hex(bg)) or (fg_arg is not None and is_dark_hex(fg))
    opt, oerr = resolve_optical_profile(font_arg, weight_arg, optical=optical_flag, is_light=eff_light)
    if oerr or opt is None:
        return None, _err(oerr or "invalid optical font configuration")

    inner, forced_disp, is_env = strip_outer_delims(raw)
    if not inner:
        return None, _err("latex expression is empty")
    disp = display_arg if display_arg is not None else (True if forced_disp is None else forced_disp)
    is_disp_like = disp or is_env
    if dpi_arg is not None:
        dpi = dpi_arg
    elif cell_h is not None:
        dpi = opt.display_dpi(cell_h, scale) if is_disp_like else opt.inline_dpi(cell_h, scale)
    else:
        dpi = 300

    renderer = get_renderer(state, fg, preamble, no_cache, optical=opt)
    spec = RenderSpec(inner, is_disp_like, is_env, dpi, fg, renderer.preamble_hash)
    return _ParsedLatexReq(
        inner, disp, is_env, card, dpi, fg, bg, theme, opt, renderer, spec, spec_key(spec),
        cell_width=cell_w, cell_height=cell_h,
    ), None


def _finish_latex_req(req: _ParsedLatexReq, glyph: RenderedGlyph, no_cache: bool) -> dict[str, object]:
    eff_weight = 1.0 if is_diagram_expr(req.inner, req.is_env) else req.optical.weight
    align_inline = (
        not req.card
        and not req.disp
        and not req.is_env
        and req.cell_width is not None
        and req.cell_height is not None
    )
    if not req.card and req.bg is None:
        pad: int | None = 2 if (req.disp or req.is_env) else 0
        crop: bool | None = None if (req.disp or req.is_env) else False
    else:
        pad = None
        crop = None

    out_path, (w, h) = write_render_png(
        glyph, req.bg, req.card, req.theme, no_cache,
        pad=pad, crop=crop, weight=eff_weight,
        cell_width=req.cell_width if align_inline else None,
        cell_height=req.cell_height if align_inline else None,
        baseline_ratio=req.optical.baseline_ratio if align_inline else None,
    )
    path_str = str(out_path)
    return _ok({"path": path_str, "paths": [path_str], "width": w, "height": h, "dpi": req.dpi})


def handle_render_latex_batch(
    items: Sequence[tuple[object, dict[str, object]]],
    extra_preamble_path: Path | None,
    no_cache: bool,
    state: dict[str, object],
    emit: Callable[[object, dict[str, object]], None],
) -> None:
    """Serve cached LaTeX requests immediately and compile all misses batched per font/renderer."""
    from ltx.theme import load_theme

    theme = load_theme()
    preamble = load_preamble(extra_preamble_path)

    groups: dict[str, tuple[LatexRenderer, list[tuple[object, _ParsedLatexReq]], list[RenderSpec]]] = {}
    for req_id, args in items:
        req, err_res = _parse_latex_req(args, preamble, no_cache, theme, state)
        if err_res is not None or req is None:
            emit(req_id, err_res or _err("invalid latex request"))
            continue
        cached = req.renderer.lookup_cached(req.spec)
        if cached is not None:
            emit(req_id, _finish_latex_req(req, cached, no_cache))
            continue
        bucket = groups.setdefault(req.renderer.preamble_hash, (req.renderer, [], []))
        bucket[1].append((req_id, req))
        bucket[2].append(req.spec)

    for renderer, pending, specs in groups.values():
        glyphs, errors = renderer.render_batch(specs)
        for req_id, req in pending:
            glyph = glyphs.get(req.key)
            if glyph is None:
                emit(req_id, _err(errors.get(req.key, "LaTeX render failed")))
            else:
                emit(req_id, _finish_latex_req(req, glyph, no_cache))


def handle_render_tikz(
    args: dict[str, object],
    extra_preamble_path: Path | None,
    no_cache: bool,
    state: dict[str, object],
) -> dict[str, object]:
    raw = args.get("code")
    if not isinstance(raw, str) or not raw.strip():
        return _err("code must be a non-empty string")
    if len(raw) > MAX_SOURCE_LEN:
        return _err(f"code exceeds maximum length of {MAX_SOURCE_LEN} characters")

    try:
        card = _opt_bool(args, "card", True)
        light = _opt_bool(args, "light", False)
        raw_colors = _opt_bool(args, "raw_colors", False)
        dpi = _opt_int(args, "dpi", 220, 72, 600)
        border = _opt_float(args, "border", 0.0, 72.0)
        fg_arg = _opt_hex(args, "fg")
        bg_arg = _opt_hex(args, "bg")
        optical_flag = _opt_bool(args, "optical", bool(state.get("default_optical", True)))
        explicit_weight = _opt_float(args, "weight", 0.7, 2.0)
        font_raw = args.get("font")
        if font_raw is not None and not isinstance(font_raw, str):
            raise ValueError("font must be a string")
        font_arg = font_raw if font_raw is not None else str(state.get("default_font") or "auto")
    except ValueError as exc:
        return _err(str(exc))

    libs_raw = args.get("libraries")
    cli_libs: list[str] = []
    if libs_raw is not None:
        if not isinstance(libs_raw, list) or not all(isinstance(x, str) for x in libs_raw):
            return _err("libraries must be an array of strings")
        cli_libs = list(libs_raw)

    fmt_name = args.get("format", "png")
    if fmt_name is None:
        fmt_name = "png"
    if fmt_name not in ("png", "svg", "pdf"):
        return _err("format must be one of: png, svg, pdf")

    from ltx.optical.profile import resolve_optical_profile
    from ltx.theme import load_theme
    from ltx.tikz.compiler import compile_tikz_diagram, resolve_tikz_colors, tikz_cache_key
    from ltx.tikz.parser import parse_tikz_source

    theme = load_theme()
    preamble = load_preamble(extra_preamble_path)
    opt, oerr = resolve_optical_profile(font_arg, explicit_weight, optical=optical_flag, is_light=light)
    if oerr or opt is None:
        return _err(oerr or "invalid font configuration")
    tikz_base_pkgs = BASE_PACKAGES_NO_AMSSYMB if opt.font.replaces_amssymb else BASE_PACKAGES
    if opt.font.preamble:
        preamble = (opt.font.preamble + "\n" + preamble).strip() if preamble else opt.font.preamble
    job, perr = parse_tikz_source(raw, cli_libs=cli_libs, base_preamble=preamble, border_override=border)
    if perr or job is None:
        return _err(perr or "failed to parse TikZ source")

    fmt_path = None if opt.font.replaces_amssymb else get_rich_fmt(state)
    for_display = (not card) and (bg_arg is None) and (not light)
    fg, bg, adapt_dark, map_white, page_bg = resolve_tikz_colors(
        theme, fg_arg, bg_arg, light, raw_colors, for_display=for_display, card=card,
    )
    RENDER_DIR.mkdir(parents=True, exist_ok=True)
    lk = state_lock(state)
    with lk:
        tikz_mem: dict[str, RenderedGlyph] = state.setdefault("tikz_mem", {})  # type: ignore[assignment]

    def _compile_one(idx: int, body: str) -> tuple[Path | None, RenderedGlyph | None, str]:
        diag_pre = job.preamble_for(idx)
        eff_page_bg = page_bg
        vec_path: Path | None = None
        if fmt_name in ("svg", "pdf"):
            vkey = tikz_cache_key(body, diag_pre, 0, fg, job.border, theme, adapt_dark, map_white, bg)
            vec_path = RENDER_DIR / f"{vkey[:24]}.{fmt_name}"
            if bg:
                eff_page_bg = bg
        tkey = tikz_cache_key(body, diag_pre, dpi, fg, job.border, theme, adapt_dark, map_white, eff_page_bg)
        if not no_cache and vec_path is None:
            with lk:
                hit = tikz_mem.get(tkey)
            if hit is not None and hit.png_path.is_file():
                return None, hit, ""
        glyph, err = compile_tikz_diagram(
            body, diag_pre, dpi, fg, job.border, theme, fmt_path,
            adapt_dark=adapt_dark, map_white=map_white, page_bg=eff_page_bg,
            no_cache=no_cache, need_glyph=True, vector_out=vec_path,
            fallback_preamble=job.preamble, warm_addon_fmt=True, base_packages=tikz_base_pkgs,
        )
        if glyph is not None and not no_cache and vec_path is None:
            with lk:
                if len(tikz_mem) > 512:
                    tikz_mem.clear()
                tikz_mem[tkey] = glyph
        return vec_path, glyph, err

    if len(job.diagrams) <= 1:
        compiled = [_compile_one(0, job.diagrams[0])]
    else:
        with new_pool(compile_workers(len(job.diagrams))) as pool:
            futs = [pool.submit(_compile_one, i, b) for i, b in enumerate(job.diagrams)]
            compiled = [f.result() for f in futs]

    paths: list[str] = []
    first_w = 0
    first_h = 0
    first_vec: str | None = None
    pad = 4 if (not card and bg is None) else None
    tikz_weight = explicit_weight if explicit_weight is not None else 1.0
    for vec_path, glyph, err in compiled:
        if err or glyph is None:
            return _err(err or "TikZ render failed")
        out_png, (w, h) = write_render_png(glyph, bg, card, theme, no_cache, pad=pad, weight=tikz_weight)
        paths.append(str(out_png))
        if first_w == 0:
            first_w, first_h = w, h
        if vec_path is not None and first_vec is None:
            first_vec = str(vec_path)

    if not paths:
        return _err("TikZ render produced no output")

    payload: dict[str, object] = {
        "path": paths[0],
        "paths": paths,
        "width": first_w,
        "height": first_h,
        "dpi": dpi,
    }
    if first_vec is not None:
        payload["vector_path"] = first_vec
    return _ok(payload)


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
    if op not in ("latex", "tikz"):
        return req_id, None, None, {"id": req_id, "ok": False, "error": f"unknown op: {op}"}
    args = msg.get("args")
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return req_id, None, None, {"id": req_id, "ok": False, "error": "args must be an object"}
    return req_id, op, args, None
