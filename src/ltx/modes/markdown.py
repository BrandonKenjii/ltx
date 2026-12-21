"""Markdown viewer mode using `glow` with inline and display LaTeX (`texmd` / `ltx -m`)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from ltx.modes.filter import _term_font_args, render_text_chunk
from ltx.render.composite import (
    DisplayRow,
    DocumentScene,
    InlineGlyph,
    InlineRow,
    VisualRow,
    copy_scene_to_clipboard,
)
from ltx.render.engine import LatexRenderer
from ltx.render.layout import layout_display_glyph, layout_inline_glyph, measure_glyph_cells
from ltx.render.types import RenderSpec, RenderedGlyph, spec_key
from ltx.scanner import MathSpan, scan_math
from ltx.terminal import TermMetrics, kitty_image_seq, strip_ansi_with_map
from ltx.theme import load_theme
from ltx.util import is_diagram_expr

_SGR_NOBG_CODE = r"(?:0|1|2|22|3[0-9]|9[0-7]|38;5;\d+|38;2;\d+;\d+;\d+)"
_TRAILING_ANSI_SPACE_RE = re.compile(
    rf"(?:\x1b\[(?:{_SGR_NOBG_CODE}(?:;{_SGR_NOBG_CODE})*)?m|[ \t])+$"
)
_ANSI_BG_SET_RE = re.compile(r"(?:^|;)(?:4[0-7]|48;|10[0-7])")
_ANSI_BG_CLR_RE = re.compile(r"(?:^|;)(?:0|49)(?:;|$)")


@dataclass(frozen=True)
class _TokenRep:
    seq: str
    is_display: bool
    cols: int
    rows: int
    glyph: RenderedGlyph
    weight: float
    raw_text: str


def _has_open_bg(text: str) -> bool:
    bg_on = False
    for m in re.finditer(r"\x1b\[([0-9;]*)m", text):
        p = m.group(1)
        if not p:
            bg_on = False
        elif _ANSI_BG_SET_RE.search(p):
            bg_on = True
        elif _ANSI_BG_CLR_RE.search(p):
            bg_on = False
    return bg_on


def _strip_glow_padding(line: str) -> str:
    # Strip trailing glow fg-only spacer cells (`\x1b[38;5;252m \x1b[m`) without
    # eating spaces inside an active background span (e.g. heading badges).
    m = _TRAILING_ANSI_SPACE_RE.search(line)
    if not m:
        return line
    head = line[: m.start()]
    tail = m.group(0)
    if _has_open_bg(head):
        rst_m = re.search(r"\x1b\[(?:0*)m", tail)
        if not rst_m:
            return line
        after = tail[rst_m.end() :]
        if not after:
            return line
        return head + tail[: rst_m.end()]
    return head + ("\x1b[0m" if "\x1b[" in tail and head else "")


def _run_glow(glow: str, text: str, tm: TermMetrics, width: int | None) -> str:
    env = os.environ.copy()
    env["CLICOLOR_FORCE"] = "1"
    w = width or max(40, min(110, tm.cols - 2))
    res = subprocess.run([glow, "-s", "dark", "-w", str(w), "-"], input=text, text=True, capture_output=True, env=env)
    return res.stdout if res.returncode == 0 else text


def _mask_math_spans(
    text: str,
    spans: list[MathSpan],
    renderer: LatexRenderer,
    tm: TermMetrics,
    inline_dpi: int,
    display_dpi: int,
    bg_hex: str | None,
    indent: int,
    center: bool,
) -> tuple[str, dict[str, _TokenRep]]:
    specs = [
        RenderSpec(
            expr=sp.expr,
            display=sp.display,
            is_env=sp.is_env,
            dpi=display_dpi if sp.display else inline_dpi,
            fg=renderer.fg,
            preamble_hash=renderer.preamble_hash,
        )
        for sp in spans
    ]
    glyphs, _ = renderer.render_batch(specs)

    replacements: dict[str, _TokenRep] = {}
    masked: list[str] = []
    cur = 0
    for idx, (sp, spec) in enumerate(zip(spans, specs)):
        masked.append(text[cur : sp.start])
        raw_span = text[sp.start : sp.end]
        glyph = glyphs.get(spec_key(spec))
        if glyph is None:
            masked.append(raw_span)
            cur = sp.end
            continue
        eff_w = 1.0 if is_diagram_expr(sp.expr, sp.is_env) else renderer.weight
        if sp.display:
            token = f"LTXDP{idx}Z"
            if tm.is_kitty:
                png, ic, ir = layout_display_glyph(glyph, tm, bg_hex=bg_hex, indent=0 if center else indent, weight=eff_w)
                seq = kitty_image_seq(png, ic, ir)
            else:
                ic, ir, _ = measure_glyph_cells(glyph, tm, display=True, indent=indent, center=center)
                seq = raw_span
            replacements[token] = _TokenRep(seq, True, ic, ir, glyph, eff_w, raw_span)
            masked.append(f"\n\n{token}\n\n")
        else:
            if tm.is_kitty:
                png, ic, ir, promoted = layout_inline_glyph(
                    glyph, tm, bg_hex=bg_hex, baseline_ratio=renderer.baseline_ratio, weight=eff_w,
                )
                seq = kitty_image_seq(png, ic, ir)
            else:
                ic, ir, promoted = measure_glyph_cells(glyph, tm, display=False, indent=indent, center=center)
                seq = raw_span
            if promoted:
                token = f"LTXDP{idx}Z"
                replacements[token] = _TokenRep(seq, True, ic, ir, glyph, eff_w, raw_span)
                masked.append(f"\n\n{token}\n\n")
            else:
                base = f"LTXIN{idx}"
                token = f"{base}{'Q' * max(1, ic - len(base) - 1)}Z"
                replacements[token] = _TokenRep(seq, False, ic, ir, glyph, eff_w, raw_span)
                masked.append(token)
        cur = sp.end
    masked.append(text[cur:])
    return "".join(masked), replacements


def _styled_to_rows(
    styled: str,
    replacements: dict[str, _TokenRep],
    bg_hex: str | None,
    indent: int,
    center: bool,
) -> list[VisualRow]:
    if not replacements:
        return [InlineRow([_strip_glow_padding(ln)]) for ln in styled.splitlines()]
    tok_re = re.compile("|".join(re.escape(k) for k in replacements))
    rows: list[VisualRow] = []
    for line in styled.splitlines():
        clean_line = _strip_glow_padding(line)
        stripped_plain = strip_ansi_with_map(clean_line)[0].strip()
        if stripped_plain in replacements and replacements[stripped_plain].is_display:
            rep = replacements[stripped_plain]
            rows.append(DisplayRow(
                glyph=rep.glyph, weight=rep.weight, bg_hex=bg_hex,
                indent=indent, center=center, cols=rep.cols, rows=rep.rows, raw_text=rep.raw_text,
            ))
            continue
        row = InlineRow()
        pos = 0
        for m in tok_re.finditer(clean_line):
            if m.start() > pos:
                row.items.append(clean_line[pos : m.start()])
            rep = replacements[m.group(0)]
            row.items.append(InlineGlyph(
                glyph=rep.glyph, weight=rep.weight, bg_hex=bg_hex, cols=rep.cols, raw_text=rep.raw_text,
            ))
            pos = m.end()
        if pos < len(clean_line):
            row.items.append(clean_line[pos:])
        rows.append(row)
    return rows


def render_markdown(
    text: str,
    renderer: LatexRenderer,
    tm: TermMetrics,
    inline_dpi: int,
    display_dpi: int,
    bg_hex: str | None = None,
    indent: int = 2,
    center: bool = False,
    width: int | None = None,
    collector: list[VisualRow] | None = None,
) -> str:
    glow = shutil.which("glow")
    if not glow or (not tm.is_kitty and collector is None):
        rendered, _, _ = render_text_chunk(
            text, renderer, tm, inline_dpi, display_dpi, bg_hex, indent, center, collector=collector,
        )
        return rendered

    spans = scan_math(text)
    if not spans:
        styled = _run_glow(glow, text, tm, width)
        if collector is not None:
            collector.extend(_styled_to_rows(styled, {}, bg_hex, indent, center))
        return styled

    masked_text, replacements = _mask_math_spans(
        text, spans, renderer, tm, inline_dpi, display_dpi, bg_hex, indent, center
    )
    styled = _run_glow(glow, masked_text, tm, width)
    if not replacements:
        if collector is not None:
            collector.extend(_styled_to_rows(styled, {}, bg_hex, indent, center))
        return styled

    if collector is not None:
        collector.extend(_styled_to_rows(styled, replacements, bg_hex, indent, center))

    tok_re = re.compile("|".join(re.escape(k) for k in replacements))
    out_lines: list[str] = []
    for line in styled.splitlines():
        clean_line = _strip_glow_padding(line)
        stripped_plain = strip_ansi_with_map(clean_line)[0].strip()
        if stripped_plain in replacements and replacements[stripped_plain].is_display:
            rep = replacements[stripped_plain]
            if tm.is_kitty:
                pad_cols = max(0, (tm.cols - rep.cols) // 2) if center else indent
                out_lines.append(f"{' ' * pad_cols}{rep.seq}")
            else:
                out_lines.append(rep.seq)
        else:
            out_lines.append(tok_re.sub(lambda m: replacements[m.group(0)].seq, clean_line))
    return "\n".join(out_lines) + "\n"


def run_markdown(
    prog: str,
    inputs: Sequence[str],
    renderer: LatexRenderer,
    tm: TermMetrics,
    inline_dpi: int,
    display_dpi: int,
    bg_hex: str | None,
    indent: int,
    center: bool,
    width: int | None,
    *,
    copy: bool = False,
    card: bool = False,
    theme: dict[str, str] | None = None,
) -> int:
    if inputs and list(inputs) != ["-"]:
        chunks: list[str] = []
        for fp in inputs:
            pth = Path(fp)
            if not pth.is_file():
                sys.stderr.write(f"{prog}: {fp}: No such file\n")
                return 1
            chunks.append(pth.read_text(encoding="utf-8", errors="replace"))
        content = "\n".join(chunks)
    else:
        content = sys.stdin.read()

    scene = DocumentScene()
    rendered = render_markdown(
        content, renderer, tm, inline_dpi, display_dpi, bg_hex, indent, center, width,
        collector=scene.items if copy else None,
    )
    sys.stdout.write(rendered)
    sys.stdout.flush()

    if copy:
        pal = theme if theme is not None else load_theme()
        font_path, cell_pct = _term_font_args(renderer)
        ok, msg = copy_scene_to_clipboard(
            scene, tm, pal, fg=renderer.fg, bg_hex=bg_hex, card=card,
            baseline_ratio=renderer.baseline_ratio,
            term_font_path=font_path, cell_height_pct=cell_pct,
        )
        if ok:
            sys.stderr.write(f"{msg}\n")
        else:
            sys.stderr.write(f"{prog}: {msg}\n")
            return 1
    return 0
