"""Live-reload TikZ watch mode (`tikz --watch`)."""

from __future__ import annotations

import signal
import sys
import time
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from ltx_tikz.compiler import compile_tikz_diagram, resolve_tikz_colors
from ltx_tikz.constants import BASE_PACKAGES, USER_PREAMBLE
from ltx_tikz.layout import render_export_png
from ltx_tikz.parser import TikzJob, parse_tikz_source
from ltx_tikz.pdf_compile import ensure_rich_format
from ltx_tikz.render_client import RenderedGlyph
from ltx_tikz.runner import emit_tikz_glyph, numbered_out_path
from ltx_tikz.terminal import TermMetrics, get_term_metrics
from ltx_tikz.theme import ansi_fg
from ltx_tikz.util import atomic_write_bytes, auto_dpi, compile_workers, is_vector_path, load_preamble_files, new_pool


def _snapshot_paths(paths: Sequence[Path]) -> tuple[tuple[str, int, int], ...]:
    items: list[tuple[str, int, int]] = []
    for p in paths:
        try:
            st = p.stat()
            items.append((str(p), st.st_mtime_ns, st.st_size))
        except OSError:
            items.append((str(p), -1, -1))
    return tuple(items)


def _compile_watch_jobs(
    raws: list[tuple[str, str]],
    *,
    cli_libs: Sequence[str],
    cur_pre: str,
    border_override: float | None,
    out_path: Path | None,
    is_vector: bool,
    dpi: int,
    fg: str,
    bg: str | None,
    card: bool,
    theme: dict[str, str],
    fmt_path: Path | None,
    adapt_dark: bool,
    map_white: bool,
    page_bg: str | None,
    no_cache: bool,
    is_kitty: bool,
    base_packages: str,
    weight: float,
) -> tuple[list[tuple[str, bool, RenderedGlyph]], str | None]:
    parsed_jobs: list[tuple[str, TikzJob]] = []
    for lbl, raw in raws:
        job, perr = parse_tikz_source(raw, cli_libs=cli_libs, base_preamble=cur_pre, border_override=border_override)
        if perr or job is None:
            return [], f"{lbl}: {perr}"
        parsed_jobs.append((lbl, job))

    total = sum(len(j.diagrams) for _, j in parsed_jobs)
    wtasks: list[tuple[str, bool, TikzJob, int, str, Path | None, Path | None]] = []
    idx = 0
    for lbl, job in parsed_jobs:
        for b_idx, body in enumerate(job.diagrams):
            idx += 1
            dest = numbered_out_path(out_path, idx, total) if out_path is not None else None
            vec_dest = dest if (dest is not None and is_vector) else None
            wtasks.append((lbl, b_idx == 0, job, b_idx, body, dest, vec_dest))

    def _run(wt: tuple[str, bool, TikzJob, int, str, Path | None, Path | None]) -> tuple[RenderedGlyph | None, str]:
        _, _, wj, bi, bd, dst, vdst = wt
        return compile_tikz_diagram(
            bd, wj.preamble_for(bi), dpi, fg, wj.border, theme, fmt_path,
            adapt_dark=adapt_dark, map_white=map_white, page_bg=page_bg,
            no_cache=no_cache, need_glyph=is_kitty or (dst is not None and not is_vector),
            vector_out=vdst, fallback_preamble=wj.preamble, warm_addon_fmt=True,
            base_packages=base_packages,
        )

    if len(wtasks) <= 1:
        wres = [_run(wt) for wt in wtasks]
    else:
        with new_pool(compile_workers(len(wtasks))) as pool:
            wres = list(pool.map(_run, wtasks))

    new_glyphs: list[tuple[str, bool, RenderedGlyph]] = []
    for (lbl, is_first, _, _, _, dest, _), (g, cerr) in zip(wtasks, wres):
        if cerr:
            return [], f"{lbl}: {cerr}"
        if g is not None:
            if dest is not None and not is_vector:
                try:
                    atomic_write_bytes(dest, render_export_png(g, bg_hex=bg, card=card, theme=theme, weight=weight))
                except OSError as exc:
                    return [], f"failed to write {dest}: {exc}"
            new_glyphs.append((lbl, is_first, g))
    return new_glyphs, None


