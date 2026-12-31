"""Interactive multiline TikZ REPL (`tikz` on a TTY or `tikz -r`)."""

from __future__ import annotations

import math
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from ltx_tikz.compiler import compile_tikz_diagram, resolve_tikz_colors
from ltx_tikz.constants import BASE_PACKAGES, DEFAULT_TIKZ_LIBS, TIKZ_HISTORY_FILE
from ltx_tikz.layout import render_export_png
from ltx_tikz.lexer import parse_lib_list
from ltx_tikz.parser import TikzJob, is_tikz_block_incomplete, parse_tikz_source
from ltx_tikz.pdf_compile import ensure_rich_format
from ltx_tikz.runner import emit_tikz_glyph
from ltx_tikz.terminal import copy_png_to_clipboard, get_term_metrics, readline_history
from ltx_tikz.theme import ansi_fg, is_dark_hex, normalize_hex
from ltx_tikz.util import atomic_write_bytes, auto_dpi, is_vector_path


@dataclass
class _TikzReplState:
    libs: list[str]
    fg: str | None
    bg: str | None
    light: bool
    border: float
    scale: float
    rebuild_fmt: bool
    dpi_arg: int | None = None
    replaces_amssymb: bool = False
    base_packages: str = BASE_PACKAGES
    weight: float = 1.0
    fmt_path: Path | None = None
    fmt_checked: bool = False
    last_job: TikzJob | None = None
    last_raw: str | None = None
    buf: list[str] = field(default_factory=list)

    def get_fmt(self) -> Path | None:
        if self.replaces_amssymb:
            return None
        if not self.fmt_checked or (self.fmt_path is not None and not self.fmt_path.is_file()):
            self.fmt_path = ensure_rich_format(rebuild=self.rebuild_fmt and not self.fmt_checked)
            self.fmt_checked = True
        return self.fmt_path


def _export_last_diagram(
    st_cmd: str,
    state: _TikzReplState,
    theme: dict[str, str],
    raw_colors: bool,
    no_cache: bool,
    colors: tuple[str, str, str, str],
) -> None:
    dim, red, grn, rst = colors
    if state.last_job is None or not state.last_job.diagrams:
        print(f"{dim}nothing rendered yet{rst}")
        return
    is_card = st_cmd == ":card"
    dest = Path(st_cmd.split(None, 1)[1]).expanduser() if st_cmd.startswith(":save ") else None
    is_vec = is_vector_path(dest)
    fg, bg, adapt_dark, map_white, page_bg = resolve_tikz_colors(
        theme, state.fg, state.bg, state.light, raw_colors, for_display=False, card=is_card,
    )
    export_dpi = state.dpi_arg if state.dpi_arg is not None else 300
    g, err = compile_tikz_diagram(
        state.last_job.diagrams[-1], state.last_job.preamble, export_dpi, fg, state.last_job.border,
        theme, state.get_fmt(), adapt_dark=adapt_dark, map_white=map_white, page_bg=page_bg,
        no_cache=no_cache, need_glyph=not is_vec, vector_out=dest if is_vec else None,
        base_packages=state.base_packages,
    )
    if err:
        print(f"{red}{err}{rst}")
    elif dest is not None:
        if not is_vec and g is not None:
            try:
                atomic_write_bytes(dest, render_export_png(g, bg_hex=bg, card=False, theme=theme, weight=state.weight))
            except OSError as exc:
                print(f"{red}failed to write {dest}: {exc}{rst}")
                return
        print(f"{grn}saved {dest}{rst}")
    elif g is not None:
        if copy_png_to_clipboard(render_export_png(g, bg_hex=bg, card=is_card, theme=theme, weight=state.weight)):
            print(f"{grn}copied PNG to clipboard{rst}")
        else:
            print(f"{red}copy failed{rst}")


