"""Markdown viewer mode using `glow` with inline and display LaTeX (`texmd` / `ltx -m`)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from ltx.modes.filter import render_text_chunk
from ltx.render.engine import LatexRenderer
from ltx.render.layout import layout_display_glyph, layout_inline_glyph
from ltx.render.types import RenderSpec, spec_key
from ltx.scanner import MathSpan, scan_math
from ltx.terminal import TermMetrics, kitty_image_seq, strip_ansi_with_map
from ltx.util import is_diagram_expr

_TRAILING_ANSI_SPACE_RE = re.compile(r"(?:\x1b\[(?:[0-9;]*3[0-9][0-9;]*|38;[^m]*|0*)m|[ \t])+$")
_ANSI_BG_RE = re.compile(r"\x1b\[[0-9;]*4[0-9]")


def _strip_glow_padding(line: str) -> str:
    m = _TRAILING_ANSI_SPACE_RE.search(line)
    if not m:
        return line
    head = line[: m.start()]
    tail = m.group(0)
    if _ANSI_BG_RE.search(tail):
        return line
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
) -> tuple[str, dict[str, tuple[str, bool, int]]]:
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

    replacements: dict[str, tuple[str, bool, int]] = {}
    masked: list[str] = []
    cur = 0
    for idx, (sp, spec) in enumerate(zip(spans, specs)):
        masked.append(text[cur : sp.start])
        glyph = glyphs.get(spec_key(spec))
        if glyph is None:
            masked.append(text[sp.start : sp.end])
            cur = sp.end
            continue
        eff_w = 1.0 if is_diagram_expr(sp.expr, sp.is_env) else renderer.weight
        if sp.display:
            token = f"LTXDP{idx}Z"
            png, ic, ir = layout_display_glyph(glyph, tm, bg_hex=bg_hex, indent=0 if center else indent, weight=eff_w)
            replacements[token] = (kitty_image_seq(png, ic, ir), True, ic)
            masked.append(f"\n\n{token}\n\n")
        else:
            png, ic, ir, promoted = layout_inline_glyph(
                glyph, tm, bg_hex=bg_hex, baseline_ratio=renderer.baseline_ratio, weight=eff_w,
            )
            if promoted:
                token = f"LTXDP{idx}Z"
                replacements[token] = (kitty_image_seq(png, ic, ir), True, ic)
                masked.append(f"\n\n{token}\n\n")
            else:
                base = f"LTXIN{idx}"
                token = f"{base}{'Q' * max(1, ic - len(base) - 1)}Z"
                replacements[token] = (kitty_image_seq(png, ic, ir), False, ic)
                masked.append(token)
        cur = sp.end
    masked.append(text[cur:])
    return "".join(masked), replacements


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
) -> str:
    glow = shutil.which("glow")
    if not glow or not tm.is_kitty:
        rendered, _, _ = render_text_chunk(text, renderer, tm, inline_dpi, display_dpi, bg_hex, indent, center)
        return rendered

    spans = scan_math(text)
    if not spans:
        return _run_glow(glow, text, tm, width)

    masked_text, replacements = _mask_math_spans(
        text, spans, renderer, tm, inline_dpi, display_dpi, bg_hex, indent, center
    )
    styled = _run_glow(glow, masked_text, tm, width)
    if not replacements:
        return styled

    tok_re = re.compile("|".join(re.escape(k) for k in replacements))
    out_lines: list[str] = []
    for line in styled.splitlines():
        clean_line = _strip_glow_padding(line)
        stripped_plain = strip_ansi_with_map(clean_line)[0].strip()
        if stripped_plain in replacements and replacements[stripped_plain][1]:
            seq, _, ic = replacements[stripped_plain]
            pad_cols = max(0, (tm.cols - ic) // 2) if center else indent
            out_lines.append(f"{' ' * pad_cols}{seq}")
        else:
            out_lines.append(tok_re.sub(lambda m: replacements[m.group(0)][0], clean_line))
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
    sys.stdout.write(render_markdown(content, renderer, tm, inline_dpi, display_dpi, bg_hex, indent, center, width))
    sys.stdout.flush()
    return 0
