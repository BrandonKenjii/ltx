"""CLI argument parser and lazy mode dispatcher for ltx / texcat / texmd / tikz."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from ltx import __version__
from ltx.constants import MATH_FONT_NAMES

if TYPE_CHECKING:
    from ltx.optical.profile import OpticalProfile
    from ltx.render.engine import LatexRenderer
    from ltx.terminal import TermMetrics


def build_parser(prog: str) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog=prog,
        description="Theme-synced inline LaTeX & TikZ renderer for Kitty (via graphics protocol).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  ltx '\\int_0^\\infty e^{-x^2}\\,dx = \\frac{\\sqrt{\\pi}}{2}'\n"
            "  ltx 'Let $R/I \\cong S$ be a ring isomorphism.'\n"
            "  ltx --card --copy '\\sum_{n=1}^\\infty \\frac{1}{n^2} = \\frac{\\pi^2}{6}'\n"
            "  ltx                       # interactive REPL\n"
            "  texcat notes.md           # render file with inline & display math\n"
            "  cmd | texcat              # stream-render command output\n"
            "  texmd notes.md            # render Markdown via glow + inline LaTeX\n"
            "  tikz diagram.tikz         # render a TikZ/TeX file in Kitty\n"
            "  tikz '\\draw[-Stealth] (0,0) -- (2,1);'\n"
            "  tikz --watch diagram.tikz # live-reload preview on save\n"
            "  tikz -o fig.svg diagram.tikz\n"
            "  ltx --mcp                 # stdio MCP server for CLI agents\n"
            "\n"
            "Optional custom macros: ~/.config/ltx/preamble.tex\n"
        ),
    )
    p.add_argument("inputs", nargs="*", help="LaTeX expression(s) (ltx), TikZ code/file(s) (tikz), or file path(s) (texcat/texmd)")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("-f", "--filter", action="store_true", help="Treat inputs as files/stdin and render embedded math (texcat)")
    mode.add_argument("-m", "--md", action="store_true", help="Render Markdown via glow with embedded math (texmd)")
    mode.add_argument("-t", "--tikz", action="store_true", help="Render TikZ snippets, .tikz/.tex files, or stdin (tikz)")
    mode.add_argument("-r", "--repl", action="store_true", help="Start interactive LaTeX/TikZ REPL")
    mode.add_argument("--overlay", action="store_true", help="Kitty overlay mode (read stdin, render, wait for q/Esc)")
    mode.add_argument("--mcp", action="store_true", help="Run as a stdio MCP server exposing render_latex and render_tikz")

    style = p.add_mutually_exclusive_group()
    style.add_argument("-d", "--display", action="store_true", help="Force display-style math for direct expression")
    style.add_argument("-i", "--inline", action="store_true", help="Force inline-style math for direct expression")

    p.add_argument("--fg", help="Foreground hex color (default: active ~/.config/theme FG)")
    p.add_argument("--bg", help="Background hex color (default: transparent)")
    p.add_argument("--light", action="store_true", help="With tikz: render on white background with dark foreground")
    p.add_argument("--raw-colors", action="store_true", help="With tikz: keep explicit black/white colors unchanged on dark themes")
    p.add_argument("--lib", action="append", default=[], metavar="LIBS", help="With tikz: comma-separated TikZ libraries to load (repeatable)")
    p.add_argument("--border", type=float, metavar="PT", help="With tikz: standalone border padding in pt (default: 4)")
    p.add_argument("--watch", action="store_true", help="With tikz: watch input file(s) and re-render in place on save")
    p.add_argument("--card", action="store_true", help="With --copy/--out, render on a rounded theme-colored card")
    p.add_argument("-s", "--scale", type=float, default=1.0, help="Size multiplier relative to terminal cell (default: 1.0)")
    p.add_argument("--dpi", type=int, help="Explicit DPI (overrides auto cell-height scaling)")
    p.add_argument("--font", default="auto", choices=("auto", *MATH_FONT_NAMES), help="Math font preset (default: auto, matched to terminal font)")
    p.add_argument("--weight", type=float, metavar="N", help="Optical stroke-weight compensation (0.7–2.0; default: auto)")
    p.add_argument("--no-optical", action="store_true", help="Disable optical font/size/weight matching and baseline measurement")
    p.add_argument("--font-info", action="store_true", help="Print detected terminal font metrics, available math fonts, and exit")
    p.add_argument("--center", action="store_true", help="Center display equations horizontally")
    p.add_argument("--indent", type=int, default=2, help="Left indent (columns) for display equations (default: 2)")
    p.add_argument("-w", "--width", type=int, help="Wrap width for texmd (default: terminal width up to 110)")
    p.add_argument("-p", "--preamble", type=Path, help="Extra LaTeX macro preamble file")
    p.add_argument("--tex", action="store_true", help="Extract macros/body from \\begin{document}..\\\\end{document}")
    p.add_argument("-o", "--out", type=Path, help="Save rendered output to file (.png; tikz also supports .svg and .pdf)")
    p.add_argument("-c", "--copy", action="store_true", help="Copy rendered PNG to clipboard (also renders to terminal; REPL enables auto-copy)")
    p.add_argument("--force", action="store_true", help="Emit Kitty graphics sequences even if stdout is not a TTY")
    p.add_argument("--strict", action="store_true", help="Report LaTeX compile errors in filter mode")
    p.add_argument("--no-cache", action="store_true", help="Bypass cached PNGs")
    p.add_argument("--rebuild-fmt", action="store_true", help="Rebuild precompiled LaTeX format cache")
    p.add_argument("--clear-cache", action="store_true", help="Remove cached PNGs and format files")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def _load_base_preamble(prog: str, extra: Path | None) -> str | None:
    from ltx.constants import USER_PREAMBLE

    parts: list[str] = []
    if USER_PREAMBLE.is_file():
        parts.append(USER_PREAMBLE.read_text(encoding="utf-8", errors="ignore"))
    if extra is not None:
        if not extra.is_file():
            sys.stderr.write(f"{prog}: preamble not found: {extra}\n")
            return None
        parts.append(extra.read_text(encoding="utf-8", errors="ignore"))
    return "\n".join(p.strip() for p in parts if p.strip())


def _rebuild_formats_only(prog: str, is_tikz: bool, renderer: LatexRenderer) -> int:
    from ltx.render.formats import ensure_rich_format

    if is_tikz:
        rfmt = ensure_rich_format(rebuild=True)
        if rfmt is None:
            sys.stderr.write(f"{prog}: failed to build precompiled TikZ format\n")
            return 1
        print(f"Built {rfmt}")
        return 0
    fmt = renderer.get_fmt()
    if fmt is None:
        sys.stderr.write(f"{prog}: failed to build precompiled LaTeX format\n")
        return 1
    print(f"Built {fmt}")
    rfmt = ensure_rich_format(rebuild=True)
    if rfmt is not None:
        print(f"Built {rfmt}")
    return 0


def _dispatch_tikz(
    prog: str,
    args: argparse.Namespace,
    theme: dict[str, str],
    base_preamble: str,
    tm: TermMetrics,
    opt: OpticalProfile,
    *,
    fg_arg: str | None,
    bg: str | None,
    scale: float,
) -> int:
    if args.watch:
        from ltx.tikz.watch import run_tikz_watch

        return run_tikz_watch(
            prog, args.inputs, args.preamble, theme, base_preamble,
            cli_libs=args.lib, fg_arg=fg_arg, bg_arg=bg, light=args.light,
            raw_colors=args.raw_colors, border_override=args.border,
            scale=scale, dpi_arg=args.dpi, indent=args.indent, center=args.center,
            out_path=args.out, card=args.card, force_kitty=args.force,
            no_cache=args.no_cache, rebuild_fmt=args.rebuild_fmt,
        )
    if args.repl or (not args.inputs and sys.stdin.isatty()):
        from ltx.tikz.repl import run_tikz_repl

        return run_tikz_repl(
            theme, base_preamble, cli_libs=args.lib, fg_arg=fg_arg, bg_arg=bg,
            light=args.light, raw_colors=args.raw_colors,
            border=args.border if args.border is not None else 4.0,
            scale=scale, indent=args.indent, center=args.center,
            force_kitty=args.force, no_cache=args.no_cache, rebuild_fmt=args.rebuild_fmt,
        )
    from ltx.constants import BASE_PACKAGES, BASE_PACKAGES_NO_AMSSYMB
    from ltx.tikz.runner import run_tikz

    tikz_pre = (opt.font.preamble + "\n" + base_preamble).strip() if opt.font.preamble else base_preamble
    tikz_base_pkgs = BASE_PACKAGES_NO_AMSSYMB if opt.font.replaces_amssymb else BASE_PACKAGES
    tikz_weight = args.weight if args.weight is not None else 1.0
    return run_tikz(
        prog, args.inputs, theme, tikz_pre, tm,
        cli_libs=args.lib, fg_arg=fg_arg, bg_arg=bg, light=args.light,
        raw_colors=args.raw_colors, border_override=args.border,
        scale=scale, dpi_arg=args.dpi, indent=args.indent, center=args.center,
        out_path=args.out, copy=args.copy, card=args.card,
        no_cache=args.no_cache, rebuild_fmt=args.rebuild_fmt,
        base_packages=tikz_base_pkgs, replaces_amssymb=opt.font.replaces_amssymb,
        weight=tikz_weight,
    )


def run() -> None:
    """Console entry point shared by ltx / texcat / texmd / tikz (mode chosen from argv[0])."""
    try:
        raise SystemExit(main())
    except BrokenPipeError:
        raise SystemExit(0)


def main(argv: Sequence[str] | None = None) -> int:
    prog = Path(sys.argv[0]).name if sys.argv else "ltx"
    args = build_parser(prog).parse_args(argv)

    if args.clear_cache:
        import shutil
        from ltx.constants import CACHE_DIR

        if CACHE_DIR.exists():
            shutil.rmtree(CACHE_DIR, ignore_errors=True)
        print(f"Cleared {CACHE_DIR}", file=sys.stderr if args.mcp else sys.stdout)
        if not args.inputs and not args.rebuild_fmt and not args.mcp:
            return 0

    from ltx.theme import is_dark_hex, load_theme, normalize_hex

    theme = load_theme()
    try:
        fg_arg = normalize_hex(args.fg) if args.fg else None
        fg = fg_arg if fg_arg else theme["FG"]
        bg = normalize_hex(args.bg) if args.bg else None
    except ValueError as exc:
        sys.stderr.write(f"{prog}: {exc}\n")
        return 2

    from ltx.optical.fonts import available_math_fonts
    from ltx.optical.profile import format_font_info, resolve_optical_profile

    optical_enabled = not args.no_optical
    eff_light = bool(args.light) or (bg is not None and not is_dark_hex(bg)) or (fg_arg is not None and is_dark_hex(fg))
    opt, oerr = resolve_optical_profile(args.font, args.weight, optical=optical_enabled, is_light=eff_light)
    if oerr or opt is None:
        sys.stderr.write(f"{prog}: {oerr}\n")
        return 2

    if args.font_info:
        print(format_font_info(opt, available_math_fonts()))
        return 0

    if args.mcp:
        if args.preamble and not args.preamble.is_file():
            sys.stderr.write(f"{prog}: preamble not found: {args.preamble}\n")
            return 2
        from ltx.mcp.server import run_mcp_server

        return run_mcp_server(
            args.preamble,
            no_cache=args.no_cache,
            rebuild_fmt=args.rebuild_fmt,
            default_font=args.font,
            default_weight=args.weight,
            default_optical=optical_enabled,
        )

    is_tikz = args.tikz or (prog == "tikz" and not args.filter and not args.md and not args.overlay)
    is_md = args.md or (prog == "texmd" and not args.tikz and not args.filter and not args.overlay)
    is_filter = args.filter or (prog == "texcat" and not args.tikz and not args.md and not args.overlay)

    base_preamble = _load_base_preamble(prog, args.preamble)
    if base_preamble is None:
        return 2

    from ltx.render.engine import LatexRenderer
    from ltx.terminal import get_term_metrics

    renderer = LatexRenderer(fg=fg, preamble=base_preamble, no_cache=args.no_cache, rebuild_fmt=args.rebuild_fmt, optical=opt)

    if args.rebuild_fmt and not args.inputs and not args.repl and not args.overlay and not args.filter and not args.md and not args.watch:
        return _rebuild_formats_only(prog, is_tikz, renderer)

    tm = get_term_metrics(force_kitty=args.force or args.overlay)
    scale = max(0.3, min(4.0, args.scale))
    inline_dpi = args.dpi if args.dpi else opt.inline_dpi(tm.ch, scale)
    display_dpi = args.dpi if args.dpi else opt.display_dpi(tm.ch, scale)

    if is_tikz:
        return _dispatch_tikz(prog, args, theme, base_preamble, tm, opt, fg_arg=fg_arg, bg=bg, scale=scale)

    if args.overlay:
        from ltx.modes.overlay import run_overlay

        return run_overlay(
            renderer, tm, theme, inline_dpi, display_dpi, bg, args.indent, args.center,
            copy=args.copy, card=args.card,
        )

    if args.repl or (not is_filter and not is_md and not args.inputs and sys.stdin.isatty()):
        from ltx.modes.repl import run_repl

        return run_repl(
            renderer, theme, scale, bg, args.indent, args.center, args.force,
            auto_copy=args.copy, card=args.card,
        )

    if is_md:
        from ltx.modes.markdown import run_markdown

        return run_markdown(
            prog, args.inputs, renderer, tm, inline_dpi, display_dpi, bg, args.indent, args.center, args.width,
            copy=args.copy, card=args.card, theme=theme,
        )

    if is_filter or (not args.inputs and not sys.stdin.isatty()):
        from ltx.modes.filter import run_filter

        return run_filter(
            prog, args.inputs, renderer, tm,
            fg=fg, base_preamble=base_preamble, opt=opt,
            inline_dpi=inline_dpi, display_dpi=display_dpi,
            bg_hex=bg, indent=args.indent, center=args.center,
            strict=args.strict, tex_mode=args.tex, no_cache=args.no_cache,
            copy=args.copy, card=args.card, theme=theme,
        )

    from ltx.modes.direct import run_direct

    return run_direct(prog, args, renderer, tm, theme, fg=fg, bg=bg, inline_dpi=inline_dpi, display_dpi=display_dpi)