def _handle_command(
    st_cmd: str,
    state: _TikzReplState,
    theme: dict[str, str],
    raw_colors: bool,
    no_cache: bool,
    colors: tuple[str, str, str, str],
) -> str | None:
    dim, red, _, rst = colors
    if st_cmd in (":q", ":quit", ":exit"):
        return "quit"
    if st_cmd == ":clear":
        sys.stdout.write("\x1b_Ga=d,d=A,q=2\x1b\\\x1b[2J\x1b[H")
        sys.stdout.flush()
    elif st_cmd == ":help":
        print(f"{dim}:lib LIBS | :libs | :fg #hex | :bg #hex|none | :light | :scale N | :border PT | :save FILE(.png/.svg/.pdf) | :copy | :card | :show | :clear | :q{rst}")
    elif st_cmd in (":lib", ":libs"):
        shown = list(DEFAULT_TIKZ_LIBS)
        for item in state.libs:
            pl, _ = parse_lib_list(item)
            for x in pl:
                if x not in shown:
                    shown.append(x)
        print(f"{dim}libs: {', '.join(shown)}{rst}")
    elif st_cmd.startswith(":lib "):
        pl, lerr = parse_lib_list(st_cmd.split(None, 1)[1])
        if lerr:
            print(f"{red}{lerr}{rst}")
        else:
            state.libs.extend(pl)
            print(f"{dim}added: {', '.join(pl)}{rst}")
    elif st_cmd == ":scale":
        print(f"{red}usage: :scale <0.3..4.0>{rst}")
    elif st_cmd.startswith(":scale "):
        try:
            val = float(st_cmd.split(None, 1)[1])
            if not math.isfinite(val):
                raise ValueError("non-finite")
            state.scale = max(0.3, min(4.0, val))
            print(f"{dim}scale: {state.scale}{rst}")
        except ValueError:
            print(f"{red}invalid scale{rst}")
    elif st_cmd == ":border":
        print(f"{red}usage: :border <pt>{rst}")
    elif st_cmd.startswith(":border "):
        try:
            val = float(st_cmd.split(None, 1)[1])
            if not math.isfinite(val) or val < 0.0 or val > 72.0:
                raise ValueError("out of range")
            state.border = val
            print(f"{dim}border: {state.border:g}pt{rst}")
        except ValueError:
            print(f"{red}invalid border (must be 0–72 pt){rst}")
    elif st_cmd == ":fg":
        print(f"{red}usage: :fg #rrggbb{rst}")
    elif st_cmd.startswith(":fg "):
        try:
            state.fg = normalize_hex(st_cmd.split(None, 1)[1])
            print(f"{dim}fg: {state.fg}{rst}")
        except ValueError as exc:
            print(f"{red}{exc}{rst}")
    elif st_cmd == ":bg":
        print(f"{red}usage: :bg #rrggbb|none{rst}")
    elif st_cmd.startswith(":bg "):
        val = st_cmd.split(None, 1)[1].strip()
        if val.lower() in ("none", "transparent", "clear"):
            state.bg = None
            state.light = False
            print(f"{dim}bg: transparent{rst}")
        else:
            try:
                state.bg = normalize_hex(val)
                if is_dark_hex(state.bg):
                    state.light = False
                print(f"{dim}bg: {state.bg}{rst}")
            except ValueError as exc:
                print(f"{red}{exc}{rst}")
    elif st_cmd == ":light":
        state.light = not state.light
        print(f"{dim}light: {'on' if state.light else 'off'}{rst}")
    elif st_cmd == ":show":
        print(state.last_raw if state.last_raw else f"{dim}nothing rendered yet{rst}")
    elif st_cmd == ":save":
        print(f"{red}usage: :save FILE(.png/.svg/.pdf){rst}")
    elif st_cmd in (":copy", ":card") or st_cmd.startswith(":save "):
        _export_last_diagram(st_cmd, state, theme, raw_colors, no_cache, colors)
    elif st_cmd.startswith(":"):
        print(f"{red}unknown command {st_cmd.split()[0]!r} (type :help){rst}")
    else:
        return None
    return "handled"


def run_tikz_repl(
    theme: dict[str, str],
    base_preamble: str,
    *,
    cli_libs: Sequence[str],
    fg_arg: str | None,
    bg_arg: str | None,
    light: bool,
    raw_colors: bool,
    border: float,
    scale: float,
    dpi_arg: int | None = None,
    indent: int,
    center: bool,
    force_kitty: bool,
    no_cache: bool,
    rebuild_fmt: bool,
    base_packages: str = BASE_PACKAGES,
    replaces_amssymb: bool = False,
    weight: float = 1.0,
) -> int:
    acc, dim, red, grn, rst = (
        ansi_fg(theme["ACCENT"]),
        ansi_fg(theme["FG_DARK"]),
        ansi_fg("#e68183"),
        ansi_fg("#8ec07c"),
        "\x1b[0m",
    )
    prompt = f"\x01{acc}\x02tikz\x01{rst}\x02 \x01{dim}\x02❯\x01{rst}\x02 "
    cont_prompt = f"   \x01{dim}\x02…\x01{rst}\x02 "
    colors = (dim, red, grn, rst)
    state = _TikzReplState(
        list(cli_libs), fg_arg, bg_arg, light, border, scale, rebuild_fmt,
        dpi_arg=dpi_arg, replaces_amssymb=replaces_amssymb, base_packages=base_packages, weight=weight,
    )

    print(f"{acc}tikz{rst} {dim}interactive TikZ · :lib LIBS · :fg #hex · :bg #hex|none · :light · :scale N · :save FILE · :copy · :card · :q{rst}")

    with readline_history(TIKZ_HISTORY_FILE):
        while True:
            try:
                line = input(cont_prompt if state.buf else prompt)
            except EOFError:
                print()
                break
            except KeyboardInterrupt:
                print()
                state.buf.clear()
                continue

            if not state.buf:
                st_cmd = line.strip()
                if not st_cmd:
                    continue
                action = _handle_command(st_cmd, state, theme, raw_colors, no_cache, colors)
                if action == "quit":
                    break
                if action == "handled":
                    continue

            state.buf.append(line)
            joined = "\n".join(state.buf)
            if is_tikz_block_incomplete(joined):
                continue
            state.buf.clear()

            job, perr = parse_tikz_source(joined, cli_libs=state.libs, base_preamble=base_preamble, border_override=state.border)
            if perr or job is None:
                print(f"{red}{perr}{rst}")
                continue

            tm = get_term_metrics(force_kitty)
            dpi = state.dpi_arg if state.dpi_arg is not None else auto_dpi(tm.ch, state.scale)
            fg, bg, adapt_dark, map_white, page_bg = resolve_tikz_colors(
                theme, state.fg, state.bg, state.light, raw_colors, for_display=True, card=False,
            )
            fmt_path = state.get_fmt()
            for body in job.diagrams:
                g, err = compile_tikz_diagram(
                    body, job.preamble, dpi, fg, job.border, theme, fmt_path,
                    adapt_dark=adapt_dark, map_white=map_white, page_bg=page_bg,
                    no_cache=no_cache, base_packages=state.base_packages,
                )
                if err or g is None:
                    print(f"{red}{err or 'render failed'}{rst}")
                    continue
                state.last_job = job
                state.last_raw = joined
                if tm.is_kitty:
                    emit_tikz_glyph(g, tm, bg, indent, center, weight=state.weight)
                else:
                    print(body)
    return 0
