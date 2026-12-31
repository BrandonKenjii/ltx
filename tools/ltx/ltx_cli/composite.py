"""Structured layout scene and composite PNG renderer (text + math)."""

from __future__ import annotations

import math
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Union

from ltx_cli.constants import (
    ANSI_RE,
    BASELINE_RATIO,
    DEFAULT_LIGHT_BG,
    SGR_RE,
    TARGET_COMPOSITE_CELL_PX,
)
from ltx_cli.layout import _baseline_paste_y, _bg_rgba, _encode_png, _make_card, apply_stroke_weight, get_pil
from ltx_cli.render_client import RenderedGlyph, RenderSpec, spec_key
from ltx_cli.terminal import TermMetrics, char_display_width, copy_png_to_clipboard, strip_ansi_with_map
from ltx_cli.theme import hex_to_rgb, is_dark_hex

if TYPE_CHECKING:
    from ltx_cli.render_client import RemoteRenderer

MAX_COMPOSITE_WIDTH = 10_000
MAX_COMPOSITE_HEIGHT = 30_000

_ANSI_16_DARK: tuple[str, ...] = (
    "#282c34", "#e06c75", "#98c379", "#e5c07b",
    "#61afef", "#c678dd", "#56b6c2", "#dcdfe4",
    "#5c6370", "#e68183", "#a7c080", "#dbbc7f",
    "#7fbbb3", "#d699b6", "#83c092", "#f2efe4",
)
_ANSI_16_LIGHT: tuple[str, ...] = (
    "#24292e", "#b31d28", "#22863a", "#b08800",
    "#0366d6", "#6f42c1", "#1b7c83", "#586069",
    "#6a737d", "#cb2431", "#28a745", "#dbab09",
    "#2188ff", "#8a63d2", "#3192aa", "#1a1a1a",
)


@dataclass(frozen=True)
class InlineGlyph:
    glyph: RenderedGlyph
    weight: float = 1.0
    bg_hex: str | None = None
    cols: int = 1
    raw_text: str = ""
    spec: RenderSpec | None = None


InlineItem = Union[str, InlineGlyph]


@dataclass
class InlineRow:
    items: list[InlineItem] = field(default_factory=list)


@dataclass(frozen=True)
class DisplayRow:
    glyph: RenderedGlyph
    weight: float = 1.0
    bg_hex: str | None = None
    indent: int = 2
    center: bool = True
    cols: int = 1
    rows: int = 1
    pad: tuple[int, int] = (6, 6)
    reserve_rows: int = 3
    raw_text: str = ""
    spec: RenderSpec | None = None
    tikz_code: str | None = None
    tikz_dpi: int | None = None
    tikz_page: int = 0


VisualRow = Union[InlineRow, DisplayRow]


@dataclass
class DocumentScene:
    items: list[VisualRow] = field(default_factory=list)


@dataclass(frozen=True)
class StyledRun:
    text: str
    fg: tuple[int, int, int]
    bg: tuple[int, int, int] | None
    bold: bool
    dim: bool


def append_text_to_rows(rows: list[VisualRow], text: str) -> None:
    """Append raw (possibly multiline/ANSI) text to `rows`, splitting on newlines."""
    if not text:
        return
    parts = text.split("\n")
    for idx, part in enumerate(parts):
        if idx > 0:
            rows.append(InlineRow())
        if part:
            if not rows or not isinstance(rows[-1], InlineRow):
                rows.append(InlineRow())
            rows[-1].items.append(part)


def drop_trailing_blank_indent(rows: list[VisualRow]) -> None:
    """Mirror filter.py whole-line display cleanup on the open trailing InlineRow."""
    if not rows or not isinstance(rows[-1], InlineRow):
        return
    plain = "".join(strip_ansi_with_map(x)[0] for x in rows[-1].items if isinstance(x, str))
    has_glyph = any(isinstance(x, InlineGlyph) for x in rows[-1].items)
    if not has_glyph and plain.strip() == "":
        rows.pop()


