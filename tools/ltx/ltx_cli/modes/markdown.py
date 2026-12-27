"""Markdown viewer mode using `glow` (with built-in ANSI fallback) + inline LaTeX & TikZ (`texmd` / `ltx -m`)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from ltx_cli.composite import (
    DisplayRow,
    DocumentScene,
    InlineGlyph,
    InlineRow,
    VisualRow,
    copy_scene_to_clipboard,
)
from ltx_cli.images import ImageSpan, load_image_glyph, scan_images
from ltx_cli.layout import layout_display_glyph, layout_inline_glyph, measure_glyph_cells
from ltx_cli.md_ansi import render_markdown_ansi
from ltx_cli.modes.filter import _term_font_args, render_text_chunk
from ltx_cli.render_client import RemoteRenderer, RenderedGlyph, RenderSpec, spec_key
from ltx_cli.scanner import (
    FencedDiagramSpan,
    MathSpan,
    _find_fence_close,
    _find_fence_open,
    is_diagram_expr,
    scan_fenced_diagrams,
    scan_math,
)
from ltx_cli.terminal import TermMetrics, active_fg_sgr, kitty_image_seq, strip_ansi_with_map
from ltx_cli.theme import ansi_fg, load_theme

_SGR_NOBG_CODE = r"(?:0|1|2|3|4|9|22|23|24|29|3[0-9]|9[0-7]|38;5;\d+|38;2;\d+;\d+;\d+)"
_TRAILING_ANSI_SPACE_RE = re.compile(
    rf"(?:\x1b\[(?:{_SGR_NOBG_CODE}(?:;{_SGR_NOBG_CODE})*)?m|[ \t])+$"
)
_ANSI_BG_SET_RE = re.compile(r"(?:^|;)(?:4[0-7]|48;|10[0-7])")
_ANSI_BG_CLR_RE = re.compile(r"(?:^|;)(?:0|49)(?:;|$)")
_LEADING_HR_RE = re.compile(r"^([ \t]*)---+[ \t]*(\r?\n|$)")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{1,}:?(?:\s*\|\s*:?-{1,}:?)*\s*\|?\s*$")
_TOKEN_PREFIX_CANDIDATES: tuple[str, ...] = ("LTX", "QTX", "ZTX", "XTX", "VTX", "KTX")
_PUA_TOK_BASE = 0x100000
_PUA_TOK_FILL = "\U0010DFF0"
_PUA_TOK_END = 0x10DFF0
_PUA_TOK_MAX_IDX = _PUA_TOK_END - _PUA_TOK_BASE - 1


@dataclass(frozen=True)
class _TokenRep:
    seq: str
    is_display: bool
    cols: int
    rows: int
    glyph: RenderedGlyph | None
    weight: float
    raw_text: str
    png: bytes | None = None
    spec: RenderSpec | None = None
    tikz_code: str | None = None
    tikz_dpi: int | None = None
    tikz_page: int = 0


def _pick_token_prefix(text: str) -> str:
    for cand in _TOKEN_PREFIX_CANDIDATES:
        if cand not in text:
            return cand
    i = 0
    while True:
        cand = f"LTX{i}X"
        if cand not in text:
            return cand
        i += 1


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


def _clean_styled_lines(styled: str) -> list[str]:
    return [_strip_glow_padding(ln) for ln in styled.splitlines()]


def _guard_leading_frontmatter(text: str) -> str:
    """Prevent `glow`/goldmark from swallowing a leading `---` rule as YAML frontmatter."""
    m = _LEADING_HR_RE.match(text)
    if not m:
        return text
    return f"{m.group(1)}***{m.group(2)}{text[m.end():]}"


def _resolve_wrap_width(tm: TermMetrics, width: int | None) -> int:
    return width or max(40, min(110, tm.cols - 2))


def _run_glow(
    glow: str,
    text: str,
    tm: TermMetrics,
    width: int | None,
    *,
    is_light: bool = False,
) -> str | None:
    env = os.environ.copy()
    env.pop("NO_COLOR", None)
    env["CLICOLOR_FORCE"] = "1"
    env["GLOW_IMAGE_PROTOCOL"] = "none"
    w = _resolve_wrap_width(tm, width)
    style = "light" if is_light else "dark"
    safe_text = _guard_leading_frontmatter(text.replace("\r\n", "\n").replace("\r", "\n"))
    try:
        res = subprocess.run(
            [glow, "-s", style, "-w", str(w), "-"],
            input=safe_text,
            text=True,
            capture_output=True,
            env=env,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if res.returncode != 0 or not res.stdout:
        return None
    return res.stdout


def _style_markdown_text(
    text: str,
    tm: TermMetrics,
    width: int | None,
    *,
    theme: dict[str, str] | None = None,
    is_light: bool = False,
) -> str:
    """Style Markdown via `glow`, falling back to built-in ANSI Markdown rendering."""
    glow = shutil.which("glow")
    if glow:
        styled = _run_glow(glow, text, tm, width, is_light=is_light)
        if styled is not None:
            return styled
    w = _resolve_wrap_width(tm, width)
    return render_markdown_ansi(text, width=w, theme=theme, is_light=is_light)


def _find_table_ranges(text: str) -> list[tuple[int, int, int]]:
    """Return `(start, end, ncols)` ranges for GFM tables outside fenced code blocks."""
    ranges: list[tuple[int, int, int]] = []
    n = len(text)
    pos = 0
    lines: list[tuple[int, int, str]] = []
    while pos < n:
        fence = _find_fence_open(text, pos)
        if fence is not None:
            fc, count, body_start = fence
            pos = _find_fence_close(text, body_start, fc, count)
            lines.append((-1, -1, ""))
            continue
        nl = text.find("\n", pos)
        end = n if nl == -1 else nl
        lines.append((pos, end, text[pos:end]))
        pos = n if nl == -1 else nl + 1

    i = 0
    total = len(lines)
    while i < total:
        s, e, ln = lines[i]
        if s >= 0 and "|" in ln and i + 1 < total and lines[i + 1][0] >= 0 and _TABLE_SEP_RE.match(lines[i + 1][2]):
            sep = lines[i + 1][2].strip()
            if sep.startswith("|"):
                sep = sep[1:]
            if sep.endswith("|"):
                sep = sep[:-1]
            ncols = max(1, len(sep.split("|")))
            j = i + 2
            t_end = lines[i + 1][1]
            while j < total and lines[j][0] >= 0 and lines[j][2].strip() and "|" in lines[j][2]:
                t_end = lines[j][1]
                j += 1
            ranges.append((s, t_end, ncols))
            i = j
            continue
        i += 1
    return ranges


def _table_inline_cap(pos: int, table_ranges: Sequence[tuple[int, int, int]], wrap_w: int) -> int | None:
    """If `pos` lies inside a table, return a safe max inline width in cells for that table."""
    for s, e, ncols in table_ranges:
        if s <= pos <= e:
            inner = wrap_w - 4 - 3 * max(0, ncols - 1)
            return max(4, inner // max(1, ncols) - 1)
    return None


def _make_display_token_rep(
    glyph: RenderedGlyph,
    tm: TermMetrics,
    bg_hex: str | None,
    indent: int,
    center: bool,
    weight: float,
    raw_text: str,
    *,
    spec: RenderSpec | None = None,
    tikz_code: str | None = None,
    tikz_dpi: int | None = None,
    tikz_page: int = 0,
) -> _TokenRep:
    png: bytes | None = None
    if tm.is_kitty:
        png, ic, ir = layout_display_glyph(glyph, tm, bg_hex=bg_hex, indent=0 if center else indent, weight=weight)
        seq = raw_text
    else:
        ic, ir, _ = measure_glyph_cells(glyph, tm, display=True, indent=indent, center=center)
        seq = raw_text
    return _TokenRep(
        seq, True, ic, ir, glyph, weight, raw_text,
        png=png, spec=spec, tikz_code=tikz_code, tikz_dpi=tikz_dpi, tikz_page=tikz_page,
    )


def _expand_emphasis_for_display(text: str, start: int, end: int) -> tuple[int, int]:
    """If a display-promoted span is tightly wrapped in `**...**` or `*...*`, absorb those delimiters."""
    for delim in ("***", "___", "**", "__", "*", "_"):
        dlen = len(delim)
        if start >= dlen and end + dlen <= len(text):
            if text[start - dlen : start] == delim and text[end : end + dlen] == delim:
                # Ensure we are not matching part of a longer delimiter run (e.g., `*` inside `**`)
                ch = delim[0]
                if start - dlen > 0 and text[start - dlen - 1] == ch:
                    continue
                if end + dlen < len(text) and text[end + dlen] == ch:
                    continue
                return start - dlen, end + dlen
    return start, end


def _mask_spans(
    text: str,
    math_spans: list[MathSpan],
    img_spans: list[ImageSpan],
    fenced_diagrams: list[FencedDiagramSpan],
    renderer: RemoteRenderer,
    tm: TermMetrics,
    inline_dpi: int,
    display_dpi: int,
    bg_hex: str | None,
    indent: int,
    center: bool,
    wrap_w: int,
    *,
    need_render: bool,
    diag_errors: list[str] | None = None,
    fenced_typst: list[FencedDiagramSpan] = (),  # type: ignore[assignment]
    base_dir: Path | None = None,
) -> tuple[str, dict[str, _TokenRep]]:
    pfx = _pick_token_prefix(text)
    use_pua = not any(_PUA_TOK_BASE <= ord(ch) <= _PUA_TOK_END for ch in text)
    table_ranges = _find_table_ranges(text)
    max_inline_cols = max(12, wrap_w - 8)

    # Partition math spans: regular LaTeX goes to `ltx-render`; diagram envs go to internal `tikz`;
    # Typst math and fenced ```typst blocks go to `typst`.
    regular_math: list[tuple[int, MathSpan, RenderSpec]] = []
    raw_diag_math: list[tuple[int, MathSpan]] = []
    typst_math: list[tuple[int, MathSpan, object]] = []
    typst_fenced: list[tuple[int, FencedDiagramSpan, object]] = []
    if renderer.typst_mode:
        from ltx_cli.typst import TypstSpec, extract_typst_preamble, find_project_preamble, render_typst_batch, typst_spec_key
        import hashlib as _hl

        _typ_pre_str = "\n".join(p for p in (find_project_preamble(base_dir, "preamble.typ"), extract_typst_preamble(text)) if p)
        _typ_pre_hash = _hl.sha256(_typ_pre_str.encode("utf-8")).hexdigest()[:16] if _typ_pre_str else "default"
        for idx, sp in enumerate(math_spans):
            typst_math.append((
                idx,
                sp,
                TypstSpec(
                    expr=sp.expr,
                    display=sp.display,
                    dpi=display_dpi if sp.display else inline_dpi,
                    fg=renderer.fg,
                    is_snippet=False,
                    preamble_hash=_typ_pre_hash,
                ),
            ))
    else:
        for idx, sp in enumerate(math_spans):
            if is_diagram_expr(sp.expr, sp.is_env):
                raw_diag_math.append((idx, sp))
            else:
                regular_math.append((
                    idx,
                    sp,
                    RenderSpec(
                        expr=sp.expr,
                        display=sp.display,
                        is_env=sp.is_env,
                        dpi=display_dpi if sp.display else inline_dpi,
                        fg=renderer.fg,
                        preamble_hash=renderer.preamble_hash,
                    ),
                ))

    if fenced_typst:
        from ltx_cli.typst import TypstSpec, render_typst_batch, typst_spec_key

        for t_idx, diag in enumerate(fenced_typst):
            typst_fenced.append((
                t_idx,
                diag,
                TypstSpec(
                    expr=diag.code,
                    display=True,
                    dpi=display_dpi,
                    fg=renderer.fg,
                    is_snippet=True,
                ),
            ))

    glyphs: dict[str, RenderedGlyph] = {}
    tikz_glyphs: dict[int, list[RenderedGlyph]] = {}
    tikz_errs: dict[int, str] = {}
    typst_glyphs: dict[str, list[RenderedGlyph]] = {}
    typst_errs: dict[str, str] = {}

    if need_render:
        if regular_math:
            glyphs, _ = renderer.render_batch([spec for _, _, spec in regular_math])
        tikz_items: list[tuple[str, int]] = []
        for _, sp in raw_diag_math:
            tikz_items.append((sp.expr, display_dpi))
        for diag in fenced_diagrams:
            tikz_items.append((diag.code, display_dpi))
        if tikz_items:
            tikz_glyphs, tikz_errs = renderer.render_tikz_batch(tikz_items, bg=bg_hex, card=False)
        all_typst = [ts for _, _, ts in typst_math] + [ts for _, _, ts in typst_fenced]
        if all_typst:
            from ltx_cli.typst import extract_typst_preamble, find_project_preamble

            typ_pre_parts = [find_project_preamble(base_dir, "preamble.typ")]
            if renderer.typst_mode:
                typ_pre_parts.append(extract_typst_preamble(text))
            typ_pre = "\n".join(p for p in typ_pre_parts if p)
            typst_glyphs, typst_errs = render_typst_batch(
                all_typst,  # type: ignore[arg-type]
                preamble=typ_pre,
                no_cache=renderer.no_cache,
                base_dir=base_dir,
            )

    replacements: dict[str, _TokenRep] = {}
    edits: list[tuple[int, int, int, str]] = []  # (start, end, seq_order, replacement_text)
    order = 0

    def _make_inline_token(idx: int, ic: int, *, width_cap: int = max_inline_cols) -> str:
        eff_ic = max(1, min(ic, width_cap))
        if use_pua and idx <= _PUA_TOK_MAX_IDX:
            return chr(_PUA_TOK_BASE + idx) + (_PUA_TOK_FILL * (eff_ic - 1))
        base = f"{pfx}I{idx}"
        pad = max(0, eff_ic - len(base) - 1)
        return f"{base}{'Q' * pad}Z"

    # 1. Regular LaTeX math spans
    for idx, sp, spec in regular_math:
        raw_span = text[sp.start : sp.end]
        tbl_cap = _table_inline_cap(sp.start, table_ranges, wrap_w)
        if not need_render:
            if sp.display and tbl_cap is None:
                token = f"{pfx}DP{idx}Z"
                replacements[token] = _TokenRep(raw_span, True, len(raw_span), 1, None, 1.0, raw_span)
                edits.append((sp.start, sp.end, order, f"\n\n{token}\n\n"))
            else:
                cap = tbl_cap if tbl_cap is not None else max_inline_cols
                token = _make_inline_token(idx, max(1, len(raw_span)), width_cap=cap)
                replacements[token] = _TokenRep(raw_span, False, max(1, len(raw_span)), 1, None, 1.0, raw_span)
                edits.append((sp.start, sp.end, order, token))
            order += 1
            continue

        glyph = glyphs.get(spec_key(spec))
        if glyph is None:
            continue
        eff_w = renderer.weight
        if sp.display and tbl_cap is None:
            token = f"{pfx}DP{idx}Z"
            replacements[token] = _make_display_token_rep(glyph, tm, bg_hex, indent, center, eff_w, raw_span, spec=spec)
            es, ee = _expand_emphasis_for_display(text, sp.start, sp.end)
            edits.append((es, ee, order, f"\n\n{token}\n\n"))
        else:
            in_table = tbl_cap is not None
            eff_cap = tbl_cap if tbl_cap is not None else max_inline_cols
            png: bytes | None = None
            if tm.is_kitty:
                png, ic, ir, promoted = layout_inline_glyph(
                    glyph, tm, bg_hex=bg_hex, baseline_ratio=renderer.baseline_ratio, weight=eff_w,
                    allow_promote=not in_table,
                    max_cols=eff_cap if in_table else None,
                )
                if not promoted and not in_table and ic > eff_cap:
                    png, ic, ir = layout_display_glyph(
                        glyph, tm, bg_hex=bg_hex, indent=0 if center else indent, weight=eff_w,
                    )
                    promoted = True
                seq = raw_span
            else:
                ic, ir, promoted = measure_glyph_cells(
                    glyph, tm, display=False, indent=indent, center=center,
                    allow_promote=not in_table,
                    max_cols=eff_cap if in_table else None,
                )
                if not promoted and not in_table and ic > eff_cap:
                    ic, ir, _ = measure_glyph_cells(glyph, tm, display=True, indent=indent, center=center)
                    promoted = True
                seq = raw_span
            if promoted:
                token = f"{pfx}DP{idx}Z"
                replacements[token] = _TokenRep(seq, True, ic, ir, glyph, eff_w, raw_span, png=png, spec=spec)
                es, ee = _expand_emphasis_for_display(text, sp.start, sp.end)
                edits.append((es, ee, order, f"\n\n{token}\n\n"))
            else:
                token = _make_inline_token(idx, ic, width_cap=eff_cap)
                replacements[token] = _TokenRep(seq, False, ic, ir, glyph, eff_w, raw_span, png=png, spec=spec)
                edits.append((sp.start, sp.end, order, token))
        order += 1

    # 1b. Typst math spans (when renderer.typst_mode is enabled)
    for idx, sp, tspec in typst_math:
        raw_span = text[sp.start : sp.end]
        tbl_cap = _table_inline_cap(sp.start, table_ranges, wrap_w)
        if not need_render:
            if sp.display and tbl_cap is None:
                token = f"{pfx}DP{idx}Z"
                replacements[token] = _TokenRep(raw_span, True, len(raw_span), 1, None, 1.0, raw_span)
                edits.append((sp.start, sp.end, order, f"\n\n{token}\n\n"))
            else:
                cap = tbl_cap if tbl_cap is not None else max_inline_cols
                token = _make_inline_token(idx, max(1, len(raw_span)), width_cap=cap)
                replacements[token] = _TokenRep(raw_span, False, max(1, len(raw_span)), 1, None, 1.0, raw_span)
                edits.append((sp.start, sp.end, order, token))
            order += 1
            continue

        tkey = typst_spec_key(tspec)  # type: ignore[arg-type]
        t_list = typst_glyphs.get(tkey)
        if not t_list:
            if diag_errors is not None and tkey in typst_errs:
                diag_errors.append(typst_errs[tkey])
            continue
        glyph = t_list[0]
        eff_w = renderer.weight
        if sp.display and tbl_cap is None:
            token = f"{pfx}DP{idx}Z"
            replacements[token] = _make_display_token_rep(glyph, tm, bg_hex, indent, center, eff_w, raw_span)
            es, ee = _expand_emphasis_for_display(text, sp.start, sp.end)
            edits.append((es, ee, order, f"\n\n{token}\n\n"))
        else:
            in_table = tbl_cap is not None
            eff_cap = tbl_cap if tbl_cap is not None else max_inline_cols
            png: bytes | None = None
            if tm.is_kitty:
                png, ic, ir, promoted = layout_inline_glyph(
                    glyph, tm, bg_hex=bg_hex, baseline_ratio=renderer.baseline_ratio, weight=eff_w,
                    allow_promote=not in_table,
                    max_cols=eff_cap if in_table else None,
                )
                if not promoted and not in_table and ic > eff_cap:
                    png, ic, ir = layout_display_glyph(
                        glyph, tm, bg_hex=bg_hex, indent=0 if center else indent, weight=eff_w,
                    )
                    promoted = True
                seq = raw_span
            else:
                ic, ir, promoted = measure_glyph_cells(
                    glyph, tm, display=False, indent=indent, center=center,
                    allow_promote=not in_table,
                    max_cols=eff_cap if in_table else None,
                )
                if not promoted and not in_table and ic > eff_cap:
                    ic, ir, _ = measure_glyph_cells(glyph, tm, display=True, indent=indent, center=center)
                    promoted = True
                seq = raw_span
            if promoted:
                token = f"{pfx}DP{idx}Z"
                replacements[token] = _TokenRep(seq, True, ic, ir, glyph, eff_w, raw_span, png=png)
                es, ee = _expand_emphasis_for_display(text, sp.start, sp.end)
                edits.append((es, ee, order, f"\n\n{token}\n\n"))
            else:
                token = _make_inline_token(idx, ic, width_cap=eff_cap)
                replacements[token] = _TokenRep(seq, False, ic, ir, glyph, eff_w, raw_span, png=png)
                edits.append((sp.start, sp.end, order, token))
        order += 1

    # 2. Raw TikZ/diagram environments (outside code fences), compiled via internal `tikz`
    for ti, (idx, sp) in enumerate(raw_diag_math):
        raw_span = text[sp.start : sp.end]
        if not need_render:
            token = f"{pfx}DP{idx}Z"
            replacements[token] = _TokenRep(raw_span, True, len(raw_span), 1, None, 1.0, raw_span)
            edits.append((sp.start, sp.end, order, f"\n\n{token}\n\n"))
            order += 1
            continue
        d_glyphs = tikz_glyphs.get(ti)
        if not d_glyphs:
            if diag_errors is not None and ti in tikz_errs:
                diag_errors.append(tikz_errs[ti])
            continue
        tokens: list[str] = []
        for gi, glyph in enumerate(d_glyphs):
            tok = f"{pfx}DP{idx}P{gi}Z" if len(d_glyphs) > 1 else f"{pfx}DP{idx}Z"
            replacements[tok] = _make_display_token_rep(
                glyph, tm, bg_hex, indent, center, 1.0, raw_span,
                tikz_code=sp.expr, tikz_dpi=display_dpi, tikz_page=gi,
            )
            tokens.append(tok)
        es, ee = _expand_emphasis_for_display(text, sp.start, sp.end)
        edits.append((es, ee, order, "\n\n" + "\n\n".join(tokens) + "\n\n"))
        order += 1

    # 3. Fenced TikZ/diagram blocks, compiled via internal `tikz`
    fenced_base = len(raw_diag_math)
    if need_render:
        for idx, diag in enumerate(fenced_diagrams):
            ti = fenced_base + idx
            d_glyphs = tikz_glyphs.get(ti)
            if not d_glyphs:
                if diag_errors is not None and ti in tikz_errs:
                    diag_errors.append(tikz_errs[ti])
                continue
            tokens = []
            for gi, glyph in enumerate(d_glyphs):
                tok = f"{pfx}DG{idx}P{gi}Z" if len(d_glyphs) > 1 else f"{pfx}DG{idx}Z"
                replacements[tok] = _make_display_token_rep(
                    glyph, tm, bg_hex, indent, center, 1.0, diag.code,
                    tikz_code=diag.code, tikz_dpi=display_dpi, tikz_page=gi,
                )
                tokens.append(tok)
            block_rep = "\n\n" + "\n\n".join(tokens) + "\n\n"
            if diag.replace:
                edits.append((diag.start, diag.end, order, block_rep))
            else:
                edits.append((diag.end, diag.end, order, block_rep))
            order += 1

    # 3b. Fenced Typst blocks (```typst / ```typ)
    if need_render:
        for idx, diag, tspec in typst_fenced:
            tkey = typst_spec_key(tspec)  # type: ignore[arg-type]
            t_glyphs = typst_glyphs.get(tkey)
            if not t_glyphs:
                if diag_errors is not None and tkey in typst_errs:
                    diag_errors.append(typst_errs[tkey])
                continue
            tokens = []
            for gi, glyph in enumerate(t_glyphs):
                tok = f"{pfx}TY{idx}P{gi}Z" if len(t_glyphs) > 1 else f"{pfx}TY{idx}Z"
                replacements[tok] = _make_display_token_rep(glyph, tm, bg_hex, indent, center, 1.0, diag.code)
                tokens.append(tok)
            block_rep = "\n\n" + "\n\n".join(tokens) + "\n\n"
            edits.append((diag.start, diag.end, order, block_rep))
            order += 1

    # 4. Local image references (e.g., PNGs created by internal `tikz -o` / `ltx-render -o`)
    if need_render:
        for idx, img in enumerate(img_spans):
            glyph = load_image_glyph(img.path)
            if glyph is None:
                continue
            raw_span = text[img.start : img.end]
            token = f"{pfx}IM{idx}Z"
            replacements[token] = _make_display_token_rep(glyph, tm, bg_hex, indent, center, 1.0, raw_span)
            if img.replace:
                edits.append((img.start, img.end, order, f"\n\n{token}\n\n"))
            else:
                nl = text.find("\n", img.end)
                ins_pos = len(text) if nl == -1 else nl
                edits.append((ins_pos, ins_pos, order, f"\n\n{token}\n\n"))
            order += 1

    if not edits:
        return text, replacements

    edits.sort(key=lambda e: (e[0], e[1], e[2]))
    masked: list[str] = []
    cur = 0
    for start, end, _, rep_text in edits:
        if start < cur:
            continue
        if start > cur:
            masked.append(text[cur:start])
        masked.append(rep_text)
        cur = end
    if cur < len(text):
        masked.append(text[cur:])
    return "".join(masked), replacements


def _is_trivial_display_prefix(seg: str) -> bool:
    plain = strip_ansi_with_map(seg)[0].strip()
    return plain in ("", "│", "|", ">")


def _build_token_regex(replacements: dict[str, _TokenRep]) -> re.Pattern[str]:
    """Compile a regex matching all tokens (including PUA tokens split across wrapped lines)."""
    parts: list[str] = []
    has_pua_fill = False
    for key, rep in replacements.items():
        if not rep.is_display and key and _PUA_TOK_BASE <= ord(key[0]) <= _PUA_TOK_END:
            if len(key) > 1 and _PUA_TOK_FILL in key:
                parts.append(re.escape(key[0]) + f"{re.escape(_PUA_TOK_FILL)}*")
                has_pua_fill = True
                continue
        parts.append(re.escape(key))
    if has_pua_fill:
        parts.append(f"{re.escape(_PUA_TOK_FILL)}+")
    parts.sort(key=len, reverse=True)
    return re.compile("|".join(parts))


def _lookup_token(matched: str, replacements: dict[str, _TokenRep], pua_heads: dict[str, _TokenRep]) -> _TokenRep | None:
    rep = replacements.get(matched)
    if rep is not None:
        return rep
    if matched and matched[0] in pua_heads:
        return pua_heads[matched[0]]
    return None


def _pua_head_map(replacements: dict[str, _TokenRep]) -> dict[str, _TokenRep]:
    return {
        k[0]: v
        for k, v in replacements.items()
        if not v.is_display and k and _PUA_TOK_BASE <= ord(k[0]) <= _PUA_TOK_END
    }


def _styled_to_rows(
    clean_lines: list[str],
    replacements: dict[str, _TokenRep],
    bg_hex: str | None,
    indent: int,
    center: bool,
) -> list[VisualRow]:
    if not replacements:
        return [InlineRow([ln]) for ln in clean_lines]
    tok_re = _build_token_regex(replacements)
    pua_heads = _pua_head_map(replacements)
    rows: list[VisualRow] = []
    for clean_line in clean_lines:
        stripped_plain = strip_ansi_with_map(clean_line)[0].strip()
        if stripped_plain in replacements and replacements[stripped_plain].is_display:
            rep = replacements[stripped_plain]
            if rep.glyph is not None:
                rows.append(DisplayRow(
                    glyph=rep.glyph, weight=rep.weight, bg_hex=bg_hex,
                    indent=indent, center=center, cols=rep.cols, rows=rep.rows, raw_text=rep.raw_text,
                    spec=rep.spec, tikz_code=rep.tikz_code, tikz_dpi=rep.tikz_dpi, tikz_page=rep.tikz_page,
                ))
            else:
                for raw_ln in rep.raw_text.splitlines() or [rep.raw_text]:
                    rows.append(InlineRow([raw_ln]))
            continue
        row = InlineRow()
        pos = 0
        for m in tok_re.finditer(clean_line):
            if m.start() > pos:
                row.items.append(clean_line[pos : m.start()])
            tok_txt = m.group(0)
            rep = _lookup_token(tok_txt, replacements, pua_heads)
            if rep is None:
                # Orphaned PUA filler chars from a hard-wrapped narrow table cell: preserve column width.
                row.items.append(" " * len(tok_txt))
                pos = m.end()
                continue
            if rep.is_display:
                if row.items:
                    joined = "".join(x for x in row.items if isinstance(x, str))
                    has_glyph = any(isinstance(x, InlineGlyph) for x in row.items)
                    if has_glyph or not _is_trivial_display_prefix(joined):
                        rows.append(row)
                    row = InlineRow()
                if rep.glyph is not None:
                    rows.append(DisplayRow(
                        glyph=rep.glyph, weight=rep.weight, bg_hex=bg_hex,
                        indent=indent, center=center, cols=rep.cols, rows=rep.rows, raw_text=rep.raw_text,
                        spec=rep.spec, tikz_code=rep.tikz_code, tikz_dpi=rep.tikz_dpi, tikz_page=rep.tikz_page,
                    ))
                else:
                    for raw_ln in rep.raw_text.splitlines() or [rep.raw_text]:
                        rows.append(InlineRow([raw_ln]))
            else:
                if rep.glyph is not None:
                    row.items.append(InlineGlyph(
                        glyph=rep.glyph, weight=rep.weight, bg_hex=bg_hex, cols=rep.cols,
                        raw_text=rep.raw_text, spec=rep.spec,
                    ))
                    if len(tok_txt) > rep.cols:
                        row.items.append(" " * (len(tok_txt) - rep.cols))
                else:
                    row.items.append(rep.raw_text)
            pos = m.end()
        if pos < len(clean_line):
            row.items.append(clean_line[pos:])
        if row.items or not rows or not isinstance(rows[-1], DisplayRow):
            rows.append(row)
    return rows


def _emit_styled_lines(
    clean_lines: list[str],
    replacements: dict[str, _TokenRep],
    tm: TermMetrics,
    indent: int,
    center: bool,
    wrap_w: int | None = None,
    use_placeholders: bool | None = None,
) -> str:
    if not replacements:
        return "\n".join(clean_lines) + "\n"

    tok_re = _build_token_regex(replacements)
    pua_heads = _pua_head_map(replacements)
    sent_ids: set[int] = set()
    out_lines: list[str] = []
    box_w = min(tm.cols, wrap_w) if wrap_w is not None else tm.cols

    def _format_display(rep: _TokenRep) -> str:
        if tm.is_kitty and rep.glyph is not None and rep.png is not None:
            pad_cols = max(0, (box_w - rep.cols) // 2) if center else indent
            return kitty_image_seq(
                rep.png, rep.cols, rep.rows, pad_cols=pad_cols, sent_ids=sent_ids,
                use_placeholders=use_placeholders,
            )
        return rep.seq

    def _format_inline(rep: _TokenRep, tok_txt: str, restore_fg: str) -> str:
        if tm.is_kitty and rep.glyph is not None and rep.png is not None:
            seq = kitty_image_seq(
                rep.png, rep.cols, rep.rows, restore_fg=restore_fg, sent_ids=sent_ids,
                use_placeholders=use_placeholders,
            )
            if len(tok_txt) > rep.cols:
                seq += " " * (len(tok_txt) - rep.cols)
            return seq
        return rep.seq

    for clean_line in clean_lines:
        stripped_plain = strip_ansi_with_map(clean_line)[0].strip()
        if stripped_plain in replacements and replacements[stripped_plain].is_display:
            out_lines.append(_format_display(replacements[stripped_plain]))
            continue

        matches = list(tok_re.finditer(clean_line))
        if not matches:
            out_lines.append(clean_line)
            continue

        has_display = any(
            (rep := _lookup_token(m.group(0), replacements, pua_heads)) is not None and rep.is_display
            for m in matches
        )
        if not has_display:
            buf: list[str] = []
            pos = 0
            for m in matches:
                if m.start() > pos:
                    buf.append(clean_line[pos : m.start()])
                tok_txt = m.group(0)
                rep = _lookup_token(tok_txt, replacements, pua_heads)
                if rep is None:
                    buf.append(" " * len(tok_txt))
                else:
                    buf.append(_format_inline(rep, tok_txt, active_fg_sgr(clean_line[: m.start()])))
                pos = m.end()
            if pos < len(clean_line):
                buf.append(clean_line[pos:])
            out_lines.append("".join(buf))
            continue

        # Line contains one or more display tokens (e.g. inside a blockquote `│ LTXDP0Z`):
        # split cleanly so multi-row Kitty graphics never collide with text prefixes.
        buf = []
        pos = 0
        for m in matches:
            if m.start() > pos:
                buf.append(clean_line[pos : m.start()])
            tok_txt = m.group(0)
            rep = _lookup_token(tok_txt, replacements, pua_heads)
            if rep is None:
                buf.append(" " * len(tok_txt))
            elif rep.is_display:
                prefix = "".join(buf)
                buf.clear()
                if prefix and not _is_trivial_display_prefix(prefix):
                    out_lines.append(prefix)
                out_lines.append(_format_display(rep))
            else:
                buf.append(_format_inline(rep, tok_txt, active_fg_sgr(clean_line[: m.start()])))
            pos = m.end()
        if pos < len(clean_line):
            buf.append(clean_line[pos:])
        tail = "".join(buf)
        if tail and strip_ansi_with_map(tail)[0].strip():
            out_lines.append(tail)

    return "\n".join(out_lines) + "\n"


def render_markdown(
    text: str,
    renderer: RemoteRenderer,
    tm: TermMetrics,
    inline_dpi: int,
    display_dpi: int,
    bg_hex: str | None = None,
    indent: int = 2,
    center: bool = True,
    width: int | None = None,
    collector: list[VisualRow] | None = None,
    *,
    base_dir: Path | None = None,
    render_images: bool = True,
    render_fenced_math: bool = False,
    always_render_md: bool = False,
    theme: dict[str, str] | None = None,
    report_diagram_errors: bool = False,
    use_placeholders: bool | None = None,
    typst_doc: bool = False,
) -> str:
    should_style_md = always_render_md or tm.is_kitty or sys.stdout.isatty() or collector is not None
    if not should_style_md:
        rendered, _, _ = render_text_chunk(
            text, renderer, tm, inline_dpi, display_dpi, bg_hex, indent, center,
            collector=collector, base_dir=base_dir, render_images=render_images,
            include_fenced_math=render_fenced_math,
        )
        return rendered

    from ltx_cli.notes import preprocess_markdown_notes, resolve_latex_eq_refs

    if typst_doc or renderer.typst_mode:
        from ltx_cli.typst import resolve_typst_eq_refs

        text = resolve_typst_eq_refs(text)
        if not typst_doc:
            text = preprocess_markdown_notes(text)
    else:
        text = resolve_latex_eq_refs(preprocess_markdown_notes(text))

    need_render = tm.is_kitty or collector is not None
    wrap_w = _resolve_wrap_width(tm, width)
    fenced_typst: list[FencedDiagramSpan] = []
    if renderer.typst_mode:
        from ltx_cli.typst import scan_fenced_typst, scan_typst_math

        math_spans = scan_typst_math(text, skip_comments=typst_doc)
        fenced_diagrams: list[FencedDiagramSpan] = []
        if render_fenced_math:
            fenced_typst = scan_fenced_typst(text)
    else:
        math_spans = scan_math(text, include_fenced_math=render_fenced_math)
        fenced_diagrams = scan_fenced_diagrams(text) if render_fenced_math else []
        if render_fenced_math:
            from ltx_cli.typst import scan_fenced_typst

            fenced_typst = scan_fenced_typst(text)
    math_ranges = [(sp.start, sp.end) for sp in math_spans]
    img_spans = scan_images(text, base_dir=base_dir, exclude_ranges=math_ranges) if (render_images and need_render) else []

    def _style_body(src_body: str) -> str:
        if typst_doc:
            from ltx_cli.typ_ansi import render_typst_ansi

            return render_typst_ansi(src_body, width=wrap_w, theme=theme, is_light=renderer.is_light)
        return _style_markdown_text(src_body, tm, width, theme=theme, is_light=renderer.is_light)

    if not math_spans and not img_spans and not fenced_diagrams and not fenced_typst:
        styled = _style_body(text)
        clean_lines = _clean_styled_lines(styled)
        if collector is not None:
            collector.extend(_styled_to_rows(clean_lines, {}, bg_hex, indent, center))
        return "\n".join(clean_lines) + "\n"

    diag_errors: list[str] = []
    masked_text, replacements = _mask_spans(
        text,
        math_spans,
        img_spans,
        fenced_diagrams,
        renderer,
        tm,
        inline_dpi,
        display_dpi,
        bg_hex,
        indent,
        center,
        wrap_w,
        need_render=need_render,
        diag_errors=diag_errors if report_diagram_errors else None,
        fenced_typst=fenced_typst,
        base_dir=base_dir,
    )

    if report_diagram_errors and diag_errors:
        pal = theme or load_theme()
        dim = ansi_fg(pal.get("FG_DARK", "#7d8b82"))
        for err in diag_errors:
            first_ln = err.splitlines()[0] if err else "compile failed"
            sys.stderr.write(f"{dim}ltx tikz: {first_ln}\x1b[0m\n")

    styled = _style_body(masked_text)
    clean_lines = _clean_styled_lines(styled)
    if not replacements:
        if collector is not None:
            collector.extend(_styled_to_rows(clean_lines, {}, bg_hex, indent, center))
        return "\n".join(clean_lines) + "\n"

    if collector is not None:
        collector.extend(_styled_to_rows(clean_lines, replacements, bg_hex, indent, center))

    return _emit_styled_lines(
        clean_lines, replacements, tm, indent, center, wrap_w=wrap_w, use_placeholders=use_placeholders,
    )


def run_markdown(
    prog: str,
    inputs: Sequence[str],
    renderer: RemoteRenderer,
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
    watch: bool = False,
    pager: bool = False,
    out_path: Path | None = None,
) -> int:
    import time

    file_paths: list[Path] = []
    base_dir: Path | None = None
    is_typ_file = False
    if inputs and list(inputs) != ["-"]:
        for fp in inputs:
            pth = Path(fp)
            if not pth.is_file():
                sys.stderr.write(f"{prog}: {fp}: No such file\n")
                return 1
            if base_dir is None:
                base_dir = pth.resolve().parent
            file_paths.append(pth)
        is_typ_file = all(p.suffix.lower() == ".typ" for p in file_paths)
        content = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in file_paths)
    else:
        content = sys.stdin.read()

    # Export .typ note straight to printable PDF when `-o note.pdf` is passed.
    if out_path is not None and out_path.suffix.lower() == ".pdf" and is_typ_file and len(file_paths) == 1:
        from ltx_cli.typst import compile_typst_pdf

        ok, err = compile_typst_pdf(file_paths[0], out_path, root=base_dir)
        if not ok:
            sys.stderr.write(f"{prog}: {err}\n")
            return 1
        sys.stderr.write(f"Saved {out_path}\n")
        return 0

    r_use = renderer.with_typst(True) if is_typ_file else renderer

    if pager and sys.stdout.isatty():
        from ltx_cli.modes.pager import run_pager

        title = file_paths[0].name if file_paths else "ltx"
        return run_pager(
            lambda cur_tm: render_markdown(
                content, r_use, cur_tm, inline_dpi, display_dpi, bg_hex, indent, center, width,
                base_dir=base_dir, theme=theme, use_placeholders=True, typst_doc=is_typ_file,
            ),
            tm, theme or load_theme(), title=title,
        )

    def _emit_once(text_now: str, *, clear: bool) -> int:
        scene = DocumentScene()
        rendered = render_markdown(
            text_now, r_use, tm, inline_dpi, display_dpi, bg_hex, indent, center, width,
            collector=scene.items if copy else None,
            base_dir=base_dir,
            theme=theme,
            typst_doc=is_typ_file,
        )
        if clear:
            sys.stdout.write("\x1b[2J\x1b[3J\x1b[H")
        sys.stdout.write(rendered)
        sys.stdout.flush()
        if copy:
            pal = theme if theme is not None else load_theme()
            font_path, cell_pct = _term_font_args(r_use)
            ok, msg = copy_scene_to_clipboard(
                scene, tm, pal, fg=r_use.fg, bg_hex=bg_hex, card=card,
                baseline_ratio=r_use.baseline_ratio,
                term_font_path=font_path, cell_height_pct=cell_pct,
                renderer=r_use,
            )
            if ok:
                sys.stderr.write(f"{msg}\n")
            else:
                sys.stderr.write(f"{prog}: {msg}\n")
                return 1
        return 0

    if watch and file_paths:
        mtimes = {p: p.stat().st_mtime_ns for p in file_paths}
        _emit_once(content, clear=True)
        pal = theme or load_theme()
        dim = ansi_fg(pal.get("FG_DARK", "#7d8b82"))
        sys.stderr.write(f"{dim}Watching {', '.join(p.name for p in file_paths)}… (Ctrl+C to stop)\x1b[0m\n")
        try:
            while True:
                time.sleep(0.3)
                changed = False
                for p in file_paths:
                    try:
                        mt = p.stat().st_mtime_ns
                    except OSError:
                        continue
                    if mt != mtimes.get(p):
                        mtimes[p] = mt
                        changed = True
                if changed:
                    new_content = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in file_paths)
                    _emit_once(new_content, clear=True)
        except KeyboardInterrupt:
            return 0

    return _emit_once(content, clear=False)
