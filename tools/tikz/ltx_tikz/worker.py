"""Concurrent NDJSON stdio worker for standalone `tikz --worker` (used by ltx.nvim)."""

from __future__ import annotations

import json
import math
import sys
import threading
from pathlib import Path
from typing import TYPE_CHECKING

from ltx_tikz.compiler import compile_tikz_diagram, resolve_tikz_colors, tikz_cache_key
from ltx_tikz.constants import BASE_PACKAGES, BASE_PACKAGES_NO_AMSSYMB, RENDER_DIR, USER_PREAMBLE
from ltx_tikz.layout import write_render_png
from ltx_tikz.parser import parse_tikz_source
from ltx_tikz.pdf_compile import ensure_rich_format
from ltx_tikz.render_client import RenderedGlyph, close_shared_render_client, get_shared_render_client
from ltx_tikz.theme import load_theme, normalize_hex
from ltx_tikz.util import compile_workers, new_pool, stat_sig

if TYPE_CHECKING:
    from concurrent.futures import ThreadPoolExecutor

MAX_SOURCE_LEN = 50_000

_preamble_lock = threading.Lock()
_preamble_sig: tuple[object, ...] | None = None
_preamble_val = ""


def _load_preamble(extra_preamble_path: Path | None) -> str:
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


def _state_lock(state: dict[str, object]) -> threading.Lock:
    lk = state.get("_lock")
    if isinstance(lk, threading.Lock):
        return lk
    lk = threading.Lock()
    state["_lock"] = lk
    return lk


def _get_rich_fmt(state: dict[str, object]) -> Path | None:
    lk = _state_lock(state)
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

    theme = load_theme()
    preamble = _load_preamble(extra_preamble_path)

    font_sel, ferr = get_shared_render_client().font_info(
        font_arg, explicit_weight, optical=optical_flag, is_light=light,
    )
    if ferr or font_sel is None:
        return _err(ferr or "invalid font configuration")

    tikz_base_pkgs = BASE_PACKAGES_NO_AMSSYMB if font_sel.replaces_amssymb else BASE_PACKAGES
    if font_sel.preamble:
        preamble = (font_sel.preamble + "\n" + preamble).strip() if preamble else font_sel.preamble
    job, perr = parse_tikz_source(raw, cli_libs=cli_libs, base_preamble=preamble, border_override=border)
    if perr or job is None:
        return _err(perr or "failed to parse TikZ source")

    fmt_path = None if font_sel.replaces_amssymb else _get_rich_fmt(state)
    for_display = (not card) and (bg_arg is None) and (not light)
    fg, bg, adapt_dark, map_white, page_bg = resolve_tikz_colors(
        theme, fg_arg, bg_arg, light, raw_colors, for_display=for_display, card=card,
    )
    RENDER_DIR.mkdir(parents=True, exist_ok=True)
    lk = _state_lock(state)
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
    if not isinstance(msg, dict):
        return None, None, None, {"id": None, "ok": False, "error": "invalid request"}
    req_id = msg.get("id")
    op = msg.get("op")
    if not isinstance(op, str):
        return req_id, None, None, {"id": req_id, "ok": False, "error": "missing op"}
    if op == "ping":
        return req_id, op, {}, None
    if op != "tikz":
        return req_id, None, None, {"id": req_id, "ok": False, "error": f"unknown op: {op}"}
    args = msg.get("args")
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return req_id, None, None, {"id": req_id, "ok": False, "error": "args must be an object"}
    return req_id, op, args, None


def run_worker(
    extra_preamble_path: Path | None,
    *,
    no_cache: bool,
    rebuild_fmt: bool,
    default_font: str = "auto",
    default_weight: float | None = None,
    default_optical: bool = True,
) -> int:
    """Serve TikZ render requests concurrently over NDJSON stdio."""
    out_stream = sys.stdout.buffer
    orig_stdout = sys.stdout
    state: dict[str, object] = {
        "rebuild_rich": rebuild_fmt,
        "default_font": default_font,
        "default_weight": default_weight,
        "default_optical": default_optical,
        "_lock": threading.Lock(),
    }
    send_lock = threading.Lock()
    closed = threading.Event()
    pool: ThreadPoolExecutor | None = None

    def get_pool() -> ThreadPoolExecutor:
        nonlocal pool
        if pool is None:
            pool = new_pool(compile_workers(8), prefix="tikz-worker")
        return pool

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
            except BrokenPipeError:
                closed.set()

    def run_tikz_one(req_id: object, args: dict[str, object]) -> None:
        try:
            reply = handle_render_tikz(args, extra_preamble_path, no_cache, state)
            send({"id": req_id, **reply})
        except Exception as exc:
            send({"id": req_id, "ok": False, "error": str(exc)})

    sys.stdout = sys.stderr
    try:
        for raw_line in sys.stdin.buffer:
            if closed.is_set():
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
            elif op == "tikz" and args is not None:
                get_pool().submit(run_tikz_one, req_id, args)
    except (KeyboardInterrupt, BrokenPipeError):
        closed.set()
        return 0
    finally:
        if pool is not None:
            pool.shutdown(wait=not closed.is_set(), cancel_futures=closed.is_set())
        close_shared_render_client()
        sys.stdout = orig_stdout
    return 0
