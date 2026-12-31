"""Standalone CLI argument parser and dispatcher for `tikz`."""

from __future__ import annotations

import argparse
import math
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path

from ltx_tikz import __version__
from ltx_tikz.constants import BASE_PACKAGES, BASE_PACKAGES_NO_AMSSYMB, CACHE_DIR, MATH_FONT_NAMES
from ltx_tikz.render_client import close_shared_render_client, get_shared_render_client
from ltx_tikz.util import load_preamble_files


def build_parser(prog: str) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog=prog,
        description="Theme-synced TikZ & PGFPlots renderer, live watcher, REPL, and worker for Kitty.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  tikz diagram.tikz\n"
            "  tikz '\\draw[-Stealth, thick] (0,0) -- (2,0) -- (2,1.2);'\n"
            "  tikz --lib shapes.geometric,decorations.pathreplacing flow.tikz\n"
            "  tikz --light paper-figure.tex\n"
            "  tikz --watch diagram.tikz\n"
            "  tikz -o figure.svg diagram.tikz\n"
            "  tikz --card --copy diagram.tikz\n"
            "  tikz                       # interactive multiline REPL\n"
            "  tikz --worker              # persistent NDJSON stdio render worker\n"
        ),
    )
    p.add_argument("inputs", nargs="*", help="TikZ code snippet(s) or .tikz/.tex file path(s)")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("-r", "--repl", action="store_true", help="Start interactive multiline TikZ REPL")
    mode.add_argument("--watch", action="store_true", help="Watch input file(s) and re-render in place on save")
    mode.add_argument("--worker", action="store_true", help="Run as a persistent stdio NDJSON TikZ render worker")

    p.add_argument("--fg", help="Foreground hex color (default: active ~/.config/theme FG)")
    p.add_argument("--bg", help="Background hex color (default: transparent)")
    p.add_argument("--light", action="store_true", help="Render on white background with dark foreground")
    p.add_argument("--raw-colors", action="store_true", help="Keep explicit black/white colors unchanged on dark themes")
    p.add_argument("--lib", action="append", default=[], metavar="LIBS", help="Comma-separated TikZ libraries to load (repeatable)")
    p.add_argument("--border", type=float, metavar="PT", help="Standalone border padding in pt (default: 4)")
    p.add_argument("--card", action="store_true", help="With --copy/--out, render on a rounded theme-colored card")
    p.add_argument("-s", "--scale", type=float, default=1.0, help="Size multiplier relative to terminal cell (default: 1.0)")
    p.add_argument("--dpi", type=int, help="Explicit DPI (overrides auto cell-height scaling)")
    p.add_argument("--font", default="auto", choices=("auto", *MATH_FONT_NAMES), help="Math font preset (default: auto)")
    p.add_argument("--weight", type=float, metavar="N", help="Explicit stroke-weight compensation (0.7–2.0)")
    p.add_argument("--no-optical", action="store_true", help="Disable optical math font auto-selection")
    p.add_argument("--font-info", action="store_true", help="Print detected terminal font metrics, available math fonts, and exit")
    p.add_argument("--center", action="store_true", help="Center rendered diagrams horizontally")
    p.add_argument("--indent", type=int, default=2, help="Left indent (columns) for rendered diagrams (default: 2)")
    p.add_argument("-p", "--preamble", type=Path, help="Extra LaTeX macro preamble file")
    p.add_argument("-o", "--out", type=Path, help="Save rendered output to file (.png, .svg, or .pdf)")
    p.add_argument("-c", "--copy", action="store_true", help="Copy rendered PNG to clipboard (also renders to terminal unless -o is set)")
    p.add_argument("--force", action="store_true", help="Emit Kitty graphics sequences even if stdout is not a TTY")
    p.add_argument("--no-cache", action="store_true", help="Bypass cached PNGs and PDFs")
    p.add_argument("--rebuild-fmt", action="store_true", help="Rebuild precompiled TikZ format cache")
    p.add_argument("--clear-cache", action="store_true", help="Remove cached PNGs, PDFs, layers, plots, and format files")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def _validate_args(args: argparse.Namespace) -> str | None:
    if args.weight is not None and (not math.isfinite(args.weight) or args.weight < 0.7 or args.weight > 2.0):
        return "weight must be between 0.7 and 2.0"
    if args.border is not None and (not math.isfinite(args.border) or args.border < 0.0 or args.border > 72.0):
        return "border must be between 0 and 72 pt"
    if not math.isfinite(args.scale) or args.scale <= 0:
        return "scale must be a positive finite number"
    if args.dpi is not None and (args.dpi < 36 or args.dpi > 600):
        return "dpi must be between 36 and 600"
    if args.indent < 0:
        return "indent must be >= 0"
    return None


def run() -> None:
    """Console entry point for `tikz`."""
    try:
        raise SystemExit(main())
    except BrokenPipeError:
        raise SystemExit(0)


