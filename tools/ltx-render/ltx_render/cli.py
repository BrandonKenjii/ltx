"""Standalone CLI for ltx-render (LaTeX -> PNG renderer and NDJSON worker)."""

from __future__ import annotations

import argparse
import json
import math
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from ltx_render import __version__
from ltx_render.constants import CACHE_DIR, DEFAULT_LIGHT_BG, DEFAULT_LIGHT_FG, MATH_FONT_NAMES

if TYPE_CHECKING:
    from ltx_render.engine import LatexRenderer


def build_parser(prog: str) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog=prog,
        description="Standalone LaTeX-to-PNG renderer (fast latex+dvipng with rich pdflatex+gs fallback).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  ltx-render '\\int_0^\\infty e^{-x^2}\\,dx = \\frac{\\sqrt{\\pi}}{2}' -o integral.png\n"
            "  ltx-render --card --dpi 300 '\\sum_{n=1}^\\infty \\frac{1}{n^2}' -o sum.png\n"
            "  ltx-render --json 'E = mc^2'\n"
            "  echo 'E = mc^2' | ltx-render -o energy.png\n"
            "  ltx-render --worker          # persistent NDJSON stdio render worker\n"
            "  ltx-render --batch < req.json\n"
        ),
    )
    p.add_argument("expr", nargs="*", help="LaTeX expression (or read from stdin if omitted)")

    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--worker", action="store_true", help="Run as a persistent NDJSON stdio render worker")
    mode.add_argument("--batch", action="store_true", help="Read one JSON batch request from stdin, write JSON result, exit")
    mode.add_argument("--font-info", action="store_true", help="Print detected terminal font metrics, available math fonts, and exit")

    style = p.add_mutually_exclusive_group()
    style.add_argument("-d", "--display", action="store_true", help="Force display-style math")
    style.add_argument("-i", "--inline", action="store_true", help="Force inline-style math")

    p.add_argument("--env", action="store_true", help="Treat input as a full LaTeX environment")
    p.add_argument("--raw-expr", action="store_true", help="Do not strip outer $...$/$$...$$/\\[...\\] delimiters")
    p.add_argument("--raw-glyph", action="store_true", help="Return raw cached glyph PNG without card/padding post-processing")
    p.add_argument("--fg", help="Foreground hex color (default: active ~/.config/theme FG)")
    p.add_argument("--bg", help="Background hex color (default: transparent)")
    p.add_argument("--light", action="store_true", help="Use light background and dark foreground defaults")
    p.add_argument("--card", action="store_true", help="Render on a rounded theme-colored card")
    p.add_argument("--pad", type=int, help="Explicit padding in pixels around rendered PNG (0–256)")
    crop_grp = p.add_mutually_exclusive_group()
    crop_grp.add_argument("--crop", dest="crop", action="store_true", default=None, help="Tightly crop vertical margins")
    crop_grp.add_argument("--no-crop", dest="crop", action="store_false", help="Preserve dvipng baseline vertical margins")
    p.add_argument("--dpi", type=int, help="Explicit DPI (default: 300, or optical from --cell-height)")
    p.add_argument("-s", "--scale", type=float, default=1.0, help="Size multiplier when using --cell-height (default: 1.0)")
    p.add_argument("--cell-width", type=float, help="Terminal cell width in pixels (for inline baseline canvas)")
    p.add_argument("--cell-height", type=float, help="Terminal cell height in pixels (for auto-DPI and inline baseline canvas)")
    p.add_argument("--font", default="auto", choices=("auto", *MATH_FONT_NAMES), help="Math font preset (default: auto)")
    p.add_argument("--weight", type=float, metavar="N", help="Optical stroke-weight compensation (0.7–2.0; default: auto)")
    p.add_argument("--no-optical", action="store_true", help="Disable optical font/size/weight matching and baseline measurement")
    p.add_argument("-p", "--preamble", type=Path, help="Extra LaTeX macro preamble file")
    p.add_argument("--preamble-text", default="", help="Inline LaTeX macro preamble text")
    p.add_argument("--no-user-preamble", action="store_true", help="Do not auto-load ~/.config/ltx/preamble.tex")
    p.add_argument("-o", "--out", type=str, help="Write PNG output to FILE (or '-' for raw PNG bytes on stdout)")
    p.add_argument("--json", action="store_true", help="Output JSON metadata to stdout")
    p.add_argument("--no-cache", action="store_true", help="Bypass cached PNGs")
    p.add_argument("--rebuild-fmt", action="store_true", help="Rebuild precompiled LaTeX format cache")
    p.add_argument("--clear-cache", action="store_true", help="Remove cached PNGs and format files")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def _validate_numeric_args(args: argparse.Namespace) -> str | None:
    if args.weight is not None and (not math.isfinite(args.weight) or args.weight < 0.7 or args.weight > 2.0):
        return "weight must be between 0.7 and 2.0"
    if not math.isfinite(args.scale) or args.scale <= 0:
        return "scale must be a positive finite number"
    if args.pad is not None and (args.pad < 0 or args.pad > 256):
        return "pad must be between 0 and 256"
    if args.cell_width is not None and (not math.isfinite(args.cell_width) or args.cell_width < 2.0 or args.cell_width > 256.0):
        return "cell-width must be between 2 and 256"
    if args.cell_height is not None and (not math.isfinite(args.cell_height) or args.cell_height < 8.0 or args.cell_height > 256.0):
        return "cell-height must be between 8 and 256"
    if args.dpi is not None and (args.dpi < 36 or args.dpi > 600):
        return "dpi must be between 36 and 600"
    return None


