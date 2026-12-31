"""Stream and file filter mode (`texcat` / `ltx -f`)."""

from __future__ import annotations

import codecs
import os
import select
import sys
from collections.abc import Sequence
from pathlib import Path

from ltx_cli.composite import (
    DisplayRow,
    DocumentScene,
    InlineGlyph,
    InlineRow,
    VisualRow,
    append_text_to_rows,
    drop_trailing_blank_indent,
    export_scene,
)
from ltx_cli.images import ImageSpan, load_image_glyph, scan_images
from ltx_cli.layout import layout_display_glyph, layout_inline_glyph, measure_glyph_cells
from ltx_cli.render_client import RemoteRenderer, RenderSpec, spec_key
from ltx_cli.scanner import (
    FencedDiagramSpan,
    extract_tex_preamble,
    has_unclosed_block,
    is_diagram_expr,
    scan_fenced_diagrams,
    scan_math,
)
from ltx_cli.terminal import (
    TermMetrics,
    active_fg_sgr,
    advance_col,
    extract_sgr,
    get_term_metrics,
    kitty_image_seq,
    strip_ansi_with_map,
)
from ltx_cli.theme import ansi_fg, load_theme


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
    sent_ids: set[int] | None = None,
    use_placeholders: bool | None = None,
) -> int:
    if col > 0:
        out.append("\n")
    pad_cols = max(0, (tm.cols - ic) // 2) if center else indent
    out.append(kitty_image_seq(
        png, ic, ir, pad_cols=pad_cols, sent_ids=sent_ids, use_placeholders=use_placeholders,
    ))
    if inner_sgr:
        out.append(inner_sgr)
    out.append("\n")
    return 0


def render_text_chunk(
    raw: str,
    renderer: RemoteRenderer,
    tm: TermMetrics,
    inline_dpi: int,
    display_dpi: int,
    bg_hex: str | None = None,
    indent: int = 2,
    center: bool = True,
    strict: bool = False,
    col: int = 0,
    stats: dict[str, int] | None = None,
    collector: list[VisualRow] | None = None,
    *,
    base_dir: Path | None = None,
    render_images: bool = True,
    include_fenced_math: bool = False,
    use_placeholders: bool | None = None,
    typst_comments: bool = False,
    theme: dict[str, str] | None = None,
) -> tuple[str, int, list[str]]:
    """Render all LaTeX/Typst spans and local PNG references inside `raw` into Kitty graphics sequences."""
    if not tm.is_kitty and collector is None:
        return raw, advance_col(raw, col, tm.cols), []

    plain, idx_map = strip_ansi_with_map(raw)
    fenced_typst: list[FencedDiagramSpan] = []
    if renderer.typst_mode:
        from ltx_cli.typst import scan_fenced_typst, scan_typst_math

        spans = scan_typst_math(plain, skip_comments=typst_comments)
        fenced_diagrams: list[FencedDiagramSpan] = []
        if include_fenced_math:
            fenced_typst = scan_fenced_typst(plain)
    else:
        spans = scan_math(plain, include_fenced_math=include_fenced_math)
        fenced_diagrams = scan_fenced_diagrams(plain) if include_fenced_math else []
        if include_fenced_math:
            from ltx_cli.typst import scan_fenced_typst

            fenced_typst = scan_fenced_typst(plain)
    math_ranges = [(sp.start, sp.end) for sp in spans]
    img_spans: list[ImageSpan] = (
        scan_images(plain, base_dir=base_dir, exclude_ranges=math_ranges) if render_images else []
    )
    if not spans and not img_spans and not fenced_diagrams and not fenced_typst:
        if collector is not None:
            append_text_to_rows(collector, raw)
        return raw, advance_col(raw, col, tm.cols), []

    regular_specs: list[RenderSpec] = []
    regular_idx: dict[int, RenderSpec] = {}
    tikz_items: list[tuple[str, int]] = []
    math_tikz_idx: dict[int, int] = {}
    typst_specs: list[object] = []
    typst_math_idx: dict[int, object] = {}
    typst_fenced_idx: dict[int, object] = {}
    typst_glyphs: dict[str, list[object]] = {}
    typst_errors: dict[str, str] = {}

    typ_pre = ""
    typ_pre_hash = "default"
    if renderer.typst_mode or fenced_typst:
        from ltx_cli.typst import (
            TypstSpec,
            render_typst_batch,
            resolve_typst_preamble,
            typst_spec_key,
            typst_theme_sig,
        )

        typ_pre, typ_pre_hash = resolve_typst_preamble(
            base_dir,
            plain,
            extra_preamble=renderer.typst_preamble,
            extract_local=renderer.typst_mode,
        )
        if renderer.typst_mode:
            for s_idx, sp in enumerate(spans):
                ts = TypstSpec(
                    expr=sp.expr,
                    display=sp.display,
                    dpi=display_dpi if sp.display else inline_dpi,
                    fg=renderer.fg,
                    is_snippet=False,
                    preamble_hash=typ_pre_hash,
                )
                typst_specs.append(ts)
                typst_math_idx[s_idx] = ts
        if fenced_typst:
            tsig = typst_theme_sig(theme)
            rsig = str(base_dir.resolve()) if base_dir is not None else ""
            for t_idx, diag in enumerate(fenced_typst):
                ts = TypstSpec(
                    expr=diag.code,
                    display=True,
                    dpi=display_dpi,
                    fg=renderer.fg,
                    is_snippet=True,
                    preamble_hash=typ_pre_hash,
                    theme_sig=tsig,
                    root_sig=rsig,
                )
                typst_specs.append(ts)
                typst_fenced_idx[t_idx] = ts
    if not renderer.typst_mode:
        for s_idx, sp in enumerate(spans):
            if is_diagram_expr(sp.expr, sp.is_env):
                math_tikz_idx[s_idx] = len(tikz_items)
                tikz_items.append((sp.expr, display_dpi))
            else:
                spec = RenderSpec(
                    expr=sp.expr,
                    display=sp.display,
                    is_env=sp.is_env,
                    dpi=display_dpi if sp.display else inline_dpi,
                    fg=renderer.fg,
                    preamble_hash=renderer.preamble_hash,
                )
                regular_specs.append(spec)
                regular_idx[s_idx] = spec

    fenced_tikz_base = len(tikz_items)
    for diag in fenced_diagrams:
        tikz_items.append((diag.code, display_dpi))

    glyphs, errors = renderer.render_batch(regular_specs) if regular_specs else ({}, {})
    tikz_glyphs, tikz_errors = (
        renderer.render_tikz_batch(tikz_items, bg=bg_hex, card=False) if tikz_items else ({}, {})
    )
    if typst_specs:
        typst_glyphs, typst_errors = render_typst_batch(  # type: ignore[assignment]
            typst_specs,  # type: ignore[arg-type]
            preamble=typ_pre,
            no_cache=renderer.no_cache,
            theme=theme,
            base_dir=base_dir,
        )

    # Merge math, TikZ diagram, Typst snippet, and image events in plain-text order
    events: list[tuple[int, int, int, str, object, object]] = []
    err_list: list[str] = []
    ev_order = 0
    for s_idx, sp in enumerate(spans):
        if renderer.typst_mode:
            ts = typst_math_idx[s_idx]
            tk = typst_spec_key(ts)  # type: ignore[arg-type]
            tg_list = typst_glyphs.get(tk)
            gl = tg_list[0] if tg_list else None
            events.append((sp.start, sp.end, ev_order, "typst_math", sp, (gl, typst_errors.get(tk))))
        elif s_idx in math_tikz_idx:
            ti = math_tikz_idx[s_idx]
            events.append((sp.start, sp.end, ev_order, "tikz_math", sp, (tikz_glyphs.get(ti), tikz_errors.get(ti))))
        else:
            events.append((sp.start, sp.end, ev_order, "math", sp, regular_idx[s_idx]))
        ev_order += 1
    for d_idx, diag in enumerate(fenced_diagrams):
        ti = fenced_tikz_base + d_idx
        d_glyphs = tikz_glyphs.get(ti)
        if not d_glyphs:
            if strict and ti in tikz_errors:
                err_list.append(f"{diag.code!r}: {tikz_errors[ti]}")
            continue
        if diag.replace:
            events.append((diag.start, diag.end, ev_order, "tikz_replace", diag, d_glyphs))
        else:
            events.append((diag.end, diag.end, ev_order, "tikz_append", diag, d_glyphs))
        ev_order += 1
    for t_idx, diag in enumerate(fenced_typst):
        tk = typst_spec_key(typst_fenced_idx[t_idx])  # type: ignore[arg-type]
        t_glyphs = typst_glyphs.get(tk)
        if not t_glyphs:
            if strict and tk in typst_errors:
                err_list.append(f"{diag.code!r}: {typst_errors[tk]}")
            continue
        events.append((diag.start, diag.end, ev_order, "typst_replace", diag, t_glyphs))
        ev_order += 1
    for img in img_spans:
        ig = load_image_glyph(img.path)
        if ig is None:
            continue
        if img.replace:
            events.append((img.start, img.end, ev_order, "img_replace", img, ig))
        else:
            nl = plain.find("\n", img.end)
            line_end = len(plain) if nl == -1 else nl
            events.append((line_end, line_end, ev_order, "img_append", img, ig))
        ev_order += 1
    events.sort(key=lambda e: (e[0], e[1], e[2]))

    out: list[str] = []
    sent_ids: set[int] = set()
    cursor = 0

    for ev_start, ev_end, _, kind, payload, extra in events:
        raw_start = idx_map[ev_start]
        raw_end = idx_map[ev_end]

        if kind == "img_append":
            img = payload  # type: ignore[assignment]
            ig = extra     # type: ignore[assignment]
            if raw_start > cursor:
                before = raw[cursor:raw_start]
                out.append(before)
                if collector is not None:
                    append_text_to_rows(collector, before)
                col = advance_col(before, col, tm.cols)
            if raw_start >= cursor:
                if raw_start < len(raw) and raw[raw_start] == "\n":
                    out.append("\n")
                    if collector is not None:
                        collector.append(InlineRow())
                    col = 0
                    cursor = raw_start + 1
                else:
                    cursor = raw_start
            if stats is not None:
                stats["rendered"] = stats.get("rendered", 0) + 1
            raw_img_ref = str(img.path)
            if tm.is_kitty:
                png, ic, ir = layout_display_glyph(ig, tm, bg_hex=bg_hex, indent=0 if center else indent, weight=1.0)
                col = _emit_display_block(out, png, ic, ir, "", tm, indent, center, col, sent_ids=sent_ids, use_placeholders=use_placeholders)
                if collector is not None:
                    collector.append(DisplayRow(
                        glyph=ig, weight=1.0, bg_hex=bg_hex,
                        indent=indent, center=center, cols=ic, rows=ir, raw_text=raw_img_ref,
                    ))
                    collector.append(InlineRow())
            elif collector is not None:
                collector.append(DisplayRow(
                    glyph=ig, weight=1.0, bg_hex=bg_hex,
                    indent=indent, center=center, raw_text=raw_img_ref,
                ))
                collector.append(InlineRow())
            continue

        if kind == "tikz_append":
            diag = payload  # type: ignore[assignment]
            d_glyphs = extra  # type: ignore[assignment]
            if raw_start > cursor:
                before = raw[cursor:raw_start]
                out.append(before)
                if collector is not None:
                    append_text_to_rows(collector, before)
                col = advance_col(before, col, tm.cols)
            if raw_start >= cursor:
                if raw_start < len(raw) and raw[raw_start] == "\n":
                    out.append("\n")
                    if collector is not None:
                        collector.append(InlineRow())
                    col = 0
                    cursor = raw_start + 1
                else:
                    cursor = raw_start
            for pg_idx, gl in enumerate(d_glyphs):
                if stats is not None:
                    stats["rendered"] = stats.get("rendered", 0) + 1
                if tm.is_kitty:
                    png, ic, ir = layout_display_glyph(gl, tm, bg_hex=bg_hex, indent=0 if center else indent, weight=1.0)
                    col = _emit_display_block(out, png, ic, ir, "", tm, indent, center, col, sent_ids=sent_ids, use_placeholders=use_placeholders)
                    if collector is not None:
                        collector.append(DisplayRow(
                            glyph=gl, weight=1.0, bg_hex=bg_hex,
                            indent=indent, center=center, cols=ic, rows=ir, raw_text=diag.code,
                            tikz_code=diag.code, tikz_dpi=display_dpi, tikz_page=pg_idx,
                        ))
                        collector.append(InlineRow())
                elif collector is not None:
                    collector.append(DisplayRow(
                        glyph=gl, weight=1.0, bg_hex=bg_hex,
                        indent=indent, center=center, raw_text=diag.code,
                        tikz_code=diag.code, tikz_dpi=display_dpi, tikz_page=pg_idx,
                    ))
                    collector.append(InlineRow())
            continue

        if raw_start < cursor:
            continue
        if raw_start > cursor:
            before = raw[cursor:raw_start]
            out.append(before)
            if collector is not None:
                append_text_to_rows(collector, before)
            col = advance_col(before, col, tm.cols)

        if kind in ("tikz_replace", "tikz_math", "typst_replace"):
            raw_span = raw[raw_start:raw_end]
            inner_sgr = extract_sgr(raw_span)
            is_typst_snip = kind == "typst_replace"
            if kind == "tikz_math":
                sp_t = payload  # type: ignore[assignment]
                d_glyphs, t_err = extra  # type: ignore[misc]
                whole_line = sp_t.is_whole_line
                raw_label = sp_t.expr
            else:
                diag_t = payload  # type: ignore[assignment]
                d_glyphs = extra  # type: ignore[assignment]
                t_err = None
                whole_line = True
                raw_label = diag_t.code

            if not d_glyphs:
                if strict and t_err:
                    err_list.append(f"{raw_label!r}: {t_err}")
                out.append(raw_span)
                if collector is not None:
                    append_text_to_rows(collector, raw_span)
                col = advance_col(raw_span, col, tm.cols)
                cursor = raw_end
                continue

            if tm.is_kitty:
                if whole_line and out:
                    last = out[-1]
                    nl_pos = last.rfind("\n")
                    prefix = last[: nl_pos + 1] if nl_pos != -1 else ""
                    suffix = last[nl_pos + 1 :]
                    if strip_ansi_with_map(suffix)[0].strip() == "":
                        out[-1] = prefix + extract_sgr(suffix)
                        col = 0
                if collector is not None and whole_line:
                    drop_trailing_blank_indent(collector)
                for pg_idx, gl in enumerate(d_glyphs):
                    if stats is not None:
                        stats["rendered"] = stats.get("rendered", 0) + 1
                    png, ic, ir = layout_display_glyph(gl, tm, bg_hex=bg_hex, indent=0 if center else indent, weight=1.0)
                    col = _emit_display_block(out, png, ic, ir, inner_sgr, tm, indent, center, col, sent_ids=sent_ids, use_placeholders=use_placeholders)
                    if collector is not None:
                        collector.append(DisplayRow(
                            glyph=gl, weight=1.0, bg_hex=bg_hex,
                            indent=indent, center=center, cols=ic, rows=ir, raw_text=raw_span,
                            tikz_code=None if is_typst_snip else raw_label,
                            tikz_dpi=None if is_typst_snip else display_dpi,
                            tikz_page=pg_idx,
                        ))
                        collector.append(InlineRow())
                if raw_end < len(raw) and raw[raw_end] == "\n":
                    raw_end += 1
            else:
                out.append(raw_span)
                col = advance_col(raw_span, col, tm.cols)
                if collector is not None:
                    if whole_line:
                        drop_trailing_blank_indent(collector)
                    for pg_idx, gl in enumerate(d_glyphs):
                        collector.append(DisplayRow(
                            glyph=gl, weight=1.0, bg_hex=bg_hex,
                            indent=indent, center=center, raw_text=raw_span,
                            tikz_code=None if is_typst_snip else raw_label,
                            tikz_dpi=None if is_typst_snip else display_dpi,
                            tikz_page=pg_idx,
                        ))
                        collector.append(InlineRow())
                    if raw_end < len(raw) and raw[raw_end] == "\n":
                        out.append("\n")
                        col = 0
                        raw_end += 1
            cursor = raw_end
            continue

        if kind == "img_replace":
            img = payload  # type: ignore[assignment]
            ig = extra     # type: ignore[assignment]
            raw_span = raw[raw_start:raw_end]
            inner_sgr = extract_sgr(raw_span)
            ls = plain.rfind("\n", 0, img.start) + 1
            le = plain.find("\n", img.end)
            if le == -1:
                le = len(plain)
            whole_line = plain[ls : img.start].strip() == "" and plain[img.end : le].strip() == ""
            if stats is not None:
                stats["rendered"] = stats.get("rendered", 0) + 1
            if tm.is_kitty:
                png, ic, ir = layout_display_glyph(ig, tm, bg_hex=bg_hex, indent=0 if center else indent, weight=1.0)
                if whole_line and out:
                    last = out[-1]
                    nl_pos = last.rfind("\n")
                    prefix = last[: nl_pos + 1] if nl_pos != -1 else ""
                    suffix = last[nl_pos + 1 :]
                    if strip_ansi_with_map(suffix)[0].strip() == "":
                        out[-1] = prefix + extract_sgr(suffix)
                        col = 0
                col = _emit_display_block(out, png, ic, ir, inner_sgr, tm, indent, center, col, sent_ids=sent_ids, use_placeholders=use_placeholders)
                if collector is not None:
                    if whole_line:
                        drop_trailing_blank_indent(collector)
                    collector.append(DisplayRow(
                        glyph=ig, weight=1.0, bg_hex=bg_hex,
                        indent=indent, center=center, cols=ic, rows=ir, raw_text=raw_span,
                    ))
                    collector.append(InlineRow())
                if raw_end < len(raw) and raw[raw_end] == "\n":
                    raw_end += 1
            else:
                out.append(raw_span)
                col = advance_col(raw_span, col, tm.cols)
                if collector is not None:
                    if whole_line:
                        drop_trailing_blank_indent(collector)
                    collector.append(DisplayRow(
                        glyph=ig, weight=1.0, bg_hex=bg_hex,
                        indent=indent, center=center, raw_text=raw_span,
                    ))
                    collector.append(InlineRow())
                    if raw_end < len(raw) and raw[raw_end] == "\n":
                        out.append("\n")
                        col = 0
                        raw_end += 1
            cursor = raw_end
            continue

        sp = payload  # type: ignore[assignment]
        if kind == "typst_math":
            spec = None
            glyph, t_err = extra  # type: ignore[misc]
            raw_span = raw[raw_start:raw_end]
            if glyph is None:
                if strict and t_err:
                    err_list.append(f"{sp.expr!r}: {t_err}")
                out.append(raw_span)
                if collector is not None:
                    append_text_to_rows(collector, raw_span)
                col = advance_col(raw_span, col, tm.cols)
                cursor = raw_end
                continue
        else:
            spec = extra  # type: ignore[assignment]
            key = spec_key(spec)
            glyph = glyphs.get(key)
            raw_span = raw[raw_start:raw_end]
            if glyph is None:
                if strict and key in errors:
                    err_list.append(f"{sp.expr!r}: {errors[key]}")
                out.append(raw_span)
                if collector is not None:
                    append_text_to_rows(collector, raw_span)
                col = advance_col(raw_span, col, tm.cols)
                cursor = raw_end
                continue

        if stats is not None:
            stats["rendered"] = stats.get("rendered", 0) + 1

        inner_sgr = extract_sgr(raw_span)
        eff_weight = renderer.weight

        if sp.display:
            if tm.is_kitty:
                png, ic, ir = layout_display_glyph(glyph, tm, bg_hex=bg_hex, indent=0 if center else indent, weight=eff_weight)
                if sp.is_whole_line and out:
                    last = out[-1]
                    nl_pos = last.rfind("\n")
                    prefix = last[: nl_pos + 1] if nl_pos != -1 else ""
                    suffix = last[nl_pos + 1 :]
                    if strip_ansi_with_map(suffix)[0].strip() == "":
                        out[-1] = prefix + extract_sgr(suffix)
                        col = 0
                col = _emit_display_block(out, png, ic, ir, inner_sgr, tm, indent, center, col, sent_ids=sent_ids, use_placeholders=use_placeholders)
                if collector is not None:
                    if sp.is_whole_line:
                        drop_trailing_blank_indent(collector)
                    collector.append(DisplayRow(
                        glyph=glyph, weight=eff_weight, bg_hex=bg_hex,
                        indent=indent, center=center, cols=ic, rows=ir, raw_text=raw_span,
                        spec=spec,
                    ))
                    collector.append(InlineRow())
                if raw_end < len(raw) and raw[raw_end] == "\n":
                    raw_end += 1
            else:
                out.append(raw_span)
                col = advance_col(raw_span, col, tm.cols)
                if collector is not None:
                    if sp.is_whole_line:
                        drop_trailing_blank_indent(collector)
                    collector.append(DisplayRow(
                        glyph=glyph, weight=eff_weight, bg_hex=bg_hex,
                        indent=indent, center=center, raw_text=raw_span,
                        spec=spec,
                    ))
                    collector.append(InlineRow())
                    if raw_end < len(raw) and raw[raw_end] == "\n":
                        out.append("\n")
                        col = 0
                        raw_end += 1
        else:
            if tm.is_kitty:
                png, ic, ir, promoted = layout_inline_glyph(
                    glyph, tm, bg_hex=bg_hex, baseline_ratio=renderer.baseline_ratio, weight=eff_weight,
                    indent=indent, center=center,
                )
                if promoted:
                    col = _emit_display_block(out, png, ic, ir, inner_sgr, tm, indent, center, col, sent_ids=sent_ids, use_placeholders=use_placeholders)
                    if collector is not None:
                        collector.append(DisplayRow(
                            glyph=glyph, weight=eff_weight, bg_hex=bg_hex,
                            indent=indent, center=center, cols=ic, rows=ir, raw_text=raw_span,
                            spec=spec,
                        ))
                        collector.append(InlineRow())
                else:
                    if col > 0 and col + ic > tm.cols:
                        out.append("\n")
                        if collector is not None:
                            collector.append(InlineRow())
                        col = 0
                    restore_fg = active_fg_sgr(raw[:raw_start])
                    out.append(kitty_image_seq(
                        png, ic, ir, restore_fg=restore_fg, sent_ids=sent_ids, use_placeholders=use_placeholders,
                    ))
                    if inner_sgr:
                        out.append(inner_sgr)
                    if collector is not None:
                        if not collector or not isinstance(collector[-1], InlineRow):
                            collector.append(InlineRow())
                        collector[-1].items.append(InlineGlyph(
                            glyph=glyph, weight=eff_weight, bg_hex=bg_hex, cols=ic,
                            raw_text=raw_span, spec=spec,
                        ))
                    col = min(tm.cols, col + ic)
            else:
                ic, ir, promoted = measure_glyph_cells(
                    glyph, tm, display=False, indent=indent, center=center,
                )
                out.append(raw_span)
                col = advance_col(raw_span, col, tm.cols)
                if collector is not None:
                    if promoted:
                        collector.append(DisplayRow(
                            glyph=glyph, weight=eff_weight, bg_hex=bg_hex,
                            indent=indent, center=center, cols=ic, rows=ir, raw_text=raw_span,
                            spec=spec,
                        ))
                        collector.append(InlineRow())
                    else:
                        if not collector or not isinstance(collector[-1], InlineRow):
                            collector.append(InlineRow())
                        collector[-1].items.append(InlineGlyph(
                            glyph=glyph, weight=eff_weight, bg_hex=bg_hex, cols=ic,
                            raw_text=raw_span, spec=spec,
                        ))

        cursor = raw_end

    if cursor < len(raw):
        tail = raw[cursor:]
        out.append(tail)
        if collector is not None:
            append_text_to_rows(collector, tail)
        col = advance_col(tail, col, tm.cols)

    return "".join(out), col, err_list


def _term_font_args(renderer: RemoteRenderer) -> tuple[str | None, float]:
    opt = renderer.optical
    return opt.term_path, opt.cell_height_pct


def stream_stdin(
    renderer: RemoteRenderer,
    tm: TermMetrics,
    inline_dpi: int,
    display_dpi: int,
    bg_hex: str | None,
    indent: int,
    center: bool,
    strict: bool,
    *,
    scene: DocumentScene | None = None,
    prog: str = "ltx",
    suppress_stdout: bool = False,
    theme: dict[str, str] | None = None,
) -> int:
    fd = sys.stdin.fileno()
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    buf = ""
    col = 0
    had_err = False

    def _flush(chunk_text: str) -> None:
        nonlocal col, had_err
        collector = scene.items if scene is not None else None
        rendered, col, errs = render_text_chunk(
            chunk_text, renderer, tm, inline_dpi, display_dpi, bg_hex, indent, center, strict, col,
            collector=collector, theme=theme,
        )
        if not suppress_stdout:
            sys.stdout.write(rendered)
            sys.stdout.flush()
        for e in errs:
            had_err = True
            sys.stderr.write(f"{prog}: {e}\n")

    while True:
        chunk = os.read(fd, 65536)
        if not chunk:
            buf += decoder.decode(b"", final=True)
            break
        buf += decoder.decode(chunk)
        while select.select([fd], [], [], 0.015)[0]:
            more = os.read(fd, 65536)
            if not more:
                break
            buf += decoder.decode(more)

        if "\n" not in buf:
            continue
        last_nl = buf.rfind("\n") + 1
        candidate = buf[:last_nl]
        if has_unclosed_block(candidate, typst_mode=renderer.typst_mode) and len(candidate) < 65536:
            continue
        buf = buf[last_nl:]
        _flush(candidate)

    if buf:
        _flush(buf)
    return 1 if had_err else 0


def run_filter(
    prog: str,
    inputs: Sequence[str],
    renderer: RemoteRenderer,
    tm: TermMetrics,
    *,
    fg: str,
    inline_dpi: int,
    display_dpi: int,
    bg_hex: str | None,
    indent: int,
    center: bool,
    strict: bool,
    tex_mode: bool,
    copy: bool = False,
    card: bool = False,
    theme: dict[str, str] | None = None,
    watch: bool = False,
    pager: bool = False,
    out_path: Path | None = None,
    scale: float = 1.0,
    explicit_dpi: int | None = None,
) -> int:
    import time

    pal = theme if theme is not None else load_theme()
    need_scene = bool(copy or out_path)
    scene = DocumentScene()
    scene_renderer = renderer
    had_err = False

    def _dpis_for(r_use: RemoteRenderer, cur_tm: TermMetrics) -> tuple[int, int]:
        if explicit_dpi is not None:
            return explicit_dpi, explicit_dpi
        return r_use.optical.inline_dpi(cur_tm.ch, scale), r_use.optical.display_dpi(cur_tm.ch, scale)

    def _prepare_text(raw_text: str, r_use: RemoteRenderer) -> str:
        if r_use.typst_mode:
            from ltx_cli.typst import resolve_typst_eq_refs

            return resolve_typst_eq_refs(raw_text)
        from ltx_cli.notes import resolve_latex_eq_refs

        return resolve_latex_eq_refs(raw_text)

    def _emit_chunk(
        raw_text: str,
        r_use: RemoteRenderer,
        cur_tm: TermMetrics,
        label: str = "",
        base_dir: Path | None = None,
        *,
        typst_comments: bool = False,
        clear: bool = False,
    ) -> None:
        nonlocal had_err
        collector = scene.items if need_scene else None
        prepared = _prepare_text(raw_text, r_use)
        in_d, disp_d = _dpis_for(r_use, cur_tm) if clear else (inline_dpi, display_dpi)
        rendered, _, errs = render_text_chunk(
            prepared, r_use, cur_tm, in_d, disp_d, bg_hex, indent, center, strict,
            collector=collector, base_dir=base_dir, typst_comments=typst_comments, theme=pal,
        )
        if out_path is None:
            if clear:
                if cur_tm.is_kitty:
                    sys.stdout.write("\x1b_Ga=d,d=a,q=2\x1b\\")
                sys.stdout.write("\x1b[2J\x1b[3J\x1b[H")
            sys.stdout.write(rendered)
            sys.stdout.flush()
        for e in errs:
            had_err = True
            prefix = f"{prog}: {label}: " if label else f"{prog}: "
            sys.stderr.write(f"{prefix}{e}\n")

    # Single-file PDF export for `.typ` notes (`ltx -f -o notes.pdf notes.typ`)
    if out_path is not None and out_path.suffix.lower() == ".pdf":
        if inputs and len(inputs) == 1 and inputs[0] != "-":
            pth = Path(inputs[0])
            if pth.is_file() and pth.suffix.lower() == ".typ":
                from ltx_cli.typst import compile_typst_pdf

                ok, err = compile_typst_pdf(pth, out_path, root=pth.resolve().parent)
                if not ok:
                    sys.stderr.write(f"{prog}: {err}\n")
                    return 1
                sys.stderr.write(f"Saved {out_path}\n")
                return 0
        sys.stderr.write(f"{prog}: PDF export (-o {out_path}) is only supported for a single .typ file\n")
        return 1

    if pager and inputs and len(inputs) == 1 and inputs[0] != "-" and sys.stdout.isatty():
        pth = Path(inputs[0])
        if not pth.is_file():
            sys.stderr.write(f"{prog}: {inputs[0]}: No such file\n")
            return 1
        try:
            raw = pth.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            sys.stderr.write(f"{prog}: {inputs[0]}: {exc}\n")
            return 1
        is_typ = pth.suffix.lower() == ".typ"
        r_use = renderer.with_typst(True) if is_typ else renderer
        if not is_typ and (tex_mode or pth.suffix.lower() == ".tex"):
            macros, raw = extract_tex_preamble(raw)
            if macros:
                r_use = renderer.with_preamble(macros)
        from ltx_cli.modes.pager import run_pager

        prepared = _prepare_text(raw, r_use)

        def _render_page(cur_tm: TermMetrics) -> str:
            in_d, disp_d = _dpis_for(r_use, cur_tm)
            return render_text_chunk(
                prepared, r_use, cur_tm, in_d, disp_d, bg_hex, indent, center, strict,
                base_dir=pth.resolve().parent, use_placeholders=True,
                typst_comments=is_typ or r_use.typst_mode, theme=pal,
            )[0]

        return run_pager(_render_page, tm, pal, title=pth.name)

    if watch and inputs and len(inputs) == 1 and inputs[0] != "-":
        pth = Path(inputs[0])
        if not pth.is_file():
            sys.stderr.write(f"{prog}: {inputs[0]}: No such file\n")
            return 1
        force_kitty = tm.is_kitty
        last_mt = -1
        dim = ansi_fg(pal.get("FG_DARK", "#7d8b82"))
        try:
            while True:
                try:
                    mt = pth.stat().st_mtime_ns
                except OSError:
                    time.sleep(0.3)
                    continue
                if mt != last_mt:
                    last_mt = mt
                    try:
                        raw = pth.read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        time.sleep(0.3)
                        continue
                    is_typ = pth.suffix.lower() == ".typ"
                    r_use = renderer.with_typst(True) if is_typ else renderer
                    if not is_typ and (tex_mode or pth.suffix.lower() == ".tex"):
                        macros, raw = extract_tex_preamble(raw)
                        if macros:
                            r_use = renderer.with_preamble(macros)
                    scene.items.clear()
                    cur_tm = get_term_metrics(force_kitty=force_kitty)
                    _emit_chunk(
                        raw, r_use, cur_tm, label=inputs[0], base_dir=pth.resolve().parent,
                        typst_comments=is_typ or r_use.typst_mode, clear=True,
                    )
                    if need_scene:
                        export_scene(
                            prog, scene, cur_tm, pal, fg=fg, bg_hex=bg_hex, card=card,
                            renderer=r_use, out_path=out_path, copy=copy,
                        )
                    sys.stderr.write(f"{dim}Watching {pth.name}… (Ctrl+C to stop)\x1b[0m\n")
                time.sleep(0.3)
        except KeyboardInterrupt:
            return 0

    if not inputs or list(inputs) == ["-"]:
        if tex_mode:
            raw = sys.stdin.read()
            macros, body = extract_tex_preamble(raw)
            r_use = renderer.with_preamble(macros) if macros else renderer
            scene_renderer = r_use
            _emit_chunk(body, r_use, tm)
        else:
            if stream_stdin(
                renderer, tm, inline_dpi, display_dpi, bg_hex, indent, center, strict,
                scene=scene if need_scene else None,
                prog=prog,
                suppress_stdout=(out_path is not None),
                theme=pal,
            ) != 0:
                had_err = True
    else:
        for fp in inputs:
            if fp == "-":
                if stream_stdin(
                    renderer, tm, inline_dpi, display_dpi, bg_hex, indent, center, strict,
                    scene=scene if need_scene else None,
                    prog=prog,
                    suppress_stdout=(out_path is not None),
                    theme=pal,
                ) != 0:
                    had_err = True
                continue
            pth = Path(fp)
            if not pth.is_file():
                sys.stderr.write(f"{prog}: {fp}: No such file\n")
                had_err = True
                continue
            try:
                raw = pth.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                sys.stderr.write(f"{prog}: {fp}: {exc}\n")
                had_err = True
                continue
            r_use = renderer
            is_typ = pth.suffix.lower() == ".typ"
            if is_typ:
                r_use = renderer.with_typst(True)
                if len(inputs) == 1:
                    scene_renderer = r_use
            elif tex_mode or pth.suffix.lower() == ".tex":
                macros, raw = extract_tex_preamble(raw)
                if macros:
                    r_use = renderer.with_preamble(macros)
                    if len(inputs) == 1:
                        scene_renderer = r_use
            _emit_chunk(raw, r_use, tm, label=fp, base_dir=pth.resolve().parent, typst_comments=is_typ or r_use.typst_mode)

    if need_scene:
        if export_scene(
            prog, scene, tm, pal, fg=fg, bg_hex=bg_hex, card=card,
            renderer=scene_renderer, out_path=out_path, copy=copy,
        ):
            had_err = True
    return 1 if had_err else 0
