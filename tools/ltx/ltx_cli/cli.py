"""CLI argument parser and mode dispatcher for ltx / texcat / texmd."""

from __future__ import annotations

import argparse
import math
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from ltx_cli import __version__
from ltx_cli.constants import DEFAULT_LIGHT_BG, MATH_FONT_NAMES
from ltx_cli.render_client import RemoteRenderer, RenderClient, find_tool_bin


def build_parser(prog: str) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog=prog,
        description="Theme-synced inline LaTeX renderer for Kitty (delegates LaTeX -> PNG rendering to `ltx-render`).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  ltx '\\int_0^\\infty e^{-x^2}\\,dx = \\frac{\\sqrt{\\pi}}{2}'\n"
            "  ltx 'Let $R/I \\cong S$ be a ring isomorphism.'\n"
            "  ltx --card --copy '\\sum_{n=1}^\\infty \\frac{1}{n^2} = \\frac{\\pi^2}{6}'\n"
            "  ltx                       # interactive REPL (type :ai to toggle Ask AI)\n"
            "  ltx --ai                  # start REPL directly in Ask AI mode\n"
            "  ltx --ai 'Derive Stokes theorem'  # ask AI once and render Markdown/LaTeX/TikZ\n"
            "  texcat notes.md           # render file with inline & display math\n"
            "  cmd | texcat              # stream-render command output\n"
            "  texmd notes.md            # render Markdown via glow + inline LaTeX\n"
            "  ltx-render 'E=mc^2' -o eq.png   # standalone LaTeX -> PNG tool\n"
            "  tikz diagram.tikz         # standalone TikZ tool\n"
            "\n"
            "Optional custom macros: ~/.config/ltx/preamble.tex\n"
        ),
    )
    p.add_argument("inputs", nargs="*", help="LaTeX expression(s) (ltx) or file path(s) (texcat/texmd)")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("-f", "--filter", action="store_true", help="Treat inputs as files/stdin and render embedded math (texcat)")
    mode.add_argument("-m", "--md", action="store_true", help="Render Markdown via glow with embedded math (texmd)")
    mode.add_argument("-t", "--tikz", action="store_true", help="Delegate to the standalone `tikz` tool")
    mode.add_argument("-r", "--repl", action="store_true", help="Start interactive LaTeX REPL")
    mode.add_argument("--overlay", action="store_true", help="Kitty overlay mode (read stdin, render, wait for q/Esc)")
    mode.add_argument("--worker", action="store_true", help="Run NDJSON worker proxy forwarding to ltx-render and tikz")

    style = p.add_mutually_exclusive_group()
    style.add_argument("-d", "--display", action="store_true", help="Force display-style math for direct expression")
    style.add_argument("-i", "--inline", action="store_true", help="Force inline-style math for direct expression")

    p.add_argument("--ai", action="store_true", help="Ask AI mode: toggle on in REPL, or send prompt inputs to a CLI agent and render Markdown, LaTeX, and TikZ")
    p.add_argument("--ai-cmd", metavar="CMD", help="CLI AI agent tool/command (default: LTX_AI_CMD or auto-detect agy/claude/gemini/codex/opencode)")
    p.add_argument("--ai-continue", action="store_true", help="With --ai, continue the agent's most recent conversation")
    p.add_argument("--ai-resume", metavar="ID", help="With --ai, resume a specific agent conversation/session ID")

    p.add_argument("--fg", help="Foreground hex color (default: active ~/.config/theme FG)")
    p.add_argument("--bg", help="Background hex color (default: transparent)")
    p.add_argument("--light", action="store_true", help="Render for a light theme (dark foreground; white card/diagram background)")
    p.add_argument("--raw-colors", action="store_true", help="With tikz: keep explicit black/white colors unchanged on dark themes")
    p.add_argument("--lib", action="append", default=[], metavar="LIBS", help="With tikz: comma-separated TikZ libraries to load (repeatable)")
    p.add_argument("--border", type=float, metavar="PT", help="With tikz: standalone border padding in pt (default: 4)")
    p.add_argument("--watch", action="store_true", help="Watch input file(s) and re-render in place on save (tikz, texmd, texcat)")
    p.add_argument("--pager", action="store_true", help="Open Markdown/Typst/text notes in a scrollable, searchable, resize-safe pager")
    p.add_argument("--card", action="store_true", help="With --copy/--out, render on a rounded theme-colored card")
    p.add_argument("-s", "--scale", type=float, default=1.0, help="Size multiplier relative to terminal cell (default: 1.0)")
    p.add_argument("--dpi", type=int, help="Explicit DPI (overrides auto cell-height scaling)")
    p.add_argument("--font", default="auto", choices=("auto", *MATH_FONT_NAMES), help="Math font preset (default: auto, matched to terminal font)")
    p.add_argument("--weight", type=float, metavar="N", help="Optical stroke-weight compensation (0.7–2.0; default: auto)")
    p.add_argument("--no-optical", action="store_true", help="Disable optical font/size/weight matching and baseline measurement")
    p.add_argument("--font-info", action="store_true", help="Print detected terminal font metrics, available math fonts, and exit")
    p.add_argument("--center", action=argparse.BooleanOptionalAction, default=True, help="Center display equations horizontally (default: enabled; use --no-center for left indent)")
    p.add_argument("--indent", type=int, default=2, help="Left indent (columns) for display equations when --no-center is set (default: 2)")
    p.add_argument("-w", "--width", type=int, help="Wrap width for texmd (default: terminal width up to 110)")
    p.add_argument("-p", "--preamble", type=Path, help="Extra LaTeX macro preamble file")
    p.add_argument("--tex", action="store_true", help="Extract macros/body from \\begin{document}..\\end{document}")
    p.add_argument("--typst", action="store_true", help="Use Typst syntax/compiler instead of LaTeX for math and snippets (auto-enabled for .typ files)")
    p.add_argument("-o", "--out", type=Path, help="Save rendered output to file (.png)")
    p.add_argument("-c", "--copy", action="store_true", help="Copy rendered PNG to clipboard (also renders to terminal; REPL enables auto-copy)")
    p.add_argument("--force", action="store_true", help="Emit Kitty graphics sequences even if stdout is not a TTY")
    p.add_argument("--strict", action="store_true", help="Report LaTeX compile errors in filter mode")
    p.add_argument("--no-cache", action="store_true", help="Bypass cached PNGs")
    p.add_argument("--rebuild-fmt", action="store_true", help="Rebuild precompiled LaTeX format cache")
    p.add_argument("--clear-cache", action="store_true", help="Remove cached PNGs and format files")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