def _xterm_256_rgb(idx: int, palette16: tuple[str, ...]) -> tuple[int, int, int]:
    idx = max(0, min(255, idx))
    if idx < 16:
        return hex_to_rgb(palette16[idx])
    if idx < 232:
        n = idx - 16
        r = n // 36
        g = (n % 36) // 6
        b = n % 6
        vals = (0, 95, 135, 175, 215, 255)
        return vals[r], vals[g], vals[b]
    v = 8 + (idx - 232) * 10
    return v, v, v


def _blend(fg: tuple[int, int, int], bg: tuple[int, int, int], alpha: float) -> tuple[int, int, int]:
    return (
        round(fg[0] * alpha + bg[0] * (1.0 - alpha)),
        round(fg[1] * alpha + bg[1] * (1.0 - alpha)),
        round(fg[2] * alpha + bg[2] * (1.0 - alpha)),
    )


def _apply_sgr_state(
    raw_params: str,
    fg: tuple[int, int, int],
    bg: tuple[int, int, int] | None,
    bold: bool,
    dim: bool,
    default_fg: tuple[int, int, int],
    palette16: tuple[str, ...],
) -> tuple[tuple[int, int, int], tuple[int, int, int] | None, bool, bool]:
    if not raw_params:
        return default_fg, None, False, False

    tokens = raw_params.split(";")
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if ":" in tok:
            sub = tok.split(":")
            try:
                head = int(sub[0] or "0")
                if head in (38, 48) and len(sub) >= 3:
                    mode = int(sub[1])
                    if mode == 5:
                        rgb = _xterm_256_rgb(int(sub[2]), palette16)
                        if head == 38:
                            fg = rgb
                        else:
                            bg = rgb
                    elif mode == 2 and len(sub) >= 5:
                        start = 3 if len(sub) >= 6 else 2
                        rgb = (
                            max(0, min(255, int(sub[start]))),
                            max(0, min(255, int(sub[start + 1]))),
                            max(0, min(255, int(sub[start + 2]))),
                        )
                        if head == 38:
                            fg = rgb
                        else:
                            bg = rgb
            except ValueError:
                pass
            i += 1
            continue

        try:
            code = int(tok or "0")
        except ValueError:
            i += 1
            continue

        if code == 0:
            fg, bg, bold, dim = default_fg, None, False, False
        elif code == 1:
            bold = True
        elif code == 2:
            dim = True
        elif code == 22:
            bold = False
            dim = False
        elif code == 39:
            fg = default_fg
        elif code == 49:
            bg = None
        elif 30 <= code <= 37:
            fg = hex_to_rgb(palette16[code - 30])
        elif 90 <= code <= 97:
            fg = hex_to_rgb(palette16[code - 90 + 8])
        elif 40 <= code <= 47:
            bg = hex_to_rgb(palette16[code - 40])
        elif 100 <= code <= 107:
            bg = hex_to_rgb(palette16[code - 100 + 8])
        elif code in (38, 48) and i + 1 < len(tokens):
            try:
                mode = int(tokens[i + 1])
            except ValueError:
                i += 1
                continue
            if mode == 5 and i + 2 < len(tokens):
                try:
                    rgb = _xterm_256_rgb(int(tokens[i + 2]), palette16)
                    if code == 38:
                        fg = rgb
                    else:
                        bg = rgb
                except ValueError:
                    pass
                i += 2
            elif mode == 2 and i + 4 < len(tokens):
                try:
                    rgb = (
                        max(0, min(255, int(tokens[i + 2]))),
                        max(0, min(255, int(tokens[i + 3]))),
                        max(0, min(255, int(tokens[i + 4]))),
                    )
                    if code == 38:
                        fg = rgb
                    else:
                        bg = rgb
                except ValueError:
                    pass
                i += 4
        i += 1
    return fg, bg, bold, dim


