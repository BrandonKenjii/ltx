"""Kitty overlay viewer mode (`ltx --overlay`)."""

from __future__ import annotations

import os
import select
import sys
import termios
import tty

from ltx.modes.filter import render_text_chunk
from ltx.render.engine import LatexRenderer
from ltx.terminal import TermMetrics, strip_ansi_with_map
from ltx.theme import ansi_fg


def _wait_for_dismiss() -> None:
    """Wait on /dev/tty in cbreak mode while keeping Kitty normal-screen scrollback active."""
    try:
        tfd = os.open("/dev/tty", os.O_RDONLY)
    except OSError:
        return
    old = termios.tcgetattr(tfd)
    try:
        tty.setcbreak(tfd)
        while True:
            ch = os.read(tfd, 1)
            if not ch or ch in (b"q", b"Q", b"\x03", b"\x04", b"\r", b"\n"):
                break
            if ch == b"\x1b":
                # Ignore arrow/function/mouse escape sequences; close on standalone Esc
                if select.select([tfd], [], [], 0.025)[0]:
                    os.read(tfd, 64)
                    continue
                break
    finally:
        termios.tcsetattr(tfd, termios.TCSADRAIN, old)
        os.close(tfd)


def run_overlay(
    renderer: LatexRenderer,
    tm: TermMetrics,
    theme: dict[str, str],
    inline_dpi: int,
    display_dpi: int,
    bg_hex: str | None,
    indent: int,
    center: bool,
) -> int:
    dim = ansi_fg(theme["FG_DARK"])
    acc = ansi_fg(theme["ACCENT"])
    rst = "\x1b[0m"

    lines = sys.stdin.read().splitlines()
    while lines and strip_ansi_with_map(lines[-1])[0].strip() == "":
        lines.pop()
    raw = "\n".join(lines) + ("\n" if lines else "")

    sys.stdout.write(f"\r{dim}Rendering LaTeX…{rst}")
    sys.stdout.flush()

    stats: dict[str, int] = {"rendered": 0}
    if raw:
        rendered, _, _ = render_text_chunk(
            raw, renderer, tm, inline_dpi, display_dpi, bg_hex, indent, center, False, 0, stats
        )
    else:
        rendered = f"\n  {dim}Nothing on screen to render.{rst}\n"

    sys.stdout.write("\r\x1b[2K")
    sys.stdout.write(rendered)
    count = stats["rendered"]
    noun = "equation" if count == 1 else "equations"
    label = f" ltx · {count} {noun} rendered · q / Esc close · wheel / Shift+PgUp scroll "
    dash_n = max(2, max(20, tm.cols) - len(label))
    left_d = dash_n // 2
    right_d = dash_n - left_d
    if not rendered.endswith("\n"):
        sys.stdout.write("\n")
    sys.stdout.write(
        f"\n{dim}{'─' * left_d}{acc} ltx {dim}· {count} {noun} rendered · "
        f"q / Esc close · wheel / Shift+PgUp scroll {'─' * right_d}{rst}"
    )
    sys.stdout.flush()
    _wait_for_dismiss()
    return 0