_NON_TIKZ_MODE_FLAGS = frozenset({"-f", "--filter", "-m", "--md", "-r", "--repl", "--overlay", "--worker"})


def _strip_tikz_flag(raw_argv: Sequence[str]) -> tuple[bool, list[str]]:
    """Detect -t/--tikz before `--` (when no conflicting ltx mode flag is present) and return (is_tikz, forwarded_args)."""
    found = False
    forwarded: list[str] = []
    after_dd = False
    for tok in raw_argv:
        if after_dd:
            forwarded.append(tok)
            continue
        if tok == "--":
            after_dd = True
            forwarded.append(tok)
            continue
        if tok in _NON_TIKZ_MODE_FLAGS:
            return False, list(raw_argv)
        if tok in ("-t", "--tikz"):
            found = True
            continue
        if tok.startswith("-") and not tok.startswith("--") and len(tok) > 2:
            head = tok[1:]
            # Check for mutually exclusive short mode flags before option-taking flags
            opt_idx = len(head)
            for c in ("s", "w", "p", "o"):
                if c in head:
                    opt_idx = min(opt_idx, head.index(c))
            prefix = head[:opt_idx]
            if any(c in prefix for c in ("f", "m", "r")):
                return False, list(raw_argv)
            if "t" in prefix:
                found = True
                rem = head.replace("t", "", 1)
                if rem:
                    forwarded.append("-" + rem)
                continue
        forwarded.append(tok)
    return found, forwarded


def _delegate_tikz(prog: str, forwarded: Sequence[str]) -> int:
    tikz_bin = find_tool_bin("tikz", "LTX_TIKZ_BIN", "tikz/bin/tikz")
    if tikz_bin is None:
        sys.stderr.write(f"{prog}: tikz executable not found\n")
        return 127
    res = subprocess.run([tikz_bin, *forwarded])
    return res.returncode