def _parse_ansi_runs_stateful(
    text: str,
    default_fg: tuple[int, int, int],
    base_bg: tuple[int, int, int],
    state: tuple[tuple[int, int, int], tuple[int, int, int] | None, bool, bool],
    *,
    dark_bg: bool = True,
) -> tuple[list[StyledRun], tuple[tuple[int, int, int], tuple[int, int, int] | None, bool, bool]]:
    palette16 = _ANSI_16_DARK if dark_bg else _ANSI_16_LIGHT
    runs: list[StyledRun] = []
    fg, bg, bold, dim = state
    pos = 0
    for m in ANSI_RE.finditer(text):
        s, e = m.span()
        if s > pos:
            eff_fg = _blend(fg, base_bg, 0.55) if dim else fg
            runs.append(StyledRun(text[pos:s], eff_fg, bg, bold, dim))
        seq = m.group(0)
        if SGR_RE.fullmatch(seq):
            fg, bg, bold, dim = _apply_sgr_state(seq[2:-1], fg, bg, bold, dim, default_fg, palette16)
        pos = e
    if pos < len(text):
        eff_fg = _blend(fg, base_bg, 0.55) if dim else fg
        runs.append(StyledRun(text[pos:], eff_fg, bg, bold, dim))
    return runs, (fg, bg, bold, dim)


def parse_ansi_runs(
    text: str,
    default_fg: tuple[int, int, int],
    base_bg: tuple[int, int, int],
    *,
    dark_bg: bool = True,
) -> list[StyledRun]:
    """Parse ANSI SGR sequences in `text` into flat styled runs."""
    runs, _ = _parse_ansi_runs_stateful(text, default_fg, base_bg, (default_fg, None, False, False), dark_bg=dark_bg)
    return runs


def _load_mono_fonts(
    ch: int,
    cell_height_pct: float,
    term_font_path: str | None,
    need_bold: bool,
) -> tuple[Any, Any, int]:
    """Load regular (and optionally bold) monospace fonts sized to `ch`."""
    from PIL import ImageFont

    font_path = term_font_path if (term_font_path and Path(term_font_path).is_file()) else None
    if font_path is None:
        fc = shutil.which("fc-match")
        if fc:
            try:
                r = subprocess.run([fc, "--format=%{file}\n", "monospace"], capture_output=True, text=True, timeout=3)
                cand = r.stdout.strip().splitlines()[0].strip() if r.stdout.strip() else ""
                if cand and Path(cand).is_file():
                    font_path = cand
            except (OSError, subprocess.TimeoutExpired):
                pass

    if font_path is None:
        try:
            tf = ImageFont.load_default(size=max(12, round(ch * 0.62)))
        except TypeError:
            tf = ImageFont.load_default()
        return tf, tf, round(ch * 0.72)

    target_line_h = max(10.0, ch / max(0.6, cell_height_pct / 100.0))
    probe = ImageFont.truetype(font_path, 100)
    p_asc, p_desc = probe.getmetrics()
    p_line = max(1, p_asc + p_desc)
    font_px = max(10, round(100.0 * target_line_h / p_line))
    regular = ImageFont.truetype(font_path, font_px)
    asc, desc = regular.getmetrics()
    pad_top = (ch - (asc + desc)) / 2.0
    text_baseline_y = round(asc + pad_top)

    bold = regular
    if need_bold:
        fc = shutil.which("fc-match")
        if fc:
            try:
                fam = regular.getname()[0]
                r = subprocess.run(
                    [fc, "--format=%{file}\n", f"{fam}:weight=bold"],
                    capture_output=True, text=True, timeout=3,
                )
                bcand = r.stdout.strip().splitlines()[0].strip() if r.stdout.strip() else ""
                if bcand and Path(bcand).is_file() and bcand != font_path:
                    bold = ImageFont.truetype(bcand, font_px)
            except (OSError, subprocess.TimeoutExpired):
                pass
    return regular, bold, text_baseline_y


