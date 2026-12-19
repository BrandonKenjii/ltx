"""MCP JSON-RPC dispatch and tool handlers for `render_latex` and `render_tikz`."""

from __future__ import annotations

import base64
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ltx.constants import (
    BASE_PACKAGES,
    BASE_PACKAGES_NO_AMSSYMB,
    DEFAULT_LIGHT_BG,
    DEFAULT_LIGHT_FG,
    MCP_MAX_SOURCE_LEN,
    MCP_PROTOCOL_VERSIONS,
    MCP_SERVER_VERSION,
    RENDER_DIR,
)
from ltx.mcp.coerce import (
    alt_text,
    include_inline_image,
    mcp_bool,
    mcp_float,
    mcp_hex,
    mcp_int,
    tool_error,
)
from ltx.mcp.schema import MCP_INSTRUCTIONS, MCP_TOOLS
from ltx.mcp.state import get_renderer, get_rich_fmt, load_preamble, record_render, state_lock, write_render_png
from ltx.util import compile_workers, is_diagram_expr, new_pool

if TYPE_CHECKING:
    from ltx.optical.profile import OpticalProfile
    from ltx.render.engine import LatexRenderer
    from ltx.render.types import RenderedGlyph, RenderSpec


@dataclass(frozen=True)
class _ParsedLatexReq:
    inner: str
    disp: bool
    is_env: bool
    card: bool
    dpi: int
    fg: str
    bg: str | None
    alt: str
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
        return None, tool_error("latex must be a non-empty string")
    if len(raw) > MCP_MAX_SOURCE_LEN:
        return None, tool_error(f"latex exceeds maximum length of {MCP_MAX_SOURCE_LEN} characters")

    try:
        card = mcp_bool(args, "card", True)
        light = mcp_bool(args, "light", False)
        dpi_arg = None if args.get("dpi") is None else mcp_int(args, "dpi", 300, 72, 600)
        fg_arg = mcp_hex(args, "fg")
        bg_arg = mcp_hex(args, "bg")
        display_arg = None if args.get("display") is None else mcp_bool(args, "display", True)
        optical_flag = mcp_bool(args, "optical", bool(state.get("default_optical", True)))
        weight_arg = mcp_float(args, "weight", 0.7, 2.0)
        if weight_arg is None and state.get("default_weight") is not None:
            weight_arg = float(state["default_weight"])  # type: ignore[arg-type]
        scale = mcp_float(args, "scale", 0.3, 4.0) or 1.0
        cell_w = mcp_float(args, "cell_width", 2.0, 256.0)
        cell_h = mcp_float(args, "cell_height", 8.0, 256.0)
        font_raw = args.get("font")
        if font_raw is not None and not isinstance(font_raw, str):
            raise ValueError("font must be a string")
        font_arg = font_raw if font_raw is not None else str(state.get("default_font") or "auto")
    except ValueError as exc:
        return None, tool_error(str(exc))

    from ltx.optical.profile import resolve_optical_profile
    from ltx.render.types import RenderSpec, spec_key
    from ltx.scanner import strip_outer_delims
    from ltx.theme import is_dark_hex

    alt = alt_text(args.get("title"), "Rendered LaTeX")
    fg = fg_arg or (DEFAULT_LIGHT_FG if light else theme["FG"])
    bg = bg_arg or (DEFAULT_LIGHT_BG if light else None)
    eff_light = light or (bg is not None and not is_dark_hex(bg)) or (fg_arg is not None and is_dark_hex(fg))
    opt, oerr = resolve_optical_profile(font_arg, weight_arg, optical=optical_flag, is_light=eff_light)
    if oerr or opt is None:
        return None, tool_error(oerr or "invalid optical font configuration")

    inner, forced_disp, is_env = strip_outer_delims(raw)
    if not inner:
        return None, tool_error("latex expression is empty")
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
        inner, disp, is_env, card, dpi, fg, bg, alt, theme, opt, renderer, spec, spec_key(spec),
        cell_width=cell_w, cell_height=cell_h,
    ), None