def run() -> None:
    """Console entry point shared by ltx / texcat / texmd (mode chosen from argv[0])."""
    try:
        raise SystemExit(main())
    except BrokenPipeError:
        raise SystemExit(0)


def main(argv: Sequence[str] | None = None) -> int:
    prog = Path(sys.argv[0]).name if sys.argv else "ltx"
    raw_argv = list(sys.argv[1:] if argv is None else argv)

    # Backwards-compatible delegation for `ltx -t` / `ltx --tikz` (or legacy symlink named `tikz`)
    has_tikz_flag, forwarded = _strip_tikz_flag(raw_argv)
    if has_tikz_flag or (prog == "tikz" and not any(x in _NON_TIKZ_MODE_FLAGS for x in raw_argv)):
        return _delegate_tikz(prog, forwarded)

    args = build_parser(prog).parse_args(raw_argv)

    if args.dpi is not None and args.dpi <= 0:
        sys.stderr.write(f"{prog}: --dpi must be a positive integer\n")
        return 2
    if args.width is not None and args.width <= 0:
        sys.stderr.write(f"{prog}: --width must be a positive integer\n")
        return 2
    if args.weight is not None and (not math.isfinite(args.weight) or args.weight <= 0):
        sys.stderr.write(f"{prog}: --weight must be a positive finite number\n")
        return 2
    if not math.isfinite(args.scale) or args.scale <= 0:
        sys.stderr.write(f"{prog}: --scale must be a positive finite number\n")
        return 2
    args.indent = max(0, args.indent)

    typst_preamble_text = ""
    if args.preamble is not None:
        if not args.preamble.is_file():
            sys.stderr.write(f"{prog}: preamble not found: {args.preamble}\n")
            return 2
        try:
            typst_preamble_text = args.preamble.read_text(encoding="utf-8", errors="replace").strip()
        except OSError as exc:
            sys.stderr.write(f"{prog}: cannot read preamble {args.preamble}: {exc}\n")
            return 2

    if args.clear_cache:
        render_bin = find_tool_bin("ltx-render", "LTX_RENDER_BIN", "ltx-render/bin/ltx-render")
        if render_bin is None:
            sys.stderr.write(f"{prog}: ltx-render executable not found\n")
            return 127
        res = subprocess.run([render_bin, "--clear-cache"], stdout=sys.stderr if args.worker else sys.stdout)
        if res.returncode != 0:
            return res.returncode
        has_action = bool(
            args.inputs or args.rebuild_fmt or args.worker or args.repl or args.ai
            or args.overlay or args.filter or args.md
        )
        if not has_action:
            return 0

    from ltx_cli.theme import is_dark_hex, load_theme, normalize_hex

    theme = load_theme()
    try:
        fg_arg = normalize_hex(args.fg) if args.fg else None
        bg = normalize_hex(args.bg) if args.bg else None
    except ValueError as exc:
        sys.stderr.write(f"{prog}: {exc}\n")
        return 2

    if fg_arg is not None:
        fg = fg_arg
    elif args.light or (bg is not None and not is_dark_hex(bg)):
        fg = "#1e1e2e"
    else:
        fg = theme["FG"]
    if bg is None and args.light and args.card:
        bg = DEFAULT_LIGHT_BG

    optical_enabled = not args.no_optical
    eff_light = bool(args.light) or (bg is not None and not is_dark_hex(bg)) or (fg_arg is not None and is_dark_hex(fg))

    if args.worker:
        if args.typst:
            from ltx_cli.typst import run_typst_worker

            return run_typst_worker(
                extra_preamble_path=args.preamble,
                no_cache=args.no_cache,
                default_weight=args.weight,
            )

        from ltx_cli.worker_proxy import run_worker_proxy

        return run_worker_proxy(
            args.preamble,
            no_cache=args.no_cache,
            rebuild_fmt=args.rebuild_fmt,
            default_font=args.font,
            default_weight=args.weight,
            default_optical=optical_enabled,
        )

    client = RenderClient(
        preamble_path=args.preamble,
        no_cache=args.no_cache,
        rebuild_fmt=args.rebuild_fmt,
        default_font=args.font,
        default_weight=args.weight,
        default_optical=optical_enabled,
    )
    try:
        opt, oerr = client.font_info(args.font, args.weight, optical=optical_enabled, is_light=eff_light)
        if oerr or opt is None:
            sys.stderr.write(f"{prog}: {oerr}\n")
            return 2

        if args.font_info:
            print(opt.formatted)
            return 0

        is_md = args.md or (prog == "texmd" and not args.filter and not args.overlay)
        is_filter = args.filter or (prog == "texcat" and not args.md and not args.overlay)

        if args.rebuild_fmt and not args.inputs and not args.repl and not args.ai and not args.overlay and not args.filter and not args.md:
            fast_fmt, rich_fmt, rerr = client.rebuild_fmt(font=args.font, optical=optical_enabled, is_light=eff_light)
            if rerr or fast_fmt is None:
                sys.stderr.write(f"{prog}: {rerr or 'failed to build precompiled LaTeX format'}\n")
                return 1
            print(f"Built {fast_fmt}")
            if rich_fmt is not None:
                print(f"Built {rich_fmt}")
            return 0

        from ltx_cli.terminal import get_term_metrics

        renderer = RemoteRenderer(
            client,
            fg=fg,
            optical=opt,
            font_arg=args.font,
            weight_arg=args.weight,
            is_light=eff_light,
            no_cache=args.no_cache,
            typst_mode=args.typst,
            typst_preamble=typst_preamble_text,
        )

        tm = get_term_metrics(force_kitty=args.force or args.overlay)
        scale = max(0.3, min(4.0, args.scale))
        inline_dpi = args.dpi if args.dpi else opt.inline_dpi(tm.ch, scale)
        display_dpi = args.dpi if args.dpi else opt.display_dpi(tm.ch, scale)

        if args.overlay:
            from ltx_cli.modes.overlay import run_overlay

            return run_overlay(
                renderer, tm, theme, inline_dpi, display_dpi, bg, args.indent, args.center,
                copy=args.copy, card=args.card, scale=scale, explicit_dpi=args.dpi,
            )

        if args.ai and not args.repl and (args.inputs or not sys.stdin.isatty()):
            from ltx_cli.modes.ai import run_ai_oneshot

            return run_ai_oneshot(
                prog, args.inputs, renderer, tm, theme, inline_dpi, display_dpi,
                bg, args.indent, args.center, args.width,
                ai_cmd=args.ai_cmd, ai_continue=args.ai_continue, ai_resume=args.ai_resume,
                copy=args.copy, card=args.card, out_path=args.out,
            )

        if args.repl or (args.ai and not args.inputs and sys.stdin.isatty()) or (not is_filter and not is_md and not args.inputs and sys.stdin.isatty()):
            from ltx_cli.modes.repl import run_repl

            return run_repl(
                renderer, theme, scale, bg, args.indent, args.center, args.force,
                auto_copy=args.copy, card=args.card, width=args.width,
                ai_mode=args.ai, ai_cmd=args.ai_cmd,
                ai_continue=args.ai_continue, ai_resume=args.ai_resume,
                explicit_dpi=args.dpi,
            )

        if is_md:
            from ltx_cli.modes.markdown import run_markdown

            return run_markdown(
                prog, args.inputs, renderer, tm, inline_dpi, display_dpi, bg, args.indent, args.center, args.width,
                copy=args.copy, card=args.card, theme=theme,
                watch=args.watch, pager=args.pager, out_path=args.out,
                scale=scale, explicit_dpi=args.dpi,
            )

        if is_filter or (not args.inputs and not sys.stdin.isatty()):
            from ltx_cli.modes.filter import run_filter

            return run_filter(
                prog, args.inputs, renderer, tm,
                fg=fg, inline_dpi=inline_dpi, display_dpi=display_dpi,
                bg_hex=bg, indent=args.indent, center=args.center,
                strict=args.strict, tex_mode=args.tex,
                copy=args.copy, card=args.card, theme=theme,
                watch=args.watch, pager=args.pager, out_path=args.out,
                scale=scale, explicit_dpi=args.dpi,
            )

        from ltx_cli.modes.direct import run_direct

        return run_direct(prog, args, renderer, tm, theme, fg=fg, bg=bg, inline_dpi=inline_dpi, display_dpi=display_dpi)
    finally:
        client.close()