def run_tikz_watch(
    prog: str,
    inputs: Sequence[str],
    preamble_path: Path | None,
    theme: dict[str, str],
    base_preamble: str,
    *,
    cli_libs: Sequence[str],
    fg_arg: str | None,
    bg_arg: str | None,
    light: bool,
    raw_colors: bool,
    border_override: float | None,
    scale: float,
    dpi_arg: int | None,
    indent: int,
    center: bool,
    out_path: Path | None,
    card: bool,
    force_kitty: bool,
    no_cache: bool,
    rebuild_fmt: bool,
    font_preamble: str = "",
    base_packages: str = BASE_PACKAGES,
    replaces_amssymb: bool = False,
    weight: float = 1.0,
) -> int:
    if not inputs:
        sys.stderr.write(f"{prog}: --watch requires at least one file path\n")
        return 2
    watch_paths = [Path(a) for a in inputs if a != "-"]
    if not watch_paths:
        sys.stderr.write(f"{prog}: --watch cannot watch stdin\n")
        return 2
    for p in watch_paths:
        if not p.is_file():
            sys.stderr.write(f"{prog}: {p}: No such file\n")
            return 1

    tm0 = get_term_metrics(force_kitty)
    if not tm0.is_kitty and out_path is None:
        sys.stderr.write(f"{prog}: Kitty graphics protocol not detected (use --force or -o FILE)\n")
        return 1

    resized = [False]
    prev_handler = signal.signal(signal.SIGWINCH, lambda _s, _f: resized.__setitem__(0, True))
    acc, dim, red, rst = ansi_fg(theme["ACCENT"]), ansi_fg(theme["FG_DARK"]), ansi_fg("#e68183"), "\x1b[0m"
    fmt_path: Path | None = None if replaces_amssymb else ensure_rich_format(rebuild=rebuild_fmt)
    is_vector = is_vector_path(out_path)
    label_names = ", ".join(p.name for p in watch_paths)
    tracked = (*watch_paths, USER_PREAMBLE, *([preamble_path] if preamble_path is not None else ()))

    last_snap: tuple[tuple[str, int, int], ...] | None = None
    last_contents: str | None = None
    last_dpi: int | None = None
    last_glyphs: list[tuple[str, bool, RenderedGlyph]] = []
    last_err: str | None = None
    last_ms = 0
    last_ts = ""

    def _active_fmt() -> Path | None:
        nonlocal fmt_path
        if replaces_amssymb:
            return None
        if fmt_path is not None and not fmt_path.is_file():
            fmt_path = ensure_rich_format(rebuild=False)
        return fmt_path

    def _draw_screen(tm: TermMetrics, bg: str | None) -> None:
        if not tm.is_kitty:
            return
        sys.stdout.write("\x1b_Ga=d,d=A,q=2\x1b\\\x1b[2J\x1b[H")
        if last_err is not None:
            sys.stdout.write(f"{red}error:{rst}\n{last_err}\n")
        else:
            reserve = 4 if len(watch_paths) > 1 else 3
            for lbl, is_first, g in last_glyphs:
                if is_first and len(watch_paths) > 1:
                    sys.stdout.write(f"{' ' * indent}{dim}{lbl}{rst}\n")
                emit_tikz_glyph(g, tm, bg, indent, center, reserve_rows=reserve, weight=weight)
        status = f"{red}failed{rst}" if last_err else f"{dim}{last_ms}ms{rst}"
        out_note = f" · → {out_path.name}" if (out_path and not last_err) else ""
        sys.stdout.write(
            f"\n{acc}tikz{rst} {dim}· {label_names} · {last_ts} · {rst}{status}"
            f"{dim}{out_note} · watching (Ctrl+C to quit){rst}"
        )
        sys.stdout.flush()

    if tm0.is_kitty:
        sys.stdout.write("\x1b[?25l")
        sys.stdout.flush()

    try:
        while True:
            snap = _snapshot_paths(tracked)
            did_resize = resized[0]
            if snap != last_snap or did_resize:
                # Clear flag before compiling so SIGWINCH arriving mid-compile triggers a fresh pass.
                resized[0] = False
                tm = get_term_metrics(force_kitty)
                if dpi_arg is not None:
                    dpi = dpi_arg
                elif not tm.is_kitty and out_path is not None:
                    dpi = 300
                else:
                    dpi = auto_dpi(tm.ch, scale)
                fg, bg, adapt_dark, map_white, page_bg = resolve_tikz_colors(
                    theme, fg_arg, bg_arg, light, raw_colors,
                    for_display=tm.is_kitty, card=card,
                )
                dpi_changed = last_dpi is not None and dpi != last_dpi
                if snap != last_snap or dpi_changed:
                    if snap != last_snap and any(m == -1 for p_str, m, _ in snap if Path(p_str) in watch_paths):
                        time.sleep(0.08)
                        snap = _snapshot_paths(tracked)
                    try:
                        raws = [(p.name, p.read_text(encoding="utf-8", errors="replace")) for p in watch_paths]
                        cur_pre = load_preamble_files(preamble_path, font_preamble=font_preamble)
                        if not cur_pre and base_preamble:
                            cur_pre = base_preamble
                    except OSError:
                        time.sleep(0.1)
                        continue
                    last_snap = snap
                    combined = "\x00".join(f"{n}:{r}" for n, r in raws) + "\x00" + cur_pre
                    if combined != last_contents or dpi_changed or did_resize:
                        last_contents = combined
                        last_dpi = dpi
                        t0 = time.monotonic()
                        new_glyphs, err_msg = _compile_watch_jobs(
                            raws, cli_libs=cli_libs, cur_pre=cur_pre, border_override=border_override,
                            out_path=out_path, is_vector=is_vector, dpi=dpi, fg=fg, bg=bg, card=card,
                            theme=theme, fmt_path=_active_fmt(), adapt_dark=adapt_dark, map_white=map_white,
                            page_bg=page_bg, no_cache=no_cache, is_kitty=tm.is_kitty,
                            base_packages=base_packages, weight=weight,
                        )
                        last_ms = round((time.monotonic() - t0) * 1000)
                        last_ts = datetime.now().strftime("%H:%M:%S")
                        last_err = err_msg
                        if err_msg is None:
                            last_glyphs = new_glyphs
                        if not tm.is_kitty:
                            if last_err:
                                sys.stderr.write(f"[{last_ts}] {last_err}\n")
                            elif out_path is not None:
                                sys.stderr.write(f"[{last_ts}] Saved {out_path} ({last_ms}ms)\n")
                            sys.stderr.flush()
                        else:
                            _draw_screen(tm, bg)
                else:
                    _draw_screen(tm, bg)
            time.sleep(0.2)
    except KeyboardInterrupt:
        if tm0.is_kitty:
            sys.stdout.write("\n")
        return 0
    finally:
        signal.signal(signal.SIGWINCH, prev_handler)
        if tm0.is_kitty:
            sys.stdout.write("\x1b[?25h")
            sys.stdout.flush()