def _finish_latex_req(
    req: _ParsedLatexReq,
    glyph: RenderedGlyph,
    no_cache: bool,
    need_image: bool,
) -> dict[str, object]:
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

    out_path, png_bytes, (w, h) = write_render_png(
        glyph, req.bg, req.card, req.theme, no_cache,
        pad=pad, crop=crop, need_bytes=need_image, weight=eff_weight,
        cell_width=req.cell_width if align_inline else None,
        cell_height=req.cell_height if align_inline else None,
        baseline_ratio=req.optical.baseline_ratio if align_inline else None,
    )
    record_render(out_path, kind="latex", title=req.alt, width=w, height=h, dpi=req.dpi, source=req.inner)
    note = f"Saved PNG ({w}x{h}): {out_path}\nMarkdown: ![{req.alt}]({out_path.as_uri()})"
    content: list[dict[str, object]] = []
    if need_image:
        content.append({"type": "image", "data": base64.b64encode(png_bytes).decode("ascii"), "mimeType": "image/png"})
    content.append({"type": "text", "text": note})
    return {"content": content, "isError": False}


def handle_render_latex(
    args: dict[str, object],
    extra_preamble_path: Path | None,
    no_cache: bool,
    state: dict[str, object],
) -> dict[str, object]:
    from ltx.theme import load_theme

    theme = load_theme()
    preamble = load_preamble(extra_preamble_path)
    req, err_res = _parse_latex_req(args, preamble, no_cache, theme, state)
    if err_res is not None or req is None:
        return err_res or tool_error("invalid latex request")

    glyph = req.renderer.lookup_cached(req.spec)
    if glyph is None:
        glyphs, errors = req.renderer.render_batch([req.spec])
        glyph = glyphs.get(req.key)
        if glyph is None:
            return tool_error(errors.get(req.key, "LaTeX render failed"))
    return _finish_latex_req(req, glyph, no_cache, include_inline_image())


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
    need_image = include_inline_image()

    groups: dict[str, tuple[LatexRenderer, list[tuple[object, _ParsedLatexReq]], list[RenderSpec]]] = {}
    for req_id, args in items:
        req, err_res = _parse_latex_req(args, preamble, no_cache, theme, state)
        if err_res is not None or req is None:
            emit(req_id, err_res or tool_error("invalid latex request"))
            continue
        cached = req.renderer.lookup_cached(req.spec)
        if cached is not None:
            emit(req_id, _finish_latex_req(req, cached, no_cache, need_image))
            continue
        bucket = groups.setdefault(req.renderer.preamble_hash, (req.renderer, [], []))
        bucket[1].append((req_id, req))
        bucket[2].append(req.spec)

    for renderer, pending, specs in groups.values():
        glyphs, errors = renderer.render_batch(specs)
        for req_id, req in pending:
            glyph = glyphs.get(req.key)
            if glyph is None:
                emit(req_id, tool_error(errors.get(req.key, "LaTeX render failed")))
            else:
                emit(req_id, _finish_latex_req(req, glyph, no_cache, need_image))


