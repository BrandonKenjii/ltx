"""Direct single-expression and mixed-prose rendering mode (`ltx 'EXPR'`)."""

from __future__ import annotations

import argparse
import sys

from ltx.modes.filter import _term_font_args, render_text_chunk
from ltx.render.composite import DocumentScene, copy_scene_to_clipboard
from ltx.render.engine import LatexRenderer
from ltx.render.layout import layout_display_glyph, layout_inline_glyph, render_export_png
from ltx.render.types import RenderSpec, spec_key
from ltx.scanner import scan_math, strip_outer_delims
from ltx.terminal import TermMetrics, copy_png_to_clipboard, kitty_image_seq
from ltx.util import is_diagram_expr


def run_direct(
    prog: str,
    args: argparse.Namespace,
    renderer: LatexRenderer,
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
                )
                if ok:
                    sys.stderr.write(f"{msg}\n")
                else:
                    sys.stderr.write(f"{prog}: {msg}\n")
                    had_err = True
            sys.stdout.write(rendered + "\n")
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
    export_dpi = args.dpi if args.dpi else 300
    term_dpi = args.dpi if args.dpi else (display_dpi if is_disp_like else inline_dpi)
    eff_w = 1.0 if (is_diagram_expr(inner, is_env) and args.weight is None) else renderer.weight
    had_err = False
    term_glyph = None

    if export_mode:
        exp_spec = RenderSpec(inner, is_disp_like, is_env, export_dpi, fg, renderer.preamble_hash)
        glyphs, errors = renderer.render_batch([exp_spec])
        exp_key = spec_key(exp_spec)
        exp_glyph = glyphs.get(exp_key)
        if exp_glyph is None:
            sys.stderr.write(f"{prog}: {errors.get(exp_key, 'render failed')}\n")
            return 1
        png = render_export_png(exp_glyph, bg_hex=bg, card=args.card, theme=theme, weight=eff_w)
        if args.out:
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
        if term_dpi == export_dpi:
            term_glyph = exp_glyph

    if not tm.is_kitty:
        sys.stdout.write(text + "\n")
        return 1 if had_err else 0

    if term_glyph is None:
        spec = RenderSpec(inner, is_disp_like, is_env, term_dpi, fg, renderer.preamble_hash)
        glyphs, errors = renderer.render_batch([spec])
        key = spec_key(spec)
        term_glyph = glyphs.get(key)
        if term_glyph is None:
            sys.stderr.write(f"{prog}: {errors.get(key, 'render failed')}\n")
            return 1

    if is_disp_like:
        png, ic, ir = layout_display_glyph(term_glyph, tm, bg_hex=bg, indent=0 if args.center else args.indent, weight=eff_w)
        pad = " " * (max(0, (tm.cols - ic) // 2) if args.center else args.indent)
        sys.stdout.write(f"{pad}{kitty_image_seq(png, ic, ir)}\n")
    else:
        png, ic, ir, _ = layout_inline_glyph(
            term_glyph, tm, bg_hex=bg, baseline_ratio=renderer.baseline_ratio, weight=eff_w,
        )
        sys.stdout.write(f"{kitty_image_seq(png, ic, ir)}\n")
    sys.stdout.flush()
    return 1 if had_err else 0