def main(argv: Sequence[str] | None = None) -> int:
    prog = Path(sys.argv[0]).name if sys.argv else "tikz"
    args = build_parser(prog).parse_args(argv)

    arg_err = _validate_args(args)
    if arg_err is not None:
        sys.stderr.write(f"{prog}: {arg_err}\n")
        return 2

    if args.preamble is not None and not args.preamble.is_file():
        sys.stderr.write(f"{prog}: preamble not found: {args.preamble}\n")
        return 2

    if args.clear_cache:
        if CACHE_DIR.exists():
            shutil.rmtree(CACHE_DIR, ignore_errors=True)
        print(f"Cleared {CACHE_DIR}", file=sys.stderr if args.worker else sys.stdout)
        if not args.inputs and not args.rebuild_fmt and not args.worker and not args.font_info and not args.repl and not args.watch:
            return 0

    if args.rebuild_fmt and not args.inputs and not args.repl and not args.watch and not args.worker and not args.font_info:
        from ltx_tikz.pdf_compile import ensure_rich_format, rebuild_existing_addon_fmts

        rfmt = ensure_rich_format(rebuild=True)
        if rfmt is None:
            sys.stderr.write(f"{prog}: failed to build precompiled TikZ format\n")
            return 1
        print(f"Built {rfmt}")
        for afmt in rebuild_existing_addon_fmts():
            print(f"Built {afmt}")
        return 0

    from ltx_tikz.theme import is_dark_hex, load_theme, normalize_hex

    theme = load_theme()
    try:
        fg_arg = normalize_hex(args.fg) if args.fg else None
        fg = fg_arg if fg_arg else theme["FG"]
        bg = normalize_hex(args.bg) if args.bg else None
    except ValueError as exc:
        sys.stderr.write(f"{prog}: {exc}\n")
        return 2

    optical_enabled = not args.no_optical
    eff_light = bool(args.light) or (bg is not None and not is_dark_hex(bg)) or (fg_arg is not None and is_dark_hex(fg))

    if args.worker:
        from ltx_tikz.worker import run_worker

        return run_worker(
            args.preamble,
            no_cache=args.no_cache,
            rebuild_fmt=args.rebuild_fmt,
            default_font=args.font,
            default_weight=args.weight,
            default_optical=optical_enabled,
        )

    try:
        font_sel, ferr = get_shared_render_client().font_info(
            args.font, args.weight, optical=optical_enabled, is_light=eff_light,
        )
        if ferr or font_sel is None:
            sys.stderr.write(f"{prog}: {ferr}\n")
            return 2

        if args.font_info:
            print(font_sel.formatted)
            return 0

        tikz_pre = load_preamble_files(args.preamble, font_preamble=font_sel.preamble)
        tikz_base_pkgs = BASE_PACKAGES_NO_AMSSYMB if font_sel.replaces_amssymb else BASE_PACKAGES
        tikz_weight = args.weight if args.weight is not None else 1.0
        scale = max(0.3, min(4.0, args.scale))

        if args.watch:
            from ltx_tikz.watch import run_tikz_watch

            return run_tikz_watch(
                prog, args.inputs, args.preamble, theme, tikz_pre,
                cli_libs=args.lib, fg_arg=fg_arg, bg_arg=bg, light=args.light,
                raw_colors=args.raw_colors, border_override=args.border,
                scale=scale, dpi_arg=args.dpi, indent=args.indent, center=args.center,
                out_path=args.out, card=args.card, force_kitty=args.force,
                no_cache=args.no_cache, rebuild_fmt=args.rebuild_fmt,
                font_preamble=font_sel.preamble, base_packages=tikz_base_pkgs,
                replaces_amssymb=font_sel.replaces_amssymb, weight=tikz_weight,
            )

        if args.repl or (not args.inputs and sys.stdin.isatty()):
            from ltx_tikz.repl import run_tikz_repl

            return run_tikz_repl(
                theme, tikz_pre, cli_libs=args.lib, fg_arg=fg_arg, bg_arg=bg,
                light=args.light, raw_colors=args.raw_colors,
                border=args.border if args.border is not None else 4.0,
                scale=scale, dpi_arg=args.dpi, indent=args.indent, center=args.center,
                force_kitty=args.force, no_cache=args.no_cache, rebuild_fmt=args.rebuild_fmt,
                base_packages=tikz_base_pkgs, replaces_amssymb=font_sel.replaces_amssymb,
                weight=tikz_weight,
            )

        from ltx_tikz.runner import run_tikz
        from ltx_tikz.terminal import get_term_metrics

        tm = get_term_metrics(force_kitty=args.force)
        return run_tikz(
            prog, args.inputs, theme, tikz_pre, tm,
            cli_libs=args.lib, fg_arg=fg_arg, bg_arg=bg, light=args.light,
            raw_colors=args.raw_colors, border_override=args.border,
            scale=scale, dpi_arg=args.dpi, indent=args.indent, center=args.center,
            out_path=args.out, copy=args.copy, card=args.card,
            no_cache=args.no_cache, rebuild_fmt=args.rebuild_fmt,
            base_packages=tikz_base_pkgs, replaces_amssymb=font_sel.replaces_amssymb,
            weight=tikz_weight,
        )
    finally:
        close_shared_render_client()