def _prepare_inline_glyph(
    item: InlineGlyph,
    ch: int,
    cw: int,
    img_mod: Any,
    *,
    glyph: RenderedGlyph | None = None,
    ratio_hint: float = 1.0,
    hi_scale: float = 1.0,
) -> tuple[Any, int, int]:
    gl = item.glyph if glyph is None else glyph
    with img_mod.open(gl.png_path) as raw_im:
        im = raw_im.convert("RGBA")
    im = apply_stroke_weight(im, item.weight)
    height = gl.height
    if abs(ratio_hint - 1.0) > 0.01:
        im = im.resize(
            (max(1, round(im.width * ratio_hint)), max(1, round(im.height * ratio_hint))),
            img_mod.Resampling.LANCZOS,
        )
        height = round(height * ratio_hint)
    pad_px = max(2, round(2 * hi_scale))
    avail_h = max(8, ch - pad_px)
    if im.height > avail_h:
        ratio = avail_h / im.height
        im = im.resize(
            (max(1, round(im.width * ratio)), max(1, round(im.height * ratio))),
            img_mod.Resampling.LANCZOS,
        )
        height = round(height * ratio)
    cols = max(1, math.ceil((im.width + pad_px * 2) / cw))
    return im, cols, height


def _prepare_display_glyph(
    item: DisplayRow,
    tm: TermMetrics,
    max_cols: int,
    img_mod: Any,
    *,
    glyph: RenderedGlyph | None = None,
    ratio_hint: float = 1.0,
    hi_scale: float = 1.0,
) -> tuple[Any, int, int]:
    gl = item.glyph if glyph is None else glyph
    with img_mod.open(gl.png_path) as raw_im:
        im = raw_im.convert("RGBA")
    im = apply_stroke_weight(im, item.weight)
    if abs(ratio_hint - 1.0) > 0.01:
        im = im.resize(
            (max(1, round(im.width * ratio_hint)), max(1, round(im.height * ratio_hint))),
            img_mod.Resampling.LANCZOS,
        )
    cw, ch = tm.cw, tm.ch
    pad_x, pad_y = round(item.pad[0] * hi_scale), round(item.pad[1] * hi_scale)
    eff_indent = 0 if item.center else item.indent
    max_w = max(cw * 8, (max_cols - eff_indent - 1) * cw - pad_x * 2)
    max_h = max(ch * 4, (tm.rows - item.reserve_rows) * ch - pad_y * 2)
    scale = min(1.0, max_w / max(1, im.width), max_h / max(1, im.height))
    if scale < 1.0:
        im = im.resize(
            (max(1, round(im.width * scale)), max(1, round(im.height * scale))),
            img_mod.Resampling.LANCZOS,
        )
    cols = max(1, math.ceil((im.width + pad_x * 2) / cw))
    rows = max(1, math.ceil((im.height + pad_y * 2) / ch))
    return im, cols, rows


