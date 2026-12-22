"""Interactive LaTeX REPL mode (`ltx` on a TTY or `ltx -r`)."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

from ltx_cli.composite import DocumentScene, copy_scene_to_clipboard
from ltx_cli.constants import HISTORY_FILE
from ltx_cli.layout import layout_display_glyph, layout_inline_glyph
from ltx_cli.modes.filter import _term_font_args, render_text_chunk
from ltx_cli.render_client import RemoteRenderer, RenderSpec, spec_key
from ltx_cli.scanner import is_diagram_expr, scan_math, strip_outer_delims
from ltx_cli.terminal import copy_png_to_clipboard, get_term_metrics, kitty_image_seq, readline_history
from ltx_cli.theme import ansi_fg, normalize_hex


@dataclass
class _ReplState:
    scale: float
    display_mode: bool = True
    last_spec: RenderSpec | None = None
    auto_copy: bool = False
    card: bool = False


def _export_last(
    line: str,
    st: _ReplState,
    renderer: RemoteRenderer,
    bg_hex: str | None,
    dim: str,
    red: str,
    grn: str,
    rst: str,
) -> None:
    if st.last_spec is None:
        print(f"{dim}nothing rendered yet{rst}")
        return
    is_card = line == ":card"
    eff_w = 1.0 if (is_diagram_expr(st.last_spec.expr, st.last_spec.is_env) and renderer.weight_arg is None) else renderer.weight
    exp_path, err = renderer.render_export(
        st.last_spec.expr,
        display=st.last_spec.display,
        is_env=st.last_spec.is_env,
        dpi=300,
        fg=st.last_spec.fg,
        bg=bg_hex,
        card=is_card,
        weight=eff_w,
    )
    if exp_path is None:
        print(f"{red}{err or 'export failed'}{rst}")
        return
    png = exp_path.read_bytes()
    if line.startswith(":save "):
        dest = Path(line.split(None, 1)[1]).expanduser()
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(png)
        print(f"{grn}saved {dest}{rst}")
        return
    if copy_png_to_clipboard(png):
        print(f"{grn}copied PNG to clipboard{rst}")
    else:
        print(f"{red}copy failed{rst}")


def _handle_command(
    line: str,
    st: _ReplState,
    renderer: RemoteRenderer,
    bg_hex: str | None,
    colors: tuple[str, str, str, str],
) -> str | None:
    """Handle REPL `:` commands. Returns 'quit', 'handled', or None if `line` is not a command."""
    dim, red, grn, rst = colors
    if line in (":q", ":quit", ":exit"):
        return "quit"
    if line == ":clear":
        sys.stdout.write("\x1b[2J\x1b[H")
        sys.stdout.flush()
    elif line == ":d":
        st.display_mode = True
        print(f"{dim}mode: display{rst}")
    elif line == ":i":
        st.display_mode = False
        print(f"{dim}mode: inline{rst}")
    elif line.startswith(":scale "):
        try:
            st.scale = max(0.3, min(4.0, float(line.split(None, 1)[1])))
            print(f"{dim}scale: {st.scale}{rst}")
        except ValueError:
            print(f"{red}invalid scale{rst}")
    elif line.startswith(":fg "):
        try:
            renderer.fg = normalize_hex(line.split(None, 1)[1])
            print(f"{dim}fg: {renderer.fg}{rst}")
        except ValueError as exc:
            print(f"{red}{exc}{rst}")
    elif line in (":copy", ":card") or line.startswith(":save "):
        _export_last(line, st, renderer, bg_hex, dim, red, grn, rst)
    elif line == ":autocopy":
        st.auto_copy = not st.auto_copy
        print(f"{dim}auto-copy: {'on' if st.auto_copy else 'off'}{rst}")
    elif line == ":help":
        print(f"{dim}:d display | :i inline | :autocopy | :scale N | :fg #hex | :copy | :card | :save FILE | :clear | :q{rst}")
    else:
        return None
    return "handled"


def run_repl(
    renderer: RemoteRenderer,
    theme: dict[str, str],
    scale: float,
    bg_hex: str | None,
    indent: int,
    center: bool,
    force_kitty: bool,
    *,
    auto_copy: bool = False,
    card: bool = False,
) -> int:
    acc = ansi_fg(theme["ACCENT"])
    dim = ansi_fg(theme["FG_DARK"])
    red = ansi_fg("#e68183")
    grn = ansi_fg("#8ec07c")
    rst = "\x1b[0m"
    prompt = f"\x01{acc}\x02ltx\x01{rst}\x02 \x01{dim}\x02❯\x01{rst}\x02 "

    st = _ReplState(scale=scale, auto_copy=auto_copy, card=card)
    print(f"{acc}ltx{rst} {dim}interactive LaTeX · :d display · :i inline · :autocopy · :copy · :scale N · :fg #hex · :clear · :q{rst}")

    with readline_history(HISTORY_FILE):
        while True:
            try:
                line = input(prompt).strip()
            except EOFError:
                print()
                break
            except KeyboardInterrupt:
                print()
                continue
            if not line:
                continue

            action = _handle_command(line, st, renderer, bg_hex, (dim, red, grn, rst))
            if action == "quit":
                break
            if action == "handled":
                continue

            tm = get_term_metrics(force_kitty)
            inline_dpi = max(72, min(600, round(renderer.inline_dpi_factor * tm.ch * st.scale)))
            display_dpi = max(96, min(600, round(renderer.display_dpi_factor * tm.ch * st.scale)))
            spans = scan_math(line)
            if spans and not (len(spans) == 1 and spans[0].start == 0 and spans[0].end == len(line)):
                scene = DocumentScene()
                rendered, _, errs = render_text_chunk(
                    line + "\n", renderer, tm, inline_dpi, display_dpi, bg_hex, indent, center, True,
                    collector=scene.items if st.auto_copy else None,
                )
                sys.stdout.write(rendered)
                sys.stdout.flush()
                for e in errs:
                    print(f"{red}{e}{rst}")
                if st.auto_copy:
                    font_path, cell_pct = _term_font_args(renderer)
                    ok, msg = copy_scene_to_clipboard(
                        scene, tm, theme, fg=renderer.fg, bg_hex=bg_hex, card=st.card,
                        baseline_ratio=renderer.baseline_ratio,
                        term_font_path=font_path, cell_height_pct=cell_pct,
                    )
                    print(f"{grn if ok else red}{msg.lower()}{rst}")
                continue

            inner, forced_disp, is_env = strip_outer_delims(line)
            disp = st.display_mode if forced_disp is None else forced_disp
            spec = RenderSpec(inner, disp or is_env, is_env, display_dpi if (disp or is_env) else inline_dpi, renderer.fg, renderer.preamble_hash)
            g, e = renderer.render_batch([spec])
            key = spec_key(spec)
            glyph = g.get(key)
            if glyph is None:
                print(f"{red}{e.get(key, 'render failed')}{rst}")
                continue
            st.last_spec = spec
            if not tm.is_kitty:
                print(inner)
            else:
                eff_w = 1.0 if is_diagram_expr(inner, is_env) else renderer.weight
                if disp or is_env:
                    png, ic, ir = layout_display_glyph(glyph, tm, bg_hex=bg_hex, indent=0 if center else indent, weight=eff_w)
                    pad = " " * (max(0, (tm.cols - ic) // 2) if center else indent)
                    sys.stdout.write(f"{pad}{kitty_image_seq(png, ic, ir)}\n")
                else:
                    png, ic, ir, _ = layout_inline_glyph(
                        glyph, tm, bg_hex=bg_hex, baseline_ratio=renderer.baseline_ratio, weight=eff_w,
                    )
                    sys.stdout.write(f"{' ' * indent}{kitty_image_seq(png, ic, ir)}\n")
                sys.stdout.flush()

            if st.auto_copy:
                _export_last(":card" if st.card else ":copy", st, renderer, bg_hex, dim, red, grn, rst)
    return 0