def _rebuild_formats_only(prog: str, renderer: LatexRenderer) -> int:
    from ltx_render.formats import ensure_rich_format, rebuild_existing_addon_fmts

    fmt = renderer.get_fmt()
    if fmt is None:
        sys.stderr.write(f"{prog}: failed to build precompiled LaTeX format\n")
        return 1
    print(f"Built {fmt}")
    rfmt = ensure_rich_format(rebuild=True)
    if rfmt is not None:
        print(f"Built {rfmt}")
    for afmt in rebuild_existing_addon_fmts():
        print(f"Built {afmt}")
    return 0


def run() -> None:
    """Console entry point for ltx-render."""
    try:
        raise SystemExit(main())
    except BrokenPipeError:
        raise SystemExit(0)


def main(argv: Sequence[str] | None = None) -> int:
    prog = Path(sys.argv[0]).name if sys.argv else "ltx-render"
    args = build_parser(prog).parse_args(argv)

    num_err = _validate_numeric_args(args)
    if num_err is not None:
        sys.stderr.write(f"{prog}: {num_err}\n")
        return 2

    if args.preamble is not None and not args.preamble.is_file():
        sys.stderr.write(f"{prog}: preamble not found: {args.preamble}\n")
        return 2

    if args.clear_cache:
        if CACHE_DIR.exists():
            shutil.rmtree(CACHE_DIR, ignore_errors=True)
        quiet_stdout = args.worker or args.batch or args.json or args.out == "-" or not sys.stdout.isatty()
        print(f"Cleared {CACHE_DIR}", file=sys.stderr if quiet_stdout else sys.stdout)
        if not args.expr and sys.stdin.isatty() and not args.rebuild_fmt and not args.worker and not args.batch and not args.font_info:
            return 0

    from ltx_render.theme import is_dark_hex, load_theme, normalize_hex

    theme = load_theme()
    try:
        fg_arg = normalize_hex(args.fg) if args.fg else None
        fg = fg_arg if fg_arg else (DEFAULT_LIGHT_FG if args.light else theme["FG"])
        bg_arg = normalize_hex(args.bg) if args.bg else None
        bg = bg_arg if bg_arg else (DEFAULT_LIGHT_BG if args.light else None)
    except ValueError as exc:
        sys.stderr.write(f"{prog}: {exc}\n")
        return 2

    optical_enabled = not args.no_optical
    eff_light = bool(args.light) or (bg is not None and not is_dark_hex(bg)) or (fg_arg is not None and is_dark_hex(fg))

    if args.worker:
        from ltx_render.worker import run_worker

        return run_worker(
            args.preamble,
            no_cache=args.no_cache,
            rebuild_fmt=args.rebuild_fmt,
            default_font=args.font,
            default_weight=args.weight,
            default_optical=optical_enabled,
            use_user_preamble=not args.no_user_preamble,
        )

    if args.batch:
        from ltx_render.worker import run_batch_stdin

        return run_batch_stdin(
            args.preamble,
            no_cache=args.no_cache,
            rebuild_fmt=args.rebuild_fmt,
            default_font=args.font,
            default_weight=args.weight,
            default_optical=optical_enabled,
            use_user_preamble=not args.no_user_preamble,
        )

    from ltx_render.fonts import available_math_fonts
    from ltx_render.optical import format_font_info, optical_to_dict, resolve_optical_profile

    opt, oerr = resolve_optical_profile(args.font, args.weight, optical=optical_enabled, is_light=eff_light)
    if oerr or opt is None:
        sys.stderr.write(f"{prog}: {oerr}\n")
        return 2

    if args.font_info:
        avail = available_math_fonts()
        if args.json:
            print(json.dumps(optical_to_dict(opt, avail), ensure_ascii=False, separators=(",", ":")))
        else:
            print(format_font_info(opt, avail))
        return 0

    from ltx_render.engine import LatexRenderer
    from ltx_render.util import check_unsafe_preamble
    from ltx_render.worker import load_preamble

    if args.preamble_text:
        pre_err = check_unsafe_preamble(args.preamble_text)
        if pre_err is not None:
            sys.stderr.write(f"{prog}: {pre_err}\n")
            return 2

    base_pre = load_preamble(args.preamble, include_user=not args.no_user_preamble)
    full_pre = "\n".join(p for p in (base_pre.strip(), args.preamble_text.strip()) if p)
    renderer = LatexRenderer(preamble=full_pre, no_cache=args.no_cache, rebuild_fmt=args.rebuild_fmt, optical=opt)

    if args.rebuild_fmt and not args.expr and sys.stdin.isatty():
        return _rebuild_formats_only(prog, renderer)

    raw_text = " ".join(args.expr).strip()
    if not raw_text:
        if not sys.stdin.isatty():
            raw_text = sys.stdin.read().strip()
        if not raw_text:
            sys.stderr.write(f"{prog}: no LaTeX expression provided\n")
            return 2

    from ltx_render.postprocess import render_postprocessed_png, write_render_png
    from ltx_render.types import RenderSpec, spec_key, strip_outer_delims
    from ltx_render.util import is_diagram_expr, png_size_bytes

    if args.raw_expr:
        inner, forced_disp, detected_env = raw_text, None, False
    else:
        inner, forced_disp, detected_env = strip_outer_delims(raw_text)
    if not inner:
        sys.stderr.write(f"{prog}: LaTeX expression is empty\n")
        return 2

    is_env = True if args.env else detected_env
    if args.inline:
        disp = False
    elif args.display:
        disp = True
    elif forced_disp is not None:
        disp = forced_disp
    else:
        disp = True
    is_disp_like = disp or is_env

    scale = max(0.3, min(4.0, args.scale))
    if args.dpi is not None:
        dpi = args.dpi
    elif args.cell_height is not None:
        dpi = opt.display_dpi(args.cell_height, scale) if is_disp_like else opt.inline_dpi(args.cell_height, scale)
    else:
        dpi = 300

    spec = RenderSpec(inner, is_disp_like, is_env, dpi, fg, renderer.preamble_hash)
    glyphs, errors = renderer.render_batch([spec])
    key = spec_key(spec)
    glyph = glyphs.get(key)
    if glyph is None:
        err_msg = errors.get(key, "render failed")
        if args.json:
            print(json.dumps({"ok": False, "error": err_msg}, ensure_ascii=False, separators=(",", ":")))
        else:
            sys.stderr.write(f"{prog}: {err_msg}\n")
        return 1

    eff_weight = 1.0 if (is_diagram_expr(inner, is_env) and args.weight is None) else opt.weight
    if args.raw_glyph:
        out_path = glyph.png_path
        w, h = glyph.w, glyph.h
        png_bytes: bytes | None = None
    else:
        align_inline = (
            not args.card
            and not disp
            and not is_env
            and args.cell_width is not None
            and args.cell_height is not None
        )
        if args.out and args.out != "-":
            png_bytes = render_postprocessed_png(
                glyph, bg, args.card, theme,
                pad=args.pad, crop=args.crop, weight=eff_weight,
                cell_width=args.cell_width if align_inline else None,
                cell_height=args.cell_height if align_inline else None,
                baseline_ratio=opt.baseline_ratio if align_inline else None,
            )
            dest = Path(args.out)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(png_bytes)
            out_path = dest
            sz = png_size_bytes(png_bytes) or (glyph.w, glyph.h)
            w, h = sz
        else:
            out_path, (w, h) = write_render_png(
                glyph, bg, args.card, theme, args.no_cache,
                pad=args.pad, crop=args.crop, weight=eff_weight,
                cell_width=args.cell_width if align_inline else None,
                cell_height=args.cell_height if align_inline else None,
                baseline_ratio=opt.baseline_ratio if align_inline else None,
            )
            png_bytes = None

    if args.out == "-":
        data = png_bytes if png_bytes is not None else out_path.read_bytes()
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
        return 0

    if args.out and args.raw_glyph:
        dest = Path(args.out)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(out_path, dest)
        out_path = dest

    if args.json:
        print(
            json.dumps(
                {
                    "ok": True,
                    "path": str(out_path),
                    "w": w,
                    "h": h,
                    "width": w,
                    "height": h,
                    "depth": glyph.depth,
                    "glyph_height": glyph.height,
                    "has_baseline": glyph.has_baseline,
                    "dpi": dpi,
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )
        return 0

    if args.out:
        return 0

    if not sys.stdout.isatty():
        data = png_bytes if png_bytes is not None else out_path.read_bytes()
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
        return 0

    print(str(out_path))
    return 0