def _estimate_scene_cells(items: list[VisualRow]) -> tuple[int, int]:
    est_cols = 1
    est_rows = 0
    for item in items:
        if isinstance(item, DisplayRow):
            eff_indent = 0 if item.center else item.indent
            est_cols = max(est_cols, max(1, item.cols) + eff_indent)
            est_rows += max(1, item.rows)
        else:
            col = 0
            for it in item.items:
                if isinstance(it, str):
                    for part_ch in strip_ansi_with_map(it)[0]:
                        col = ((col // 8) + 1) * 8 if part_ch == "\t" else col + char_display_width(part_ch)
                else:
                    col += max(1, it.cols)
            est_cols = max(est_cols, col)
            est_rows += 1
    return est_cols, max(1, est_rows)


def _upgrade_scene_glyphs(
    items: list[VisualRow],
    renderer: RemoteRenderer,
    hi_scale: float,
    bg_hex: str | None,
) -> tuple[dict[int, RenderedGlyph], dict[int, float]]:
    """Re-render LaTeX/TikZ glyphs at export DPI so composite PNGs stay crisp."""
    upgraded: dict[int, RenderedGlyph] = {}
    ratios: dict[int, float] = {}
    if hi_scale <= 1.01:
        return upgraded, ratios

    latex_specs: list[RenderSpec] = []
    latex_seen: set[str] = set()
    latex_targets: list[tuple[int, str, float]] = []

    tikz_items: list[tuple[str, int]] = []
    tikz_seen: dict[tuple[str, int], int] = {}
    tikz_targets: list[tuple[int, int, int, float]] = []

    for item in items:
        entries: list[InlineGlyph | DisplayRow]
        if isinstance(item, DisplayRow):
            entries = [item]
        else:
            entries = [it for it in item.items if not isinstance(it, str)]
        for ent in entries:
            if ent.spec is not None and ent.spec.preamble_hash == renderer.preamble_hash:
                target_dpi = max(1, round(ent.spec.dpi * hi_scale))
                render_dpi = min(600, max(72, target_dpi))
                if render_dpi > ent.spec.dpi:
                    hi_spec = RenderSpec(
                        expr=ent.spec.expr,
                        display=ent.spec.display,
                        is_env=ent.spec.is_env,
                        dpi=render_dpi,
                        fg=ent.spec.fg,
                        preamble_hash=ent.spec.preamble_hash,
                    )
                    hk = spec_key(hi_spec)
                    if hk not in latex_seen:
                        latex_seen.add(hk)
                        latex_specs.append(hi_spec)
                    latex_targets.append((id(ent), hk, target_dpi / render_dpi))
            elif isinstance(ent, DisplayRow) and ent.tikz_code is not None and ent.tikz_dpi is not None:
                target_dpi = max(1, round(ent.tikz_dpi * hi_scale))
                render_dpi = min(600, max(72, target_dpi))
                if render_dpi > ent.tikz_dpi:
                    tkey = (ent.tikz_code, render_dpi)
                    if tkey not in tikz_seen:
                        tikz_seen[tkey] = len(tikz_items)
                        tikz_items.append(tkey)
                    tikz_targets.append((id(ent), tikz_seen[tkey], ent.tikz_page, target_dpi / render_dpi))

    if latex_specs:
        glyphs, _ = renderer.render_batch(latex_specs)
        for oid, hk, ratio in latex_targets:
            gl = glyphs.get(hk)
            if gl is not None:
                upgraded[oid] = gl
                ratios[oid] = ratio

    if tikz_items:
        t_glyphs, _ = renderer.render_tikz_batch(tikz_items, bg=bg_hex, card=False)
        for oid, ti, page, ratio in tikz_targets:
            pages = t_glyphs.get(ti)
            if pages and 0 <= page < len(pages):
                upgraded[oid] = pages[page]
                ratios[oid] = ratio

    return upgraded, ratios


def _scene_has_bold(scene: DocumentScene) -> bool:
    for r in scene.items:
        if isinstance(r, InlineRow):
            for it in r.items:
                if isinstance(it, str) and ("\x1b[1m" in it or "\x1b[1;" in it or ";1m" in it or ";1;" in it):
                    return True
    return False


def _inline_row_cols(
    row: InlineRow,
    ch: int,
    cw: int,
    img_mod: Any,
    cache: dict[int, tuple[Any, int, int]],
    *,
    upgraded_glyphs: dict[int, RenderedGlyph] | None = None,
    ratio_hints: dict[int, float] | None = None,
    hi_scale: float = 1.0,
) -> int:
    col = 0
    for it in row.items:
        if isinstance(it, str):
            for part_ch in strip_ansi_with_map(it)[0]:
                if part_ch == "\t":
                    col = ((col // 8) + 1) * 8
                else:
                    col += char_display_width(part_ch)
        else:
            key = id(it)
            if key not in cache:
                ug = upgraded_glyphs.get(key) if upgraded_glyphs else None
                rh = ratio_hints[key] if (ratio_hints and key in ratio_hints) else hi_scale
                cache[key] = _prepare_inline_glyph(
                    it, ch, cw, img_mod, glyph=ug, ratio_hint=rh, hi_scale=hi_scale,
                )
            col += cache[key][1]
    return col


def _draw_styled_text(
    draw: Any,
    text: str,
    x_start: int,
    row_x_origin: int,
    col: int,
    y_top: int,
    cw: int,
    ch: int,
    baseline_y: int,
    default_fg: tuple[int, int, int],
    base_bg: tuple[int, int, int],
    sgr_state: tuple[tuple[int, int, int], tuple[int, int, int] | None, bool, bool],
    dark_bg: bool,
    reg_font: Any,
    bold_font: Any,
) -> tuple[int, int, tuple[tuple[int, int, int], tuple[int, int, int] | None, bool, bool]]:
    runs, next_state = _parse_ansi_runs_stateful(text, default_fg, base_bg, sgr_state, dark_bg=dark_bg)
    x = x_start
    for run in runs:
        font = bold_font if run.bold else reg_font
        for ch_s in run.text:
            if ch_s == "\t":
                step = 8 - (col % 8)
                if run.bg is not None:
                    draw.rectangle((x, y_top, x + step * cw - 1, y_top + ch - 1), fill=(*run.bg, 255))
                col += step
                x += step * cw
            elif ch_s in ("\r", "\n"):
                continue
            else:
                dw = char_display_width(ch_s)
                if dw <= 0:
                    if x > row_x_origin:
                        draw.text((x - cw, y_top + baseline_y), ch_s, font=font, fill=(*run.fg, 255), anchor="ls")
                    continue
                if run.bg is not None:
                    draw.rectangle((x, y_top, x + dw * cw - 1, y_top + ch - 1), fill=(*run.bg, 255))
                if ch_s != " ":
                    draw.text((x, y_top + baseline_y), ch_s, font=font, fill=(*run.fg, 255), anchor="ls")
                col += dw
                x += dw * cw
    return x, col, next_state


def _draw_inline_row(
    canvas: Any,
    draw: Any,
    row: InlineRow,
    x_start: int,
    y_top: int,
    cw: int,
    ch: int,
    text_baseline_y: int,
    glyph_br: float,
    default_fg: tuple[int, int, int],
    base_bg: tuple[int, int, int],
    dark_bg: bool,
    reg_font: Any,
    bold_font: Any,
    inline_cache: dict[int, tuple[Any, int, int]],
    upgraded_glyphs: dict[int, RenderedGlyph] | None = None,
) -> None:
    x = x_start
    col = 0
    sgr_state: tuple[tuple[int, int, int], tuple[int, int, int] | None, bool, bool] = (default_fg, None, False, False)
    for it in row.items:
        if isinstance(it, str):
            x, col, sgr_state = _draw_styled_text(
                draw, it, x, x_start, col, y_top, cw, ch, text_baseline_y,
                default_fg, base_bg, sgr_state, dark_bg, reg_font, bold_font,
            )
        else:
            key = id(it)
            im, gcols, gheight = inline_cache[key]
            gl = upgraded_glyphs.get(key, it.glyph) if upgraded_glyphs else it.glyph
            cell_w = gcols * cw
            if it.bg_hex:
                draw.rectangle((x, y_top, x + cell_w - 1, y_top + ch - 1), fill=_bg_rgba(it.bg_hex))
            elif sgr_state[1] is not None:
                draw.rectangle((x, y_top, x + cell_w - 1, y_top + ch - 1), fill=(*sgr_state[1], 255))
            px = x + max(0, (cell_w - im.width) // 2)
            py = y_top + _baseline_paste_y(ch, im.height, gl, gheight, glyph_br, ch)
            canvas.alpha_composite(im, (px, py))
            x += cell_w
            col += gcols


def _draw_display_row(
    canvas: Any,
    draw: Any,
    row: DisplayRow,
    x_col: int,
    avail_cols: int,
    y_top: int,
    cw: int,
    ch: int,
    im: Any,
    ic: int,
    ir: int,
) -> None:
    box_w, box_h = ic * cw, ir * ch
    lead_cols = max(0, (avail_cols - ic) // 2) if row.center else row.indent
    bx = x_col + lead_cols * cw
    if row.bg_hex:
        draw.rectangle((bx, y_top, bx + box_w - 1, y_top + box_h - 1), fill=_bg_rgba(row.bg_hex))
    px = bx + max(0, (box_w - im.width) // 2)
    py = y_top + max(0, (box_h - im.height) // 2)
    canvas.alpha_composite(im, (px, py))


def render_scene_png(
    scene: DocumentScene,
    tm: TermMetrics,
    theme: dict[str, str],
    *,
    fg: str,
    bg_hex: str | None = None,
    card: bool = False,
    baseline_ratio: float | None = None,
    term_font_path: str | None = None,
    cell_height_pct: float = 100.0,
    renderer: RemoteRenderer | None = None,
    scale: float | None = None,
) -> bytes | None:
    """Render a `DocumentScene` to a high-DPI composite PNG, returning None if empty."""
    items = list(scene.items)
    while items and isinstance(items[-1], InlineRow) and not items[-1].items:
        items.pop()
    if not items:
        return None

    img_mod, draw_mod = get_pil()
    base_ch = max(14, tm.ch)
    base_cw = max(tm.cw, 6)
    est_cols, est_rows = _estimate_scene_cells(items)
    hi_scale = max(2.0, min(3.0, TARGET_COMPOSITE_CELL_PX / base_ch)) if scale is None else max(1.0, float(scale))
    base_pad_x, base_pad_y = (0, 0) if card else (24, 20)
    card_pad_x, card_pad_y = (64, 48) if card else (0, 0)
    max_scale_w = MAX_COMPOSITE_WIDTH / max(1, est_cols * base_cw + base_pad_x * 2 + card_pad_x)
    max_scale_h = MAX_COMPOSITE_HEIGHT / max(1, est_rows * base_ch + base_pad_y * 2 + card_pad_y)
    hi_scale = max(1.0, min(hi_scale, max_scale_w, max_scale_h))

    ch = max(14, round(base_ch * hi_scale))
    reg_font, bold_font, text_baseline_y = _load_mono_fonts(
        ch, cell_height_pct, term_font_path, _scene_has_bold(scene),
    )
    try:
        m_adv = round(reg_font.getlength("M"))
    except Exception:
        m_adv = round(base_cw * hi_scale)
    cw = max(round(base_cw * hi_scale), m_adv, 6)
    eff_tm = TermMetrics(rows=tm.rows, cols=tm.cols, cw=cw, ch=ch, is_kitty=tm.is_kitty)
    glyph_br = BASELINE_RATIO if baseline_ratio is None else baseline_ratio

    upgraded_glyphs: dict[int, RenderedGlyph] = {}
    ratio_hints: dict[int, float] = {}
    if renderer is not None and hi_scale > 1.01:
        upgraded_glyphs, ratio_hints = _upgrade_scene_glyphs(items, renderer, hi_scale, bg_hex)

    inline_cache: dict[int, tuple[Any, int, int]] = {}
    disp_cache: dict[int, tuple[Any, int, int]] = {}

    max_cols = 1
    total_rows = 0
    for item in items:
        if isinstance(item, DisplayRow):
            key = id(item)
            ug = upgraded_glyphs.get(key)
            is_local_img = item.spec is None and item.tikz_code is None
            rh = ratio_hints[key] if key in ratio_hints else (1.0 if is_local_img else hi_scale)
            prepared = _prepare_display_glyph(
                item, eff_tm, eff_tm.cols, img_mod, glyph=ug, ratio_hint=rh, hi_scale=hi_scale,
            )
            disp_cache[key] = prepared
            eff_indent = 0 if item.center else item.indent
            max_cols = max(max_cols, prepared[1] + eff_indent)
            total_rows += prepared[2]
        else:
            rcols = _inline_row_cols(
                item, ch, cw, img_mod, inline_cache,
                upgraded_glyphs=upgraded_glyphs, ratio_hints=ratio_hints, hi_scale=hi_scale,
            )
            max_cols = max(max_cols, rcols)
            total_rows += 1
    content_cols = max(1, max_cols)

    if total_rows <= 0:
        return None

    pad_x, pad_y = round(base_pad_x * hi_scale), round(base_pad_y * hi_scale)
    content_w = content_cols * cw
    content_h = total_rows * ch
    canvas_w = content_w + pad_x * 2
    canvas_h = content_h + pad_y * 2
    out_w = canvas_w + (round(32 * max(1.0, hi_scale)) * 2 if card else 0)
    out_h = canvas_h + (round(24 * max(1.0, hi_scale)) * 2 if card else 0)
    if out_w > MAX_COMPOSITE_WIDTH or out_h > MAX_COMPOSITE_HEIGHT:
        raise ValueError(
            f"composite PNG too large ({out_w}x{out_h}px; max {MAX_COMPOSITE_WIDTH}x{MAX_COMPOSITE_HEIGHT})"
        )

    eff_bg_hex = bg_hex if bg_hex is not None else (DEFAULT_LIGHT_BG if is_dark_hex(fg) else theme["BG"])
    dark_bg = is_dark_hex(eff_bg_hex)
    base_bg_rgb = hex_to_rgb(eff_bg_hex)
    default_fg_rgb = hex_to_rgb(fg)

    canvas = img_mod.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0) if card else (*base_bg_rgb, 255))
    draw = draw_mod.Draw(canvas)

    y = pad_y
    for item in items:
        if isinstance(item, DisplayRow):
            im, ic, ir = disp_cache[id(item)]
            _draw_display_row(canvas, draw, item, pad_x, content_cols, y, cw, ch, im, ic, ir)
            y += ir * ch
        else:
            _draw_inline_row(
                canvas, draw, item, pad_x, y, cw, ch, text_baseline_y, glyph_br,
                default_fg_rgb, base_bg_rgb, dark_bg, reg_font, bold_font, inline_cache,
                upgraded_glyphs=upgraded_glyphs,
            )
            y += ch

    out_im = _make_card(img_mod, draw_mod, canvas, eff_bg_hex, theme, scale=hi_scale) if card else canvas
    return _encode_png(out_im)


def copy_scene_to_clipboard(
    scene: DocumentScene,
    tm: TermMetrics,
    theme: dict[str, str],
    *,
    fg: str,
    bg_hex: str | None = None,
    card: bool = False,
    baseline_ratio: float | None = None,
    term_font_path: str | None = None,
    cell_height_pct: float = 100.0,
    renderer: RemoteRenderer | None = None,
    scale: float | None = None,
) -> tuple[bool, str]:
    """Render `scene` to a high-DPI composite PNG and copy it to the clipboard."""
    try:
        png = render_scene_png(
            scene, tm, theme, fg=fg, bg_hex=bg_hex, card=card,
            baseline_ratio=baseline_ratio,
            term_font_path=term_font_path,
            cell_height_pct=cell_height_pct,
            renderer=renderer,
            scale=scale,
        )
    except ValueError as exc:
        return False, str(exc)
    if png is None:
        return False, "nothing to copy"
    if copy_png_to_clipboard(png):
        return True, "Copied PNG to clipboard"
    return False, "wl-copy/xclip failed"


def export_scene(
    prog: str,
    scene: DocumentScene,
    tm: TermMetrics,
    theme: dict[str, str],
    *,
    fg: str,
    bg_hex: str | None = None,
    card: bool = False,
    renderer: RemoteRenderer | None = None,
    out_path: Path | None = None,
    copy: bool = False,
) -> bool:
    """Render `scene` once and write to `out_path` and/or copy to clipboard. Returns True on error."""
    if out_path is None and not copy:
        return False
    if out_path is not None and out_path.suffix.lower() not in ("", ".png"):
        sys.stderr.write(f"{prog}: unsupported output format {out_path.suffix!r} (expected .png)\n")
        return True
    font_path = renderer.optical.term_path if renderer is not None else None
    cell_pct = renderer.optical.cell_height_pct if renderer is not None else 100.0
    baseline_ratio = renderer.baseline_ratio if renderer is not None else None
    try:
        png = render_scene_png(
            scene, tm, theme, fg=fg, bg_hex=bg_hex, card=card,
            baseline_ratio=baseline_ratio,
            term_font_path=font_path,
            cell_height_pct=cell_pct,
            renderer=renderer,
        )
    except ValueError as exc:
        sys.stderr.write(f"{prog}: {exc}\n")
        return True
    if png is None:
        sys.stderr.write(f"{prog}: nothing to {'save' if out_path is not None else 'copy'}\n")
        return True

    had_err = False
    if out_path is not None:
        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(png)
            if not copy:
                sys.stderr.write(f"Saved {out_path}\n")
        except OSError as exc:
            sys.stderr.write(f"{prog}: failed to write {out_path}: {exc}\n")
            had_err = True
    if copy:
        if copy_png_to_clipboard(png):
            sys.stderr.write("Copied PNG to clipboard\n")
        else:
            sys.stderr.write(f"{prog}: wl-copy/xclip failed\n")
            had_err = True
    return had_err