def handle_render_tikz(
    args: dict[str, object],
    extra_preamble_path: Path | None,
    no_cache: bool,
    state: dict[str, object],
) -> dict[str, object]:
    raw = args.get("code")
    if not isinstance(raw, str) or not raw.strip():
        return tool_error("code must be a non-empty string")
    if len(raw) > MCP_MAX_SOURCE_LEN:
        return tool_error(f"code exceeds maximum length of {MCP_MAX_SOURCE_LEN} characters")

    try:
        card = mcp_bool(args, "card", True)
        light = mcp_bool(args, "light", False)
        raw_colors = mcp_bool(args, "raw_colors", False)
        dpi = mcp_int(args, "dpi", 220, 72, 600)
        border = mcp_float(args, "border", 0.0, 72.0)
        fg_arg = mcp_hex(args, "fg")
        bg_arg = mcp_hex(args, "bg")
        optical_flag = mcp_bool(args, "optical", bool(state.get("default_optical", True)))
        explicit_weight = mcp_float(args, "weight", 0.7, 2.0)
        font_raw = args.get("font")
        if font_raw is not None and not isinstance(font_raw, str):
            raise ValueError("font must be a string")
        font_arg = font_raw if font_raw is not None else str(state.get("default_font") or "auto")
    except ValueError as exc:
        return tool_error(str(exc))

    libs_raw = args.get("libraries")
    cli_libs: list[str] = []
    if libs_raw is not None:
        if not isinstance(libs_raw, list) or not all(isinstance(x, str) for x in libs_raw):
            return tool_error("libraries must be an array of strings")
        cli_libs = list(libs_raw)

    fmt_name = args.get("format", "png")
    if fmt_name is None:
        fmt_name = "png"
    if fmt_name not in ("png", "svg", "pdf"):
        return tool_error("format must be one of: png, svg, pdf")

    from ltx.optical.profile import resolve_optical_profile
    from ltx.theme import load_theme
    from ltx.tikz.compiler import compile_tikz_diagram, resolve_tikz_colors, tikz_cache_key
    from ltx.tikz.parser import parse_tikz_source

    alt = alt_text(args.get("title"), "Rendered TikZ diagram")
    theme = load_theme()
    preamble = load_preamble(extra_preamble_path)
    opt, oerr = resolve_optical_profile(font_arg, explicit_weight, optical=optical_flag, is_light=light)
    if oerr or opt is None:
        return tool_error(oerr or "invalid font configuration")
    tikz_base_pkgs = BASE_PACKAGES_NO_AMSSYMB if opt.font.replaces_amssymb else BASE_PACKAGES
    if opt.font.preamble:
        preamble = (opt.font.preamble + "\n" + preamble).strip() if preamble else opt.font.preamble
    job, perr = parse_tikz_source(raw, cli_libs=cli_libs, base_preamble=preamble, border_override=border)
    if perr or job is None:
        return tool_error(perr or "failed to parse TikZ source")

    fmt_path = None if opt.font.replaces_amssymb else get_rich_fmt(state)
    need_image = include_inline_image()
    for_display = (not need_image) and (not card) and (bg_arg is None) and (not light)
    fg, bg, adapt_dark, map_white, page_bg = resolve_tikz_colors(
        theme, fg_arg, bg_arg, light, raw_colors, for_display=for_display, card=card,
    )
    RENDER_DIR.mkdir(parents=True, exist_ok=True)
    lk = state_lock(state)
    with lk:
        tikz_mem: dict[str, RenderedGlyph] = state.setdefault("tikz_mem", {})  # type: ignore[assignment]

    def _compile_one(idx: int, body: str) -> tuple[str, Path | None, RenderedGlyph | None, str]:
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
                return body, None, hit, ""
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
        return body, vec_path, glyph, err

    if len(job.diagrams) <= 1:
        compiled = [_compile_one(0, job.diagrams[0])]
    else:
        with new_pool(compile_workers(len(job.diagrams))) as pool:
            futs = [pool.submit(_compile_one, i, b) for i, b in enumerate(job.diagrams)]
            compiled = [f.result() for f in futs]

    content: list[dict[str, object]] = []
    notes: list[str] = []
    pad = 4 if (not card and bg is None) else None
    tikz_weight = explicit_weight if explicit_weight is not None else 1.0
    for body, vec_path, glyph, err in compiled:
        if err or glyph is None:
            return tool_error(err or "TikZ render failed")
        out_png, png_bytes, (w, h) = write_render_png(
            glyph, bg, card, theme, no_cache, pad=pad, need_bytes=need_image, weight=tikz_weight,
        )
        record_render(out_png, kind="tikz", title=alt, width=w, height=h, dpi=dpi, source=body)
        if need_image:
            content.append({"type": "image", "data": base64.b64encode(png_bytes).decode("ascii"), "mimeType": "image/png"})
        if vec_path is not None:
            notes.append(f"Saved {fmt_name.upper()}: {vec_path}")
            notes.append(f"Saved PNG preview ({w}x{h}): {out_png}")
        else:
            notes.append(f"Saved PNG ({w}x{h}): {out_png}")
        notes.append(f"Markdown: ![{alt}]({out_png.as_uri()})")

    content.append({"type": "text", "text": "\n".join(notes)})
    return {"content": content, "isError": False}


