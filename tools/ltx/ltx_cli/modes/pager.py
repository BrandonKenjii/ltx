"""Scrollable, searchable, resize-safe note pager for Markdown, LaTeX, and Typst notes (`--pager`)."""

from __future__ import annotations

import codecs
import os
import re
import select
import sys
from collections.abc import Callable

from ltx_cli.terminal import (
    TermMetrics,
    cbreak_tty_with_winch,
    clip_ansi_line,
    get_term_metrics,
    strip_ansi_with_map,
)
from ltx_cli.theme import ansi_fg

_KITTY_APC_RE = re.compile(r"\x1b_G[^\x1b]*\x1b\\")
_KITTY_CLEAR_ALL = "\x1b_Ga=d,d=a,q=2\x1b\\"


def _extract_kitty_apc(rendered: str) -> tuple[str, str]:
    """Separate Kitty graphics APC uploads from visible lines so images stay loaded across scroll/jump."""
    apcs: list[str] = []

    def _collect(m: re.Match[str]) -> str:
        apcs.append(m.group(0))
        return ""

    stripped = _KITTY_APC_RE.sub(_collect, rendered)
    return "".join(apcs), stripped


def run_pager(
    render_fn: Callable[[TermMetrics], str],
    tm: TermMetrics,
    theme: dict[str, str],
    *,
    title: str = "ltx",
) -> int:
    """Display rendered lines in an alternate-screen pager that re-renders cleanly on SIGWINCH."""
    try:
        ctx = cbreak_tty_with_winch(watch_winch=True)
        tfd, r_pipe = ctx.__enter__()
    except OSError:
        sys.stdout.write(render_fn(tm))
        sys.stdout.flush()
        return 0

    dim = ansi_fg(theme.get("FG_DARK", "#7d8b82"))
    acc = ansi_fg(theme.get("ACCENT", "#8ec07c"))
    rst = "\x1b[0m"
    force_kitty = tm.is_kitty

    cur_tm = tm
    lines: list[str] = []
    plains: list[str] = []
    top = 0
    search_query = ""
    matches: list[int] = []
    match_idx = -1

    def _rebuild(new_tm: TermMetrics) -> None:
        nonlocal cur_tm, lines, plains, top, matches, match_idx
        cur_tm = new_tm
        rendered = render_fn(cur_tm)
        apc_payload, body = _extract_kitty_apc(rendered)
        if cur_tm.is_kitty:
            sys.stdout.write(_KITTY_CLEAR_ALL)
            if apc_payload:
                sys.stdout.write(apc_payload)
            sys.stdout.flush()
        lines = body.splitlines() or [""]
        plains = [strip_ansi_with_map(ln)[0].lower() for ln in lines]
        body_h = max(1, cur_tm.rows - 1)
        top = max(0, min(top, max(0, len(lines) - body_h)))
        if search_query:
            q = search_query.lower()
            matches = [i for i, p in enumerate(plains) if q in p]
            match_idx = 0 if matches else -1

    def _draw(status_msg: str = "") -> None:
        body_h = max(1, cur_tm.rows - 1)
        cols = max(1, cur_tm.cols)
        end = min(len(lines), top + body_h)
        buf: list[str] = ["\x1b[H\x1b[2J"]
        for row_i in range(body_h):
            line_i = top + row_i
            if line_i < end:
                clipped = clip_ansi_line(lines[line_i], cols)
                buf.append(f"\x1b[{row_i + 1};1H{clipped}\x1b[0m")
        pct = 100 if len(lines) <= body_h else round(100 * end / max(1, len(lines)))
        if status_msg:
            bar = f" {acc}{status_msg}{rst}"
        else:
            s_hint = f" · /{search_query} ({match_idx + 1}/{len(matches)})" if search_query and matches else (
                f" · /{search_query} (no match)" if search_query else ""
            )
            bar = (
                f" {acc}{title}{dim} · {top + 1}-{end}/{len(lines)} ({pct}%)"
                f"{s_hint} · j/k scroll · / search · n/N next · g/G top/end · q quit{rst}"
            )
        buf.append(f"\x1b[{cur_tm.rows};1H\x1b[2K{clip_ansi_line(bar, cols)}{rst}")
        sys.stdout.write("".join(buf))
        sys.stdout.flush()

    def _read_search_input() -> str:
        query = ""
        decoder = codecs.getincrementaldecoder("utf-8")("ignore")
        _draw("/")
        while True:
            ch = os.read(tfd, 1)
            if not ch or ch in (b"\r", b"\n"):
                return query
            if ch == b"\x03":
                return ""
            if ch == b"\x1b":
                if select.select([tfd], [], [], 0.025)[0]:
                    os.read(tfd, 16)
                    continue
                return ""
            if ch in (b"\x7f", b"\x08"):
                decoder.reset()
                query = query[:-1]
            elif ch[0] >= 0x20:
                piece = decoder.decode(ch)
                if piece:
                    query += piece
            _draw("/" + query)

    try:
        sys.stdout.write("\x1b[?1049h\x1b[?25l")
        sys.stdout.flush()
        _rebuild(cur_tm)
        _draw()

        while True:
            try:
                readable, _, _ = select.select([tfd, r_pipe], [], [])
            except InterruptedError:
                continue

            if r_pipe in readable:
                while True:
                    try:
                        os.read(r_pipe, 1024)
                    except BlockingIOError:
                        break
                    try:
                        more, _, _ = select.select([r_pipe], [], [], 0.05)
                    except InterruptedError:
                        continue
                    if not more:
                        break
                new_tm = get_term_metrics(force_kitty=force_kitty)
                _rebuild(new_tm)
                _draw()
                if tfd not in readable:
                    continue

            if tfd in readable:
                ch = os.read(tfd, 1)
                body_h = max(1, cur_tm.rows - 1)
                max_top = max(0, len(lines) - body_h)
                if not ch or ch in (b"q", b"Q", b"\x03", b"\x04"):
                    break
                if ch in (b"j", b"\r", b"\n"):
                    top = min(max_top, top + 1)
                elif ch == b"k":
                    top = max(0, top - 1)
                elif ch == b" ":
                    top = min(max_top, top + max(1, body_h - 1))
                elif ch == b"b":
                    top = max(0, top - max(1, body_h - 1))
                elif ch == b"g":
                    top = 0
                elif ch == b"G":
                    top = max_top
                elif ch == b"d":
                    top = min(max_top, top + max(1, body_h // 2))
                elif ch == b"u":
                    top = max(0, top - max(1, body_h // 2))
                elif ch == b"/":
                    q = _read_search_input()
                    if q:
                        search_query = q
                        ql = q.lower()
                        matches = [i for i, p in enumerate(plains) if ql in p]
                        if matches:
                            after = [idx for idx, line_no in enumerate(matches) if line_no >= top]
                            match_idx = after[0] if after else 0
                            top = min(max_top, matches[match_idx])
                        else:
                            match_idx = -1
                elif ch == b"n" and matches:
                    match_idx = (match_idx + 1) % len(matches)
                    top = min(max_top, matches[match_idx])
                elif ch == b"N" and matches:
                    match_idx = (match_idx - 1) % len(matches)
                    top = min(max_top, matches[match_idx])
                elif ch == b"\x1b":
                    if select.select([tfd], [], [], 0.025)[0]:
                        seq = os.read(tfd, 16)
                        if seq.startswith(b"[A"):
                            top = max(0, top - 1)
                        elif seq.startswith(b"[B"):
                            top = min(max_top, top + 1)
                        elif seq.startswith(b"[5~"):
                            top = max(0, top - max(1, body_h - 1))
                        elif seq.startswith(b"[6~"):
                            top = min(max_top, top + max(1, body_h - 1))
                        elif seq.startswith(b"[H"):
                            top = 0
                        elif seq.startswith(b"[F"):
                            top = max_top
                    else:
                        break
                _draw()
    finally:
        ctx.__exit__(None, None, None)
        if cur_tm.is_kitty:
            sys.stdout.write(_KITTY_CLEAR_ALL)
        sys.stdout.write("\x1b[?25h\x1b[?1049l")
        sys.stdout.flush()
    return 0
