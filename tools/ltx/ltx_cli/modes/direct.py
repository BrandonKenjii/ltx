"""Direct single-expression and mixed-prose rendering mode (`ltx 'EXPR'`)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ltx_cli.composite import DocumentScene, export_scene
from ltx_cli.constants import EXPORT_DPI
from ltx_cli.layout import layout_display_glyph, layout_inline_glyph
from ltx_cli.modes.filter import render_text_chunk
from ltx_cli.render_client import RemoteRenderer, RenderedGlyph, RenderSpec, spec_key
from ltx_cli.scanner import is_diagram_expr, scan_math, strip_outer_delims
from ltx_cli.terminal import TermMetrics, copy_png_to_clipboard, kitty_image_seq


def _write_single_export(prog: str, exp_path: Path, out_path: Path | None, copy: bool) -> bool:
    """Save/copy a single-expression rendered PNG. Returns True on error."""
    had_err = False
    try:
        png = exp_path.read_bytes()
    except OSError as exc:
        sys.stderr.write(f"{prog}: failed to read rendered PNG: {exc}\n")
        return True
    if out_path is not None:
        if out_path.suffix.lower() not in ("", ".png"):
            sys.stderr.write(f"{prog}: unsupported output format {out_path.suffix!r} (expected .png)\n")
            return True
        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(png)
            if not copy:
                sys.stderr.write(f"Saved {out_path}\n")
        except OSError as exc:
            sys.stderr.write(f"{prog}: failed to write {out_path}: {exc}\n")
            had_err = True
    if copy:
        if copy_png_to_clipboard(png):
            sys.stderr.write("Copied PNG to clipboard\n")
        else:
            sys.stderr.write(f"{prog}: wl-copy/xclip failed\n")
            had_err = True
    return had_err


def _emit_single_glyph(
    glyph: RenderedGlyph,
    tm: TermMetrics,
    args: argparse.Namespace,
    renderer: RemoteRenderer,
    *,
    bg: str | None,
    is_disp_like: bool,
    eff_w: float,
) -> None:
    if is_disp_like:
        png, ic, ir = layout_display_glyph(
            glyph, tm, bg_hex=bg, indent=0 if args.center else args.indent, weight=eff_w,
        )
        pad_cols = max(0, (tm.cols - ic) // 2) if args.center else args.indent
    else:
        png, ic, ir, promoted = layout_inline_glyph(
            glyph, tm, bg_hex=bg, baseline_ratio=renderer.baseline_ratio, weight=eff_w,
            indent=args.indent, center=args.center,
        )
        if promoted:
            pad_cols = max(0, (tm.cols - ic) // 2) if args.center else args.indent
        elif args.inline:
            pad_cols = 0
        else:
            pad_cols = max(0, (tm.cols - ic) // 2) if args.center else 0
    sys.stdout.write(f"{kitty_image_seq(png, ic, ir, pad_cols=pad_cols)}\n")
    sys.stdout.flush()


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

    # Mixed prose with embedded delimiters (supports both -c and -o PNG export)
    if not (args.display or args.inline):
        if renderer.typst_mode:
            from ltx_cli.typst import scan_typst_math

            spans = scan_typst_math(text)
        else:
            spans = scan_math(text)
        if spans and not (len(spans) == 1 and spans[0].start == 0 and spans[0].end == len(text)):
            had_err = False
            need_scene = bool(args.copy or args.out)
            scene = DocumentScene()
            rendered, _, errs = render_text_chunk(
                text, renderer, tm, inline_dpi, display_dpi, bg, args.indent, args.center, True,
                collector=scene.items if need_scene else None,
            )
            for e in errs:
                had_err = True
                sys.stderr.write(f"{prog}: {e}\n")
            if need_scene:
                if export_scene(
                    prog, scene, tm, theme, fg=fg, bg_hex=bg, card=args.card,
                    renderer=renderer, out_path=args.out, copy=args.copy,
                ):
                    had_err = True
                if args.out is not None:
                    return 1 if had_err else 0
            sys.stdout.write(rendered + "\n")
            sys.stdout.flush()
            return 1 if had_err else 0

    export_mode = bool(args.out or args.copy)
    export_dpi = args.dpi if args.dpi else EXPORT_DPI
    had_err = False

    if renderer.typst_mode:
        from ltx_cli.typst import (
            TypstSpec,
            render_typst_batch,
            render_typst_export,
            resolve_typst_preamble,
            strip_outer_typst_delims,
            typst_spec_key,
        )

        inner, forced_disp = strip_outer_typst_delims(text)
        is_disp_like = False if args.inline else (True if args.display else (True if forced_disp is None else forced_disp))
        term_dpi = args.dpi if args.dpi else (display_dpi if is_disp_like else inline_dpi)
        eff_w = renderer.weight
        typ_pre, typ_pre_hash = resolve_typst_preamble(Path.cwd(), extra_preamble=renderer.typst_preamble)

        if export_mode:
            exp_path, err = render_typst_export(
                inner,
                display=is_disp_like,
                dpi=export_dpi,
                fg=fg,
                bg=bg,
                card=args.card,
                weight=eff_w,
                theme=theme,
                preamble=typ_pre,
                no_cache=renderer.no_cache,
            )
            if exp_path is None:
                sys.stderr.write(f"{prog}: {err or 'typst render failed'}\n")
                return 1
            if _write_single_export(prog, exp_path, args.out, args.copy):
                had_err = True
            if args.out:
                return 1 if had_err else 0

        if not tm.is_kitty:
            sys.stdout.write(text + "\n")
            return 1 if had_err else 0

        tspec = TypstSpec(
            expr=inner, display=is_disp_like, dpi=term_dpi, fg=fg, is_snippet=False, preamble_hash=typ_pre_hash,
        )
        tkey = typst_spec_key(tspec)
        tglyphs, terrors = render_typst_batch([tspec], preamble=typ_pre, no_cache=renderer.no_cache, theme=theme)
        tlist = tglyphs.get(tkey)
        if not tlist:
            sys.stderr.write(f"{prog}: {terrors.get(tkey, 'typst render failed')}\n")
            return 1
        _emit_single_glyph(tlist[0], tm, args, renderer, bg=bg, is_disp_like=is_disp_like, eff_w=eff_w)
        return 1 if had_err else 0

    inner, forced_disp, is_env = strip_outer_delims(text)
    disp = False if args.inline else (True if args.display else (True if forced_disp is None else forced_disp))
    is_disp_like = disp or is_env
    term_dpi = args.dpi if args.dpi else (display_dpi if is_disp_like else inline_dpi)
    eff_w = 1.0 if (is_diagram_expr(inner, is_env) and args.weight is None) else renderer.weight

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
        if _write_single_export(prog, exp_path, args.out, args.copy):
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

    _emit_single_glyph(term_glyph, tm, args, renderer, bg=bg, is_disp_like=is_disp_like, eff_w=eff_w)
    return 1 if had_err else 0
