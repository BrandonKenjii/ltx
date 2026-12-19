"""Stream and file filter mode (`texcat` / `ltx -f`)."""

from __future__ import annotations

import codecs
import os
import select
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from ltx.render.engine import LatexRenderer
from ltx.render.layout import layout_display_glyph, layout_inline_glyph
from ltx.render.types import RenderSpec, spec_key
from ltx.scanner import extract_tex_preamble, has_unclosed_block, scan_math
from ltx.terminal import TermMetrics, advance_col, extract_sgr, kitty_image_seq, strip_ansi_with_map
from ltx.util import is_diagram_expr

if TYPE_CHECKING:
    from ltx.optical.profile import OpticalProfile


def _emit_display_block(
    out: list[str],
    png: bytes,
    ic: int,
    ir: int,
    inner_sgr: str,
    tm: TermMetrics,
    indent: int,
    center: bool,
    col: int,
) -> int:
    if col > 0:
        out.append("\n")
    pad_cols = max(0, (tm.cols - ic) // 2) if center else indent
    if pad_cols > 0:
        out.append(" " * pad_cols)
    out.append(kitty_image_seq(png, ic, ir))
    if inner_sgr:
        out.append(inner_sgr)
    out.append("\n")
    return 0


def render_text_chunk(
    raw: str,
    renderer: LatexRenderer,
    tm: TermMetrics,
    inline_dpi: int,
    display_dpi: int,
    bg_hex: str | None = None,
    indent: int = 2,
    center: bool = False,
    strict: bool = False,
    col: int = 0,
    stats: dict[str, int] | None = None,
) -> tuple[str, int, list[str]]:
    """Render all LaTeX spans inside `raw` into Kitty graphics sequences."""
    if not tm.is_kitty:
        return raw, advance_col(raw, col, tm.cols), []

    plain, idx_map = strip_ansi_with_map(raw)
    spans = scan_math(plain)
    if not spans:
        return raw, advance_col(raw, col, tm.cols), []

    specs = [
        RenderSpec(
            expr=sp.expr,
            display=sp.display,
            is_env=sp.is_env,
            dpi=display_dpi if sp.display else inline_dpi,
            fg=renderer.fg,
            preamble_hash=renderer.preamble_hash,
        )
        for sp in spans
    ]
    glyphs, errors = renderer.render_batch(specs)

    out: list[str] = []
    err_list: list[str] = []
    cursor = 0

    for sp, spec in zip(spans, specs):
        raw_start = idx_map[sp.start]
        raw_end = idx_map[sp.end]
        if raw_start > cursor:
            before = raw[cursor:raw_start]
            out.append(before)
            col = advance_col(before, col, tm.cols)

        key = spec_key(spec)
        glyph = glyphs.get(key)
        if glyph is None:
            if strict and key in errors:
                err_list.append(f"{sp.expr!r}: {errors[key]}")
            raw_span = raw[raw_start:raw_end]
            out.append(raw_span)
            col = advance_col(raw_span, col, tm.cols)
            cursor = raw_end
            continue

        if stats is not None:
            stats["rendered"] = stats.get("rendered", 0) + 1

        inner_sgr = extract_sgr(raw[raw_start:raw_end])
        eff_weight = 1.0 if is_diagram_expr(sp.expr, sp.is_env) else renderer.weight

        if sp.display:
            png, ic, ir = layout_display_glyph(glyph, tm, bg_hex=bg_hex, indent=0 if center else indent, weight=eff_weight)
            if sp.is_whole_line and out:
                # Drop leading indentation on a display-only line to avoid a spurious blank line
                last = out[-1]
                nl_pos = last.rfind("\n")
                prefix = last[: nl_pos + 1] if nl_pos != -1 else ""
                suffix = last[nl_pos + 1 :]
                if strip_ansi_with_map(suffix)[0].strip() == "":
                    out[-1] = prefix + extract_sgr(suffix)
                    col = 0
            col = _emit_display_block(out, png, ic, ir, inner_sgr, tm, indent, center, col)
            if raw_end < len(raw) and raw[raw_end] == "\n":
                raw_end += 1
        else:
            png, ic, ir, promoted = layout_inline_glyph(
                glyph, tm, bg_hex=bg_hex, baseline_ratio=renderer.baseline_ratio, weight=eff_weight,
            )
            if promoted:
                col = _emit_display_block(out, png, ic, ir, inner_sgr, tm, indent, center, col)
            else:
                if col > 0 and col + ic > tm.cols:
                    out.append("\n")
                    col = 0
                out.append(kitty_image_seq(png, ic, ir))
                if inner_sgr:
                    out.append(inner_sgr)
                col = min(tm.cols, col + ic)

        cursor = raw_end

    if cursor < len(raw):
        tail = raw[cursor:]
        out.append(tail)
        col = advance_col(tail, col, tm.cols)

    return "".join(out), col, err_list


def stream_stdin(
    renderer: LatexRenderer,
    tm: TermMetrics,
    inline_dpi: int,
    display_dpi: int,
    bg_hex: str | None,
    indent: int,
    center: bool,
    strict: bool,
) -> int:
    fd = sys.stdin.fileno()
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    buf = ""
    col = 0
    had_err = False

    def _flush(chunk_text: str) -> None:
        nonlocal col, had_err
        rendered, col, errs = render_text_chunk(
            chunk_text, renderer, tm, inline_dpi, display_dpi, bg_hex, indent, center, strict, col
        )
        sys.stdout.write(rendered)
        sys.stdout.flush()
        for e in errs:
            had_err = True
            sys.stderr.write(f"ltx: {e}\n")

    while True:
        chunk = os.read(fd, 65536)
        if not chunk:
            buf += decoder.decode(b"", final=True)
            break
        buf += decoder.decode(chunk)
        # Coalesce immediately available bytes so pipes batch into a single latex call
        while select.select([fd], [], [], 0.015)[0]:
            more = os.read(fd, 65536)
            if not more:
                break
            buf += decoder.decode(more)

        if "\n" not in buf:
            continue
        last_nl = buf.rfind("\n") + 1
        candidate = buf[:last_nl]
        if has_unclosed_block(candidate) and len(candidate) < 65536:
            continue
        buf = buf[last_nl:]
        _flush(candidate)

    if buf:
        _flush(buf)
    return 1 if had_err else 0


def run_filter(
    prog: str,
    inputs: Sequence[str],
    renderer: LatexRenderer,
    tm: TermMetrics,
    *,
    fg: str,
    base_preamble: str,
    opt: OpticalProfile,
    inline_dpi: int,
    display_dpi: int,
    bg_hex: str | None,
    indent: int,
    center: bool,
    strict: bool,
    tex_mode: bool,
    no_cache: bool,
) -> int:
    if not inputs or list(inputs) == ["-"]:
        if tex_mode:
            raw = sys.stdin.read()
            macros, body = extract_tex_preamble(raw)
            r_use = LatexRenderer(fg, (base_preamble + "\n" + macros).strip(), no_cache, optical=opt) if macros else renderer
            rendered, _, errs = render_text_chunk(body, r_use, tm, inline_dpi, display_dpi, bg_hex, indent, center, strict)
            sys.stdout.write(rendered)
            for e in errs:
                sys.stderr.write(f"{prog}: {e}\n")
            return 1 if errs else 0
        return stream_stdin(renderer, tm, inline_dpi, display_dpi, bg_hex, indent, center, strict)

    had_err = False
    for fp in inputs:
        if fp == "-":
            if stream_stdin(renderer, tm, inline_dpi, display_dpi, bg_hex, indent, center, strict) != 0:
                had_err = True
            continue
        pth = Path(fp)
        if not pth.is_file():
            sys.stderr.write(f"{prog}: {fp}: No such file\n")
            had_err = True
            continue
        raw = pth.read_text(encoding="utf-8", errors="replace")
        r_use = renderer
        if tex_mode or pth.suffix.lower() == ".tex":
            macros, raw = extract_tex_preamble(raw)
            if macros:
                r_use = LatexRenderer(fg, (base_preamble + "\n" + macros).strip(), no_cache, optical=opt)
        rendered, _, errs = render_text_chunk(raw, r_use, tm, inline_dpi, display_dpi, bg_hex, indent, center, strict)
        sys.stdout.write(rendered)
        sys.stdout.flush()
        for e in errs:
            had_err = True
            sys.stderr.write(f"{prog}: {fp}: {e}\n")
    return 1 if had_err else 0
