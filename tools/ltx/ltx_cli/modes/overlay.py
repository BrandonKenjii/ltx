"""Kitty overlay viewer mode (`ltx --overlay`)."""

from __future__ import annotations

import os
import select
import signal
import sys
import termios
import tty
from collections.abc import Callable

from ltx_cli.composite import DocumentScene, copy_scene_to_clipboard
from ltx_cli.modes.filter import _term_font_args, render_text_chunk
from ltx_cli.render_client import RemoteRenderer
from ltx_cli.terminal import TermMetrics, get_term_metrics, strip_ansi_with_map
from ltx_cli.theme import ansi_fg


def _wait_for_dismiss(on_resize: Callable[[], None] | None = None) -> None:
    """Wait on /dev/tty in cbreak mode, handling SIGWINCH redraws while keeping scrollback active."""
    try:
        tfd = os.open("/dev/tty", os.O_RDONLY)
    except OSError:
        return
    old = termios.tcgetattr(tfd)
    r_pipe = w_pipe = -1
    prev_handler = None
    if on_resize is not None:
        r_pipe, w_pipe = os.pipe()
        os.set_blocking(r_pipe, False)
        os.set_blocking(w_pipe, False)

        def _on_winch(_signum: int, _frame: object) -> None:
            try:
                os.write(w_pipe, b"\x01")
            except OSError:
                pass

        prev_handler = signal.signal(signal.SIGWINCH, _on_winch)

    try:
        tty.setcbreak(tfd)
        watch_fds = [tfd, r_pipe] if r_pipe >= 0 else [tfd]
        while True:
            try:
                readable, _, _ = select.select(watch_fds, [], [])
            except InterruptedError:
                continue
            if r_pipe in readable:
                # Drain burst of resize signals and wait briefly for the window size to settle.
                while True:
                    try:
                        os.read(r_pipe, 1024)
                    except BlockingIOError:
                        break
                    try:
                        more, _, _ = select.select([r_pipe], [], [], 0.06)
                    except InterruptedError:
                        continue
                    if not more:
                        break
                assert on_resize is not None
                on_resize()
                if tfd not in readable:
                    continue
            if tfd in readable:
                ch = os.read(tfd, 1)
                if not ch or ch in (b"q", b"Q", b"\x03", b"\x04", b"\r", b"\n"):
                    break
                if ch == b"\x1b":
                    if select.select([tfd], [], [], 0.025)[0]:
                        os.read(tfd, 64)
                        continue
                    break
    finally:
        if prev_handler is not None:
            signal.signal(signal.SIGWINCH, prev_handler)
        for fd in (r_pipe, w_pipe):
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
        termios.tcsetattr(tfd, termios.TCSADRAIN, old)
        os.close(tfd)


def run_overlay(
    renderer: RemoteRenderer,
    tm: TermMetrics,
    theme: dict[str, str],
    inline_dpi: int,
    display_dpi: int,
    bg_hex: str | None,
    indent: int,
    center: bool,
    *,
    copy: bool = False,
    card: bool = False,
    scale: float | None = None,
    explicit_dpi: int | None = None,
) -> int:
    dim = ansi_fg(theme["FG_DARK"])
    acc = ansi_fg(theme["ACCENT"])
    rst = "\x1b[0m"

    lines = sys.stdin.read().splitlines()
    while lines and strip_ansi_with_map(lines[-1])[0].strip() == "":
        lines.pop()
    raw = "\n".join(lines) + ("\n" if lines else "")

    def _emit_overlay(cur_tm: TermMetrics, cur_in_dpi: int, cur_disp_dpi: int, *, clear: bool, do_copy: bool) -> None:
        if not clear:
            sys.stdout.write(f"\r{dim}Rendering LaTeX…{rst}")
            sys.stdout.flush()

        stats: dict[str, int] = {"rendered": 0}
        scene = DocumentScene()
        if raw:
            rendered, _, _ = render_text_chunk(
                raw, renderer, cur_tm, cur_in_dpi, cur_disp_dpi, bg_hex, indent, center, False, 0, stats,
                collector=scene.items if do_copy else None,
                use_placeholders=True,
            )
        else:
            rendered = f"\n  {dim}Nothing on screen to render.{rst}\n"

        copy_tag = ""
        if do_copy and raw:
            font_path, cell_pct = _term_font_args(renderer)
            ok, _ = copy_scene_to_clipboard(
                scene, cur_tm, theme, fg=renderer.fg, bg_hex=bg_hex, card=card,
                baseline_ratio=renderer.baseline_ratio,
                term_font_path=font_path, cell_height_pct=cell_pct,
                renderer=renderer,
            )
            copy_tag = " · copied" if ok else " · copy failed"

        sys.stdout.write("\x1b[2J\x1b[3J\x1b[H" if clear else "\r\x1b[2K")
        sys.stdout.write(rendered)
        count = stats["rendered"]
        noun = "equation" if count == 1 else "equations"
        label = f" ltx · {count} {noun} rendered{copy_tag} · q / Esc close · wheel / Shift+PgUp scroll "
        dash_n = max(2, max(20, cur_tm.cols) - len(label))
        left_d = dash_n // 2
        right_d = dash_n - left_d
        if not rendered.endswith("\n"):
            sys.stdout.write("\n")
        sys.stdout.write(
            f"\n{dim}{'─' * left_d}{acc} ltx {dim}· {count} {noun} rendered{copy_tag} · "
            f"q / Esc close · wheel / Shift+PgUp scroll {'─' * right_d}{rst}"
        )
        sys.stdout.flush()

    last_geom = (tm.rows, tm.cols, tm.cw, tm.ch)
    _emit_overlay(tm, inline_dpi, display_dpi, clear=False, do_copy=copy)

    def _on_resize() -> None:
        nonlocal last_geom
        new_tm = get_term_metrics(force_kitty=True)
        geom = (new_tm.rows, new_tm.cols, new_tm.cw, new_tm.ch)
        if geom == last_geom:
            return
        last_geom = geom
        if explicit_dpi is not None:
            new_in = new_disp = explicit_dpi
        elif scale is not None:
            new_in = renderer.optical.inline_dpi(new_tm.ch, scale)
            new_disp = renderer.optical.display_dpi(new_tm.ch, scale)
        else:
            new_in, new_disp = inline_dpi, display_dpi
        _emit_overlay(new_tm, new_in, new_disp, clear=True, do_copy=False)

    _wait_for_dismiss(on_resize=_on_resize)
    return 0