def _validate_tool_call(
    req_id: object, params: object
) -> tuple[str, dict[str, object] | None, dict[str, object] | None]:
    """Validate `tools/call` params. Returns (name, args, error_reply)."""
    if params is not None and not isinstance(params, dict):
        return "", None, {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "Invalid params"}}
    pdict = params or {}
    name = pdict.get("name")
    targs = pdict.get("arguments")
    if not isinstance(name, str) or (targs is not None and not isinstance(targs, dict)):
        return "", None, {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "Invalid params"}}
    targs = targs or {}
    tool_def = next((t for t in MCP_TOOLS if t["name"] == name), None)
    if tool_def is None:
        return "", None, {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": f"Unknown tool: {name}"}}
    allowed = set(tool_def["inputSchema"]["properties"])  # type: ignore[index,arg-type]
    unknown = sorted(set(targs) - allowed)
    if unknown:
        return "", None, {
            "jsonrpc": "2.0", "id": req_id, "result": tool_error(f"unknown parameter(s): {', '.join(unknown)}"),
        }
    return name, targs, None


def extract_tool_call(msg: object) -> tuple[bool, object, str, dict[str, object] | None, dict[str, object] | None]:
    """Return (is_valid_tool_call, req_id, name, targs, immediate_reply_or_none)."""
    if not isinstance(msg, dict) or msg.get("method") != "tools/call" or "id" not in msg:
        return False, None, "", None, None
    req_id = msg.get("id")
    name, targs, err_reply = _validate_tool_call(req_id, msg.get("params"))
    if err_reply is not None:
        return False, req_id, "", None, err_reply
    return True, req_id, name, targs, None


def dispatch_one(
    msg: object,
    extra_preamble_path: Path | None,
    no_cache: bool,
    state: dict[str, object],
) -> dict[str, object] | None:
    if not isinstance(msg, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    is_notification = "id" not in msg
    req_id = msg.get("id")
    method = msg.get("method")
    if not isinstance(method, str):
        return None if is_notification else {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32600, "message": "Invalid Request"}}

    params = msg.get("params")
    if params is not None and not isinstance(params, dict):
        return None if is_notification else {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "Invalid params"}}
    params = params or {}

    if method == "initialize":
        if is_notification:
            return None
        req_ver = params.get("protocolVersion")
        chosen = req_ver if (isinstance(req_ver, str) and req_ver in MCP_PROTOCOL_VERSIONS) else MCP_PROTOCOL_VERSIONS[0]
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": chosen,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "ltx", "version": MCP_SERVER_VERSION},
                "instructions": MCP_INSTRUCTIONS,
            },
        }

    if is_notification or method.startswith("notifications/"):
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOLS}}
    if method == "tools/call":
        name, targs, err_reply = _validate_tool_call(req_id, params)
        if err_reply is not None or targs is None:
            return err_reply
        if name == "render_latex":
            res = handle_render_latex(targs, extra_preamble_path, no_cache, state)
        else:
            res = handle_render_tikz(targs, extra_preamble_path, no_cache, state)
        return {"jsonrpc": "2.0", "id": req_id, "result": res}

    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}
