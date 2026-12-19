"""Direct single-expression and mixed-prose rendering mode (`ltx 'EXPR'`)."""

from __future__ import annotations

import argparse
import sys

from ltx.modes.filter import render_text_chunk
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

    # Mixed prose with embedded delimiters (and no explicit export/style flags)
    if not (args.out or args.copy or args.display or args.inline):
        spans = scan_math(text)
        if spans and not (len(spans) == 1 and spans[0].start == 0 and spans[0].end == len(text)):
            rendered, _, errs = render_text_chunk(text, renderer, tm, inline_dpi, display_dpi, bg, args.indent, args.center, True)
            sys.stdout.write(rendered + "\n")
            sys.stdout.flush()
            for e in errs:
                sys.stderr.write(f"{prog}: {e}\n")
            return 1 if errs else 0

    inner, forced_disp, is_env = strip_outer_delims(text)
    if args.inline:
        disp = False
    elif args.display:
        disp = True
    elif forced_disp is not None:
        disp = forced_disp
    else:
        disp = True

    export_mode = bool(args.out or args.copy)
    dpi = args.dpi if args.dpi else (300 if export_mode else (display_dpi if (disp or is_env) else inline_dpi))
    spec = RenderSpec(inner, disp or is_env, is_env, dpi, fg, renderer.preamble_hash)
    glyphs, errors = renderer.render_batch([spec])
    key = spec_key(spec)
    glyph = glyphs.get(key)
    if glyph is None:
        sys.stderr.write(f"{prog}: {errors.get(key, 'render failed')}\n")
        return 1

    eff_w = 1.0 if (is_diagram_expr(inner, is_env) and args.weight is None) else renderer.weight
    if export_mode:
        png = render_export_png(glyph, bg_hex=bg, card=args.card, theme=theme, weight=eff_w)
        if args.out:
            args.out.write_bytes(png)
            if not args.copy:
                sys.stderr.write(f"Saved {args.out}\n")
        if args.copy:
            if copy_png_to_clipboard(png):
                sys.stderr.write("Copied PNG to clipboard\n")
            else:
                sys.stderr.write(f"{prog}: wl-copy/xclip failed\n")
                return 1
        return 0

    if not tm.is_kitty:
        sys.stdout.write(text + "\n")
        return 0

    if disp or is_env:
        png, ic, ir = layout_display_glyph(glyph, tm, bg_hex=bg, indent=0 if args.center else args.indent, weight=eff_w)
        pad = " " * (max(0, (tm.cols - ic) // 2) if args.center else args.indent)
        sys.stdout.write(f"{pad}{kitty_image_seq(png, ic, ir)}\n")
    else:
        png, ic, ir, _ = layout_inline_glyph(
            glyph, tm, bg_hex=bg, baseline_ratio=renderer.baseline_ratio, weight=eff_w,
        )
        sys.stdout.write(f"{kitty_image_seq(png, ic, ir)}\n")
    sys.stdout.flush()
    return 0
