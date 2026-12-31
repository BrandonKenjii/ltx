"""One-shot TikZ CLI runner (`tikz`)."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from ltx_tikz.compiler import compile_tikz_diagram, resolve_tikz_colors, tikz_cache_key
from ltx_tikz.constants import BASE_PACKAGES
from ltx_tikz.layout import layout_display_glyph, render_export_png
from ltx_tikz.parser import TikzJob, parse_tikz_source
from ltx_tikz.pdf_compile import ensure_rich_format, load_cache_entry
from ltx_tikz.render_client import RenderedGlyph
from ltx_tikz.terminal import TermMetrics, copy_png_to_clipboard, kitty_image_seq
from ltx_tikz.theme import ansi_fg
from ltx_tikz.util import atomic_write_bytes, auto_dpi, compile_workers, is_vector_path, new_pool


@dataclass(frozen=True)
class _TikzTask:
    label: str
    is_first: bool
    job: TikzJob
    b_idx: int
    body: str
    dest: Path | None
    vec_dest: Path | None
    need_glyph: bool


def looks_like_tikz_file(arg: str) -> bool:
    if arg == "-":
        return True
    p = Path(arg)
    if p.is_file():
        return True
    return "\\" not in arg and p.suffix.lower() in (".tikz", ".tex", ".pgf")


def numbered_out_path(base: Path, idx: int, total: int) -> Path:
    if total <= 1:
        return base
    return base.with_name(f"{base.stem}-{idx}{base.suffix}")


def emit_tikz_glyph(
    glyph: RenderedGlyph,
    tm: TermMetrics,
    bg_hex: str | None,
    indent: int,
    center: bool,
    reserve_rows: int = 3,
    weight: float = 1.0,
) -> None:
    pad = (14, 10) if bg_hex else (6, 6)
    png, ic, ir = layout_display_glyph(
        glyph, tm, bg_hex=bg_hex, indent=0 if center else indent, pad=pad, reserve_rows=reserve_rows, weight=weight
    )
    pad_cols = max(0, (tm.cols - ic) // 2) if center else indent
    sys.stdout.write(f"{kitty_image_seq(png, ic, ir, pad_cols=pad_cols)}\n")
    sys.stdout.flush()


def _load_sources(prog: str, inputs: Sequence[str], export_mode: bool, tm: TermMetrics) -> list[tuple[str, str]] | None:
    in_list = list(inputs)
    all_files = bool(in_list) and in_list != ["-"] and all(looks_like_tikz_file(a) for a in in_list)
    if all_files:
        for a in in_list:
            if a != "-" and not Path(a).is_file():
                sys.stderr.write(f"{prog}: {a}: No such file\n")
                return None
    if not export_mode and not tm.is_kitty:
        sys.stderr.write(f"{prog}: Kitty graphics protocol not detected (use -o FILE or -c to export, or --force)\n")
        return None
    if not in_list or in_list == ["-"]:
        return [("stdin", sys.stdin.read())]
    if all_files:
        sources: list[tuple[str, str]] = []
        for a in in_list:
            if a == "-":
                sources.append(("stdin", sys.stdin.read()))
            else:
                try:
                    sources.append((a, Path(a).read_text(encoding="utf-8", errors="replace")))
                except OSError as exc:
                    sys.stderr.write(f"{prog}: {a}: {exc}\n")
                    return None
        return sources
    return [("snippet", " ".join(in_list))]


def _compile_tasks(
    tasks: list[_TikzTask],
    *,
    dpi: int,
    fg: str,
    theme: dict[str, str],
    fmt_path: Path | None,
    adapt_dark: bool,
    map_white: bool,
    page_bg: str | None,
    no_cache: bool,
    base_packages: str,
) -> list[tuple[RenderedGlyph | None, str]]:
    def _run_one(t: _TikzTask) -> tuple[RenderedGlyph | None, str]:
        return compile_tikz_diagram(
            t.body, t.job.preamble_for(t.b_idx), dpi, fg, t.job.border, theme, fmt_path,
            adapt_dark=adapt_dark, map_white=map_white, page_bg=page_bg,
            no_cache=no_cache, need_glyph=t.need_glyph, vector_out=t.vec_dest,
            fallback_preamble=t.job.preamble, base_packages=base_packages,
        )

    compiled: list[tuple[RenderedGlyph | None, str] | None] = [None] * len(tasks)
    missing_idx: list[int] = []
    if not no_cache:
        for ti, t in enumerate(tasks):
            if t.need_glyph and t.vec_dest is None:
                k = tikz_cache_key(
                    t.body, t.job.preamble_for(t.b_idx), dpi, fg, t.job.border,
                    theme, adapt_dark, map_white, page_bg, base_packages,
                )
                hit = load_cache_entry(k)
                if hit is not None:
                    compiled[ti] = (hit, "")
                    continue
            missing_idx.append(ti)
    else:
        missing_idx = list(range(len(tasks)))

    if len(missing_idx) == 1:
        ti = missing_idx[0]
        compiled[ti] = _run_one(tasks[ti])
    elif len(missing_idx) > 1:
        with new_pool(compile_workers(len(missing_idx))) as pool:
            for ti, res in zip(missing_idx, pool.map(lambda i: _run_one(tasks[i]), missing_idx)):
                compiled[ti] = res

    return [res for res in compiled if res is not None]


def run_tikz(
    prog: str,
    inputs: Sequence[str],
    theme: dict[str, str],
    base_preamble: str,
    tm: TermMetrics,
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
    copy: bool,
    card: bool,
    no_cache: bool,
    rebuild_fmt: bool,
    base_packages: str = BASE_PACKAGES,
    replaces_amssymb: bool = False,
    weight: float = 1.0,
) -> int:
    export_mode = bool(out_path or copy)
    sources = _load_sources(prog, inputs, export_mode, tm)
    if sources is None:
        return 1

    parsed: list[tuple[str, TikzJob]] = []
    for label, raw in sources:
        job, err = parse_tikz_source(raw, cli_libs=cli_libs, base_preamble=base_preamble, border_override=border_override)
        if err or job is None:
            sys.stderr.write(f"{prog}: {label}: {err}\n")
            return 1
        parsed.append((label, job))

    total_diagrams = sum(len(job.diagrams) for _, job in parsed)
    fmt_path = None if replaces_amssymb else ensure_rich_format(rebuild=rebuild_fmt)
    is_vector = is_vector_path(out_path)
    dpi = dpi_arg if dpi_arg else (300 if export_mode else auto_dpi(tm.ch, scale))
    fg, bg, adapt_dark, map_white, page_bg = resolve_tikz_colors(
        theme, fg_arg, bg_arg, light, raw_colors, for_display=out_path is None, card=card,
    )

    tasks: list[_TikzTask] = []
    idx = 0
    for label, job in parsed:
        for b_idx, body in enumerate(job.diagrams):
            idx += 1
            dest = numbered_out_path(out_path, idx, total_diagrams) if out_path is not None else None
            vec_dest = dest if (dest is not None and is_vector) else None
            need_glyph = (not export_mode) or copy or (dest is not None and not is_vector)
            tasks.append(_TikzTask(label, b_idx == 0, job, b_idx, body, dest, vec_dest, need_glyph))

    compiled = _compile_tasks(
        tasks, dpi=dpi, fg=fg, theme=theme, fmt_path=fmt_path,
        adapt_dark=adapt_dark, map_white=map_white, page_bg=page_bg,
        no_cache=no_cache, base_packages=base_packages,
    )

    dim = ansi_fg(theme["FG_DARK"])
    rst = "\x1b[0m"
    had_err = False
    for t, (glyph, err) in zip(tasks, compiled):
        if t.is_first and not export_mode and len(parsed) > 1:
            sys.stdout.write(f"{' ' * indent}{dim}{t.label}{rst}\n")
        if err:
            sys.stderr.write(f"{prog}: {t.label}: {err}\n")
            had_err = True
            continue
        if t.vec_dest is not None and not copy:
            sys.stderr.write(f"Saved {t.vec_dest}\n")

        exported_png: bytes | None = None
        if t.dest is not None and not is_vector and glyph is not None:
            exported_png = render_export_png(glyph, bg_hex=bg, card=card, theme=theme, weight=weight)
            try:
                atomic_write_bytes(t.dest, exported_png)
            except OSError as exc:
                sys.stderr.write(f"{prog}: failed to write {t.dest}: {exc}\n")
                had_err = True
                continue
            if not copy:
                sys.stderr.write(f"Saved {t.dest}\n")

        if copy and glyph is not None:
            png_bytes = exported_png if exported_png is not None else render_export_png(glyph, bg_hex=bg, card=card, theme=theme, weight=weight)
            if copy_png_to_clipboard(png_bytes):
                sys.stderr.write("Copied PNG to clipboard\n")
            else:
                sys.stderr.write(f"{prog}: wl-copy/xclip failed\n")
                had_err = True
            if t.vec_dest is not None:
                sys.stderr.write(f"Saved {t.vec_dest}\n")

        if out_path is None and tm.is_kitty and glyph is not None:
            emit_tikz_glyph(glyph, tm, bg, indent, center, weight=weight)

    return 1 if had_err else 0
