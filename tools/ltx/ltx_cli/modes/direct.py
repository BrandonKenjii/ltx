"""Direct single-expression and mixed-prose rendering mode (`ltx 'EXPR'`)."""

from __future__ import annotations

import argparse
import sys

from ltx_cli.composite import DocumentScene, copy_scene_to_clipboard
from ltx_cli.constants import EXPORT_DPI
from ltx_cli.layout import layout_display_glyph, layout_inline_glyph
from ltx_cli.modes.filter import _term_font_args, render_text_chunk
from ltx_cli.render_client import RemoteRenderer, RenderSpec, spec_key
from ltx_cli.scanner import is_diagram_expr, scan_math, strip_outer_delims
from ltx_cli.terminal import TermMetrics, copy_png_to_clipboard, kitty_image_seq


def run_direct(
    prog: str,
    args: argparse.Namespace,
    renderer: RemoteRenderer,
    tm: TermMetrics,
    theme: dict[str, str],
    *,
    fg: str,
    bg: str | None,
    inline_dpi: int,
    display_dpi: int,
) -> int:
    text = " ".join(args.inputs).strip()
    if not text:
        return 0

    # Mixed prose with embedded delimiters (supported with -c; -o stays single-expression)
    if not (args.out or args.display or args.inline):
        if renderer.typst_mode:
            from ltx_cli.typst import scan_typst_math

            spans = scan_typst_math(text)
        else:
            spans = scan_math(text)
        if spans and not (len(spans) == 1 and spans[0].start == 0 and spans[0].end == len(text)):
            had_err = False
            scene = DocumentScene()
            rendered, _, errs = render_text_chunk(
                text, renderer, tm, inline_dpi, display_dpi, bg, args.indent, args.center, True,
                collector=scene.items if args.copy else None,
            )
            for e in errs:
                had_err = True
                sys.stderr.write(f"{prog}: {e}\n")
            if args.copy:
                font_path, cell_pct = _term_font_args(renderer)
                ok, msg = copy_scene_to_clipboard(
                    scene, tm, theme, fg=fg, bg_hex=bg, card=args.card,
                    baseline_ratio=renderer.baseline_ratio,
                    term_font_path=font_path, cell_height_pct=cell_pct,
                    renderer=renderer,
                )
                if ok:
                    sys.stderr.write(f"{msg}\n")
                else:
                    sys.stderr.write(f"{prog}: {msg}\n")
                    had_err = True
            sys.stdout.write(rendered + "\n")
            sys.stdout.flush()
            return 1 if had_err else 0

    if renderer.typst_mode:
        from ltx_cli.typst import (
            TypstSpec,
            render_typst_batch,
            render_typst_export,
            strip_outer_typst_delims,
            typst_spec_key,
        )

        inner, forced_disp = strip_outer_typst_delims(text)
        is_env = False
        if args.inline:
            disp = False
        elif args.display:
            disp = True
        elif forced_disp is not None:
            disp = forced_disp
        else:
            disp = True

        export_mode = bool(args.out or args.copy)
        export_dpi = args.dpi if args.dpi else EXPORT_DPI
        term_dpi = args.dpi if args.dpi else (display_dpi if disp else inline_dpi)
        eff_w = renderer.weight
        had_err = False

        if export_mode:
            exp_path, err = render_typst_export(
                inner,
                display=disp,
                dpi=export_dpi,
                fg=fg,
                bg=bg,
                card=args.card,
                weight=eff_w,
                theme=theme,
                no_cache=renderer.no_cache,
            )
            if exp_path is None:
                sys.stderr.write(f"{prog}: {err or 'typst render failed'}\n")
                return 1
            png = exp_path.read_bytes()
            if args.out:
                args.out.parent.mkdir(parents=True, exist_ok=True)
                args.out.write_bytes(png)
                if not args.copy:
                    sys.stderr.write(f"Saved {args.out}\n")
            if args.copy:
                if copy_png_to_clipboard(png):
                    sys.stderr.write("Copied PNG to clipboard\n")
                else:
                    sys.stderr.write(f"{prog}: wl-copy/xclip failed\n")
                    had_err = True
            if args.out:
                return 1 if had_err else 0

        if not tm.is_kitty:
            sys.stdout.write(text + "\n")
            return 1 if had_err else 0

        tspec = TypstSpec(expr=inner, display=disp, dpi=term_dpi, fg=fg, is_snippet=False)
        tkey = typst_spec_key(tspec)
        tglyphs, terrors = render_typst_batch([tspec], no_cache=renderer.no_cache, theme=theme)
        tlist = tglyphs.get(tkey)
        if not tlist:
            sys.stderr.write(f"{prog}: {terrors.get(tkey, 'typst render failed')}\n")
            return 1
        term_glyph = tlist[0]
        if disp:
            png, ic, ir = layout_display_glyph(term_glyph, tm, bg_hex=bg, indent=0 if args.center else args.indent, weight=eff_w)
            pad_cols = max(0, (tm.cols - ic) // 2) if args.center else args.indent
            sys.stdout.write(f"{kitty_image_seq(png, ic, ir, pad_cols=pad_cols)}\n")
        else:
            png, ic, ir, _ = layout_inline_glyph(
                term_glyph, tm, bg_hex=bg, baseline_ratio=renderer.baseline_ratio, weight=eff_w,
            )
            pad_cols = max(0, (tm.cols - ic) // 2) if args.center else 0
            sys.stdout.write(f"{kitty_image_seq(png, ic, ir, pad_cols=pad_cols)}\n")
        sys.stdout.flush()
        return 1 if had_err else 0

    inner, forced_disp, is_env = strip_outer_delims(text)
    if args.inline:
        disp = False
    elif args.display:
        disp = True
    elif forced_disp is not None:
        disp = forced_disp
    else:
        disp = True

    is_disp_like = disp or is_env
    export_mode = bool(args.out or args.copy)
    export_dpi = args.dpi if args.dpi else EXPORT_DPI
    term_dpi = args.dpi if args.dpi else (display_dpi if is_disp_like else inline_dpi)
    eff_w = 1.0 if (is_diagram_expr(inner, is_env) and args.weight is None) else renderer.weight
    had_err = False

    if export_mode:
        exp_path, err = renderer.render_export(
            inner,
            display=is_disp_like,
            is_env=is_env,
            dpi=export_dpi,
            fg=fg,
            bg=bg,
            card=args.card,
            weight=eff_w,
        )
        if exp_path is None:
            sys.stderr.write(f"{prog}: {err or 'render failed'}\n")
            return 1
        png = exp_path.read_bytes()
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_bytes(png)
            if not args.copy:
                sys.stderr.write(f"Saved {args.out}\n")
        if args.copy:
            if copy_png_to_clipboard(png):
                sys.stderr.write("Copied PNG to clipboard\n")
            else:
                sys.stderr.write(f"{prog}: wl-copy/xclip failed\n")
                had_err = True
        if args.out:
            return 1 if had_err else 0

    if not tm.is_kitty:
        sys.stdout.write(text + "\n")
        return 1 if had_err else 0

    spec = RenderSpec(inner, is_disp_like, is_env, term_dpi, fg, renderer.preamble_hash)
    glyphs, errors = renderer.render_batch([spec])
    key = spec_key(spec)
    term_glyph = glyphs.get(key)
    if term_glyph is None:
        sys.stderr.write(f"{prog}: {errors.get(key, 'render failed')}\n")
        return 1

    if is_disp_like:
        png, ic, ir = layout_display_glyph(term_glyph, tm, bg_hex=bg, indent=0 if args.center else args.indent, weight=eff_w)
        pad_cols = max(0, (tm.cols - ic) // 2) if args.center else args.indent
        sys.stdout.write(f"{kitty_image_seq(png, ic, ir, pad_cols=pad_cols)}\n")
    else:
        png, ic, ir, _ = layout_inline_glyph(
            term_glyph, tm, bg_hex=bg, baseline_ratio=renderer.baseline_ratio, weight=eff_w,
        )
        pad_cols = max(0, (tm.cols - ic) // 2) if args.center else 0
        sys.stdout.write(f"{kitty_image_seq(png, ic, ir, pad_cols=pad_cols)}\n")
    sys.stdout.flush()
    return 1 if had_err else 0
