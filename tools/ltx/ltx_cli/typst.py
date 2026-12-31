"""Typst math and snippet scanning, compilation, caching, and export."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ltx_cli.constants import CACHE_DIR, DEFAULT_ACCENT, DEFAULT_BG, DEFAULT_BORDER, DEFAULT_FG, DEFAULT_FG_DARK, MAX_INLINE_MATH_LEN
from ltx_cli.layout import _make_card, apply_stroke_weight, get_pil
from ltx_cli.render_client import RenderedGlyph
from ltx_cli.scanner import (
    _BLANK_LINE_RE,
    _CURRENCY_NUM_ONLY_RE,
    _CURRENCY_PREFIX_RE,
    _CURRENCY_RE,
    _MATH_AFTER_NUM_RE,
    FencedDiagramSpan,
    MathSpan,
    _annotate_whole_lines,
    _clean_multiline_math,
    _fence_body,
    _fence_lang,
    _find_closing_double_dollar,
    _find_fence_close,
    _find_fence_open,
    _skip_inline_code,
    is_escaped,
)
from ltx_cli.theme import hex_to_rgb, is_dark_hex, load_theme

_TYPST_CACHE_VERSION = 3
_FENCED_TYPST_LANGS = frozenset({"typst", "typ"})
_IMG_CACHE_DIR = CACHE_DIR / "img"
_TYPST_EXPORT_DIR = CACHE_DIR / "renders"
_TYPST_PREAMBLE_HEAD_RE = re.compile(r"^#(?:let\s+|import\s+|show\s+|set\s+math\.)")
_TYPST_EQ_LABEL_RE = re.compile(r"(\$\s[^\n$]+?\s\$|\$\s*\n[\s\S]*?\n\s*\$)[ \t]*<(eq:[A-Za-z0-9_:-]+)>")
_TYPST_EQ_REF_RE = re.compile(r"@(eq:[A-Za-z0-9_:-]+)\b")
_TYPST_IMPORT_FILE_RE = re.compile(r'^\s*#(?:import|include)\s+"([^"]+)"', re.M)


@dataclass(frozen=True)
class TypstSpec:
    expr: str
    display: bool
    dpi: int
    fg: str
    is_snippet: bool = False
    preamble_hash: str = "default"
    theme_sig: str = ""
    root_sig: str = ""


def find_typst() -> str | None:
    return shutil.which("typst")


def typst_theme_sig(theme: dict[str, str] | None = None) -> str:
    pal = theme if theme is not None else load_theme()
    payload = "|".join(
        pal.get(k, d)
        for k, d in (
            ("BG", DEFAULT_BG),
            ("ACCENT", DEFAULT_ACCENT),
            ("FG_DARK", DEFAULT_FG_DARK),
            ("BG_SELECTED", DEFAULT_BORDER),
        )
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


def typst_spec_key(spec: TypstSpec) -> str:
    payload = (
        f"typ-v{_TYPST_CACHE_VERSION}|{spec.display}|{spec.is_snippet}|{spec.dpi}|"
        f"{spec.fg}|{spec.preamble_hash}|{spec.theme_sig}|{spec.root_sig}|{spec.expr}"
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def strip_outer_typst_delims(expr: str) -> tuple[str, bool | None]:
    """If expr is a single wrapped Typst `$...$` / `$ ... $` (or `$$...$$`), return (inner, forced_display)."""
    s = expr.strip()
    if s.startswith("$$") and s.endswith("$$") and len(s) > 4:
        if _find_closing_double_dollar(s, 2) == len(s) - 2:
            return s[2:-2].strip(), True
    if s.startswith("$") and s.endswith("$") and len(s) > 2 and not s.startswith("$$"):
        if not is_escaped(s, len(s) - 1):
            raw_inner = s[1:-1]
            if not any(ch == "$" and not is_escaped(raw_inner, idx) for idx, ch in enumerate(raw_inner)):
                is_disp = raw_inner[0].isspace() and raw_inner[-1].isspace()
                return raw_inner.strip(), is_disp
    return s, None


def _skip_typst_line_comment(plain: str, i: int) -> int:
    nl = plain.find("\n", i + 2)
    return len(plain) if nl == -1 else nl


def _skip_typst_block_comment(plain: str, i: int) -> int:
    depth = 1
    pos = i + 2
    n = len(plain)
    while pos < n and depth > 0:
        if plain.startswith("/*", pos):
            depth += 1
            pos += 2
        elif plain.startswith("*/", pos):
            depth -= 1
            pos += 2
        else:
            pos += 1
    return pos


def _typst_preamble_stmt_end(text: str, start: int) -> int:
    """Advance past a Typst `#let`/`#import`/`#show`/`#set` statement, balancing brackets safely."""
    n = len(text)
    i = start
    balance = 0
    while i < n:
        ch = text[i]
        if ch == "\n":
            i += 1
            if balance <= 0:
                return i
            continue
        if ch == "/" and i + 1 < n:
            if text[i + 1] == "/":
                i = _skip_typst_line_comment(text, i)
                continue
            if text[i + 1] == "*":
                i = _skip_typst_block_comment(text, i)
                continue
        if ch == '"':
            i += 1
            while i < n:
                if text[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if text[i] == '"':
                    i += 1
                    break
                i += 1
            continue
        if ch == "`" and not is_escaped(text, i):
            i = _skip_inline_code(text, i, stop_at_blank=False)
            continue
        if ch in "({[":
            balance += 1
        elif ch in ")}]":
            balance = max(0, balance - 1)
        i += 1
    return n


def _scan_typst_dollar(plain: str, i: int) -> tuple[MathSpan | None, int]:
    n = len(plain)
    j = i
    while j < n and plain[j] == "$":
        j += 1
    dlen = j - i
    if dlen == 2:
        # Also accept `$$...$$` for convenience in mixed markdown.
        k = _find_closing_double_dollar(plain, j)
        if k != -1:
            inner = _clean_multiline_math(plain, i, plain[j:k])
            if inner:
                return MathSpan(i, k + 2, inner, display=True), k + 2
        return None, j
    if dlen != 1 or j >= n:
        return None, j

    starts_ws = plain[j].isspace()
    is_currency_like = (not starts_ws) and bool(_CURRENCY_RE.match(plain, j))

    limit = min(n, j + MAX_INLINE_MATH_LEN)
    blank = _BLANK_LINE_RE.search(plain, j, limit)
    if blank:
        limit = blank.start()

    k = j
    found = -1
    while k < limit:
        if plain[k] == "`":
            break
        if plain[k] == "$" and not is_escaped(plain, k):
            if k + 1 < n and (plain[k + 1] == "$" or plain[k + 1].isdigit()):
                break
            ends_ws = k > j and plain[k - 1].isspace()
            # In Typst, block math uses whitespace inside BOTH delimiters (`$ ... $`).
            # Reject asymmetric inline closing space (`$x $`) unless it opened with whitespace too.
            if ends_ws and not starts_ws:
                break
            found = k
            break
        k += 1

    if found != -1:
        raw_inner = plain[j:found]
        is_disp = starts_ws and (found > j and plain[found - 1].isspace())
        inner = _clean_multiline_math(plain, i, raw_inner) if is_disp else raw_inner.strip()
        if not inner:
            return None, j
        if not is_disp:
            if inner.isdigit() or _CURRENCY_NUM_ONLY_RE.fullmatch(inner):
                return None, j
            if is_currency_like:
                pm = _CURRENCY_PREFIX_RE.match(plain, j)
                if not pm or not _MATH_AFTER_NUM_RE.match(plain, pm.end()):
                    return None, j
        return MathSpan(i, found + 1, inner, display=is_disp), found + 1
    return None, j


def scan_typst_math(plain: str, *, skip_comments: bool = False) -> list[MathSpan]:
    """Scan plain text for Typst inline (`$x$`) and display (`$ x $`) math spans."""
    spans: list[MathSpan] = []
    n = len(plain)
    i = 0
    at_line_start = True

    while i < n:
        ch = plain[i]
        if ch == "\n":
            at_line_start = True
            i += 1
            continue

        if at_line_start:
            fence = _find_fence_open(plain, i)
            if fence is not None:
                fc, count, body_start = fence
                i = _find_fence_close(plain, body_start, fc, count)
                at_line_start = True
                continue
            if skip_comments:
                # Skip `#let`/`#import`/`#show`/`#set math.` preamble definition lines (including balanced multi-line defs)
                # so parameter placeholders like `#let inner(u, v) = $chevron.l #u, #v chevron.r$` aren't compiled as standalone math.
                nl = plain.find("\n", i)
                line_end = n if nl == -1 else nl + 1
                stripped = plain[i:line_end].strip()
                if _TYPST_PREAMBLE_HEAD_RE.match(stripped):
                    i = _typst_preamble_stmt_end(plain, i)
                    at_line_start = True
                    continue
        if ch not in (" ", "\t"):
            at_line_start = False

        if skip_comments and ch == "/" and i + 1 < n:
            if plain[i + 1] == "/":
                i = _skip_typst_line_comment(plain, i)
                continue
            if plain[i + 1] == "*":
                i = _skip_typst_block_comment(plain, i)
                continue

        if ch == "`" and not is_escaped(plain, i):
            i = _skip_inline_code(plain, i, stop_at_blank=True)
            continue

        if ch == "$" and not is_escaped(plain, i):
            span, i = _scan_typst_dollar(plain, i)
            if span is not None:
                spans.append(span)
            continue

        i += 1

    return _annotate_whole_lines(plain, spans)


def scan_fenced_typst(plain: str) -> list[FencedDiagramSpan]:
    """Find fenced ```typst / ```typ blocks outside other fences."""
    found: list[FencedDiagramSpan] = []
    n = len(plain)
    pos = 0
    while pos < n:
        fence = _find_fence_open(plain, pos)
        if fence is not None:
            fc, count, body_start = fence
            close_end = _find_fence_close(plain, body_start, fc, count)
            lang = _fence_lang(plain, pos, body_start, fc)
            if lang in _FENCED_TYPST_LANGS:
                body = _fence_body(plain, body_start, close_end, fc, count)
                if body:
                    span_end = close_end - 1 if close_end > pos and plain[close_end - 1] == "\n" else close_end
                    found.append(FencedDiagramSpan(pos, span_end, body, lang, replace=True))
            pos = close_end
            continue
        nl = plain.find("\n", pos)
        pos = n if nl == -1 else nl + 1
    return found


def _theme_bindings(fg: str, theme: dict[str, str] | None) -> str:
    pal = theme if theme is not None else load_theme()
    bg = pal.get("BG", DEFAULT_BG)
    acc = pal.get("ACCENT", DEFAULT_ACCENT)
    dim = pal.get("FG_DARK", DEFAULT_FG_DARK)
    border = pal.get("BG_SELECTED", DEFAULT_BORDER)
    return (
        f'#let ltxfg = rgb("{fg}")\n'
        f'#let ltxbg = rgb("{bg}")\n'
        f'#let ltxaccent = rgb("{acc}")\n'
        f'#let ltxdim = rgb("{dim}")\n'
        f'#let ltxborder = rgb("{border}")\n'
    )


def _format_typst_math(expr: str, display: bool, *, fg: str = DEFAULT_FG, measure_baseline: bool = False) -> str:
    body = expr.strip()
    if display:
        return f"$ {body} $"
    if measure_baseline:
        # Render a tiny baseline-anchored probe to the right of the equation (separated by an 8pt gap)
        # so exact sub-cell baseline Y is measured in a single `typst compile` invocation.
        return f'#box(${body}$)#h(8pt)#box(width: 2pt, height: 1pt, fill: rgb("{fg}"))'
    return f"${body}$"


def find_project_preamble_path(start_dir: Path | None, filename: str) -> tuple[Path | None, str]:
    """Walk upward from `start_dir` for `filename`, falling back to `~/.config/ltx/<filename>`."""
    home = Path.home().resolve()
    if start_dir is not None:
        cur = start_dir.resolve()
        for _ in range(12):
            cand = cur / filename
            if cand.is_file():
                try:
                    return cand, cand.read_text(encoding="utf-8", errors="replace").strip()
                except OSError:
                    break
            if cur == home or cur.parent == cur:
                break
            cur = cur.parent
    cfg_cand = home / ".config" / "ltx" / filename
    if cfg_cand.is_file():
        try:
            return cfg_cand, cfg_cand.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            pass
    return None, ""


def find_project_preamble(start_dir: Path | None, filename: str) -> str:
    """Walk upward from `start_dir` for `filename`, falling back to `~/.config/ltx/<filename>`."""
    _, content = find_project_preamble_path(start_dir, filename)
    return content


def resolve_typst_preamble(
    base_dir: Path | None,
    text: str = "",
    *,
    extra_preamble: str = "",
    extract_local: bool = False,
) -> tuple[str, str]:
    """Combine project `preamble.typ`, CLI `-p` preamble, and optional document defs; return (text, hash)."""
    parts = [find_project_preamble(base_dir, "preamble.typ")]
    if extra_preamble.strip():
        parts.append(extra_preamble.strip())
    if extract_local and text:
        parts.append(extract_typst_preamble(text))
    combined = "\n".join(p for p in parts if p)
    p_hash = hashlib.sha256(combined.encode("utf-8")).hexdigest()[:16] if combined else "default"
    return combined, p_hash


def extract_typst_preamble(text: str, *, max_lines: int | None = None) -> str:
    """Extract `#let`, `#import`, `#show`, and `#set math.` definitions from a `.typ` document."""
    src = text.replace("\r\n", "\n").replace("\r", "\n")
    if max_lines is not None:
        src = "\n".join(src.splitlines()[:max_lines])
    out: list[str] = []
    n = len(src)
    i = 0
    while i < n:
        fence = _find_fence_open(src, i)
        if fence is not None:
            fc, count, body_start = fence
            i = _find_fence_close(src, body_start, fc, count)
            continue
        nl = src.find("\n", i)
        line_end = n if nl == -1 else nl + 1
        line = src[i:line_end]
        stripped = line.strip()
        if not stripped or stripped.startswith("//"):
            i = line_end
            continue
        if stripped.startswith("/*"):
            start_cm = src.find("/*", i, line_end)
            i = _skip_typst_block_comment(src, start_cm)
            nl2 = src.find("\n", i)
            i = n if nl2 == -1 else nl2 + 1
            continue
        if _TYPST_PREAMBLE_HEAD_RE.match(stripped):
            end = _typst_preamble_stmt_end(src, i)
            out.append(src[i:end].rstrip("\n"))
            i = end
            continue
        i = line_end
    return "\n".join(out)


def _strip_typst_comments_and_raw(src: str) -> str:
    """Replace Typst comments and raw code blocks with spaces (same length) for safe directive checks."""
    out: list[str] = []
    n = len(src)
    i = 0
    at_line_start = True
    while i < n:
        ch = src[i]
        if ch == "\n":
            out.append("\n")
            at_line_start = True
            i += 1
            continue
        if at_line_start:
            fence = _find_fence_open(src, i)
            if fence is not None:
                fc, count, body_start = fence
                end = _find_fence_close(src, body_start, fc, count)
                out.append("".join("\n" if c == "\n" else " " for c in src[i:end]))
                i = end
                at_line_start = True
                continue
        if ch not in (" ", "\t"):
            at_line_start = False
        if ch == "/" and i + 1 < n:
            if src[i + 1] == "/":
                end = _skip_typst_line_comment(src, i)
                out.append(" " * (end - i))
                i = end
                continue
            if src[i + 1] == "*":
                end = _skip_typst_block_comment(src, i)
                out.append("".join("\n" if c == "\n" else " " for c in src[i:end]))
                i = end
                continue
        if ch == "`" and not is_escaped(src, i):
            end = _skip_inline_code(src, i, stop_at_blank=True)
            out.append("".join("\n" if c == "\n" else " " for c in src[i:end]))
            i = end
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _has_typst_import_of(src: str, filename: str) -> bool:
    cleaned = _strip_typst_comments_and_raw(src)
    for m in _TYPST_IMPORT_FILE_RE.finditer(cleaned):
        if Path(m.group(1)).name == filename:
            return True
    return False


def _transform_typst_outside_code_and_comments(src: str, fn: Any) -> str:
    """Apply `fn(segment)` only to live Typst source outside fences, inline code, and comments."""
    out: list[str] = []
    n = len(src)
    i = 0
    seg_start = 0
    at_line_start = True

    def _flush(up_to: int) -> None:
        if up_to > seg_start:
            out.append(fn(src[seg_start:up_to]))

    while i < n:
        ch = src[i]
        if ch == "\n":
            at_line_start = True
            i += 1
            continue
        if at_line_start:
            fence = _find_fence_open(src, i)
            if fence is not None:
                _flush(i)
                fc, count, body_start = fence
                end = _find_fence_close(src, body_start, fc, count)
                out.append(src[i:end])
                i = seg_start = end
                at_line_start = True
                continue
        if ch not in (" ", "\t"):
            at_line_start = False
        if ch == "/" and i + 1 < n:
            if src[i + 1] == "/":
                _flush(i)
                end = _skip_typst_line_comment(src, i)
                out.append(src[i:end])
                i = seg_start = end
                continue
            if src[i + 1] == "*":
                _flush(i)
                end = _skip_typst_block_comment(src, i)
                out.append(src[i:end])
                i = seg_start = end
                continue
        if ch == "`" and not is_escaped(src, i):
            end = _skip_inline_code(src, i, stop_at_blank=True)
            if end > i and src[end - 1] == "`":
                _flush(i)
                out.append(src[i:end])
                i = seg_start = end
                continue
            i = end
            continue
        i += 1
    _flush(n)
    return "".join(out)


def resolve_typst_eq_refs(text: str) -> str:
    """Number Typst display equations tagged `<eq:...>` and resolve `@eq:...` references."""
    norm = text.replace("\r\n", "\n").replace("\r", "\n")
    if "<eq:" not in norm:
        return norm
    labels: dict[str, int] = {}
    counter = 0

    def _tag(m: re.Match[str]) -> str:
        nonlocal counter
        eq, lbl = m.group(1), m.group(2)
        if lbl not in labels:
            counter += 1
            labels[lbl] = counter
        return f"{eq}  ({labels[lbl]})"

    out = _transform_typst_outside_code_and_comments(norm, lambda seg: _TYPST_EQ_LABEL_RE.sub(_tag, seg))
    if not labels:
        return norm
    return _transform_typst_outside_code_and_comments(
        out,
        lambda seg: _TYPST_EQ_REF_RE.sub(lambda m: f"({labels[m.group(1)]})" if m.group(1) in labels else m.group(0), seg),
    )


def build_typst_doc(
    expr: str,
    *,
    display: bool,
    fg: str,
    is_snippet: bool = False,
    preamble: str = "",
    theme: dict[str, str] | None = None,
    measure_baseline: bool = False,
) -> str:
    """Build a standalone Typst source document with transparent background and theme color."""
    margin = "4pt" if is_snippet else ("2pt" if display else "4pt")
    head = (
        f"#set page(width: auto, height: auto, margin: {margin}, fill: none)\n"
        f'#set text(fill: rgb("{fg}"), size: 11pt)\n'
    )
    if is_snippet:
        head += _theme_bindings(fg, theme)
    if preamble.strip():
        head += preamble.strip() + "\n"
    if is_snippet:
        return head + expr.strip() + "\n"
    return head + _format_typst_math(expr, display, fg=fg, measure_baseline=measure_baseline) + "\n"


def _atomic_tmp(path: Path) -> Path:
    return path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")


def _atomic_save_png(im: Any, out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = _atomic_tmp(out_path)
    try:
        im.save(tmp, format="PNG", compress_level=1, optimize=False)
        os.replace(tmp, out_path)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _atomic_write_text(text: str, out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = _atomic_tmp(out_path)
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, out_path)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _crop_and_save_png(raw_png: bytes, out_path: Path, *, pad: int = 1) -> tuple[int, int]:
    import io

    img_mod, _ = get_pil()
    with img_mod.open(io.BytesIO(raw_png)) as raw_im:
        im = raw_im.convert("RGBA") if raw_im.mode != "RGBA" else raw_im
        im.load()
    bbox = im.getbbox()
    if bbox:
        left, top, right, bottom = bbox
        left = max(0, left - pad)
        top = max(0, top - pad)
        right = min(im.width, right + pad)
        bottom = min(im.height, bottom + pad)
        im = im.crop((left, top, right, bottom))
    _atomic_save_png(im, out_path)
    return im.width, im.height


def _crop_inline_with_baseline(raw_png: bytes, out_path: Path, *, pad: int = 1) -> tuple[int, int, int, int, bool]:
    """Strip the rightmost baseline probe box, crop the equation, and return (w, h, height, depth, has_baseline)."""
    import io

    img_mod, _ = get_pil()
    with img_mod.open(io.BytesIO(raw_png)) as raw_im:
        im = raw_im.convert("RGBA") if raw_im.mode != "RGBA" else raw_im
        im.load()
    alpha = im.getchannel("A")
    w_all, h_all = im.size
    a_px = alpha.load()

    # Find rightmost non-empty column cluster (probe box) separated by an empty gap from equation ink.
    col_has_ink = [any(a_px[x, y] > 0 for y in range(h_all)) for x in range(w_all)]
    p_end = w_all - 1
    while p_end >= 0 and not col_has_ink[p_end]:
        p_end -= 1
    p_start = p_end
    while p_start >= 0 and col_has_ink[p_start]:
        p_start -= 1
    probe_left = p_start + 1

    has_baseline = False
    baseline_y = 0
    eq_right = w_all
    if p_end >= probe_left > 2:
        gap_end = probe_left - 1
        # Require both an empty gap strictly left of probe AND actual equation ink to the left of the gap.
        if not col_has_ink[gap_end] and any(col_has_ink[:gap_end]):
            probe_ys = [y for x in range(probe_left, p_end + 1) for y in range(h_all) if a_px[x, y] > 0]
            if probe_ys:
                baseline_y = max(probe_ys) + 1
                has_baseline = True
                eq_right = gap_end

    eq_im = im.crop((0, 0, max(1, eq_right), h_all))
    bbox = eq_im.getbbox()
    if bbox:
        left, top, right, bottom = bbox
        left = max(0, left - pad)
        top = max(0, top - pad)
        right = min(eq_im.width, right + pad)
        bottom = min(eq_im.height, bottom + pad)
        eq_im = eq_im.crop((left, top, right, bottom))
        if has_baseline:
            height = max(0, min(eq_im.height, baseline_y - top))
            depth = max(0, eq_im.height - height)
        else:
            height, depth = eq_im.height, 0
    else:
        has_baseline = False
        height, depth = eq_im.height, 0

    _atomic_save_png(eq_im, out_path)
    return eq_im.width, eq_im.height, height, depth, has_baseline


def _load_cached_glyphs(key: str, *, is_snippet: bool) -> list[RenderedGlyph] | None:
    if is_snippet:
        meta_path = _IMG_CACHE_DIR / f"typ_{key}.json"
        if not meta_path.is_file():
            return None
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            pages = meta.get("pages")
            if not isinstance(pages, list) or not pages:
                return None
            out: list[RenderedGlyph] = []
            for entry in pages:
                png_path = _IMG_CACHE_DIR / str(entry["file"])
                if not png_path.is_file():
                    return None
                w = int(entry["w"])
                h = int(entry["h"])
                out.append(RenderedGlyph(png_path=png_path, w=w, h=h, depth=0, height=h, has_baseline=False))
            return out
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
            return None

    png_path = _IMG_CACHE_DIR / f"typ_{key}.png"
    meta_path = _IMG_CACHE_DIR / f"typ_{key}.json"
    if not (png_path.is_file() and meta_path.is_file()):
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        w = int(meta["w"])
        h = int(meta["h"])
        depth = int(meta.get("depth", 0))
        height = int(meta.get("height", h))
        has_bl = bool(meta.get("has_baseline", False))
        return [RenderedGlyph(png_path=png_path, w=w, h=h, depth=depth, height=height, has_baseline=has_bl)]
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None


def _save_single_cache(key: str, raw_png: bytes, *, pad: int = 1, measure_baseline: bool = False) -> RenderedGlyph:
    png_path = _IMG_CACHE_DIR / f"typ_{key}.png"
    meta_path = _IMG_CACHE_DIR / f"typ_{key}.json"
    if measure_baseline:
        w, h, height, depth, has_bl = _crop_inline_with_baseline(raw_png, png_path, pad=pad)
    else:
        w, h = _crop_and_save_png(raw_png, png_path, pad=pad)
        height, depth, has_bl = h, 0, False
    _atomic_write_text(
        json.dumps({"w": w, "h": h, "depth": depth, "height": height, "has_baseline": has_bl}),
        meta_path,
    )
    return RenderedGlyph(png_path=png_path, w=w, h=h, depth=depth, height=height, has_baseline=has_bl)


def _save_snippet_cache(key: str, raw_pages: list[bytes]) -> list[RenderedGlyph]:
    glyphs: list[RenderedGlyph] = []
    manifest_pages: list[dict[str, object]] = []
    for idx, raw_png in enumerate(raw_pages):
        fname = f"typ_{key}_p{idx}.png"
        png_path = _IMG_CACHE_DIR / fname
        w, h = _crop_and_save_png(raw_png, png_path, pad=2)
        manifest_pages.append({"file": fname, "w": w, "h": h})
        glyphs.append(RenderedGlyph(png_path=png_path, w=w, h=h, depth=0, height=h, has_baseline=False))
    meta_path = _IMG_CACHE_DIR / f"typ_{key}.json"
    _atomic_write_text(json.dumps({"pages": manifest_pages}), meta_path)
    return glyphs


def _run_typst_compile(
    typst_bin: str,
    src: str,
    dpi: int,
    out_target: str,
    *,
    root: Path | None = None,
) -> tuple[bool, bytes, str]:
    cmd = [typst_bin, "compile", "-f", "png", "--ppi", str(max(36, min(600, dpi)))]
    if root is not None:
        cmd.extend(["--root", str(root)])
    cmd.extend(["-", out_target])
    try:
        res = subprocess.run(cmd, input=src.encode("utf-8"), capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, b"", str(exc)
    if res.returncode != 0:
        err = res.stderr.decode("utf-8", errors="replace").strip() or f"typst failed (code {res.returncode})"
        return False, b"", err
    return True, res.stdout, ""


def _compile_single_math(
    typst_bin: str,
    spec: TypstSpec,
    key: str,
    *,
    preamble: str,
    theme: dict[str, str] | None,
) -> tuple[RenderedGlyph | None, str]:
    want_bl = not spec.display
    src = build_typst_doc(
        spec.expr, display=spec.display, fg=spec.fg, is_snippet=False,
        preamble=preamble, theme=theme, measure_baseline=want_bl,
    )
    ok, raw_png, err = _run_typst_compile(typst_bin, src, spec.dpi, "-")
    if not ok or not raw_png:
        return None, err or "typst produced no output"
    return _save_single_cache(key, raw_png, pad=1, measure_baseline=want_bl), ""


def _compile_math_group(
    typst_bin: str,
    items: list[tuple[str, TypstSpec]],
    dpi: int,
    fg: str,
    *,
    preamble: str,
    theme: dict[str, str] | None,
) -> tuple[dict[str, list[RenderedGlyph]], dict[str, str]]:
    out_g: dict[str, list[RenderedGlyph]] = {}
    out_e: dict[str, str] = {}
    if not items:
        return out_g, out_e
    if len(items) == 1:
        k, sp = items[0]
        gl, err = _compile_single_math(typst_bin, sp, k, preamble=preamble, theme=theme)
        if gl is not None:
            out_g[k] = [gl]
        else:
            out_e[k] = err
        return out_g, out_e

    head = (
        "#set page(width: auto, height: auto, margin: 4pt, fill: none)\n"
        f'#set text(fill: rgb("{fg}"), size: 11pt)\n'
    )
    if preamble.strip():
        head += preamble.strip() + "\n"
    pages = "\n#pagebreak()\n".join(
        _format_typst_math(sp.expr, sp.display, fg=fg, measure_baseline=(not sp.display))
        for _, sp in items
    )
    src = head + pages + "\n"

    with tempfile.TemporaryDirectory(prefix="ltx_typ_") as tmpdir:
        out_tmpl = str(Path(tmpdir) / "p_{p}.png")
        ok, _, _ = _run_typst_compile(typst_bin, src, dpi, out_tmpl)
        if ok:
            produced = sorted(
                Path(tmpdir).glob("p_*.png"),
                key=lambda p: int(p.stem.split("_")[1]),
            )
            if len(produced) == len(items):
                for (k, sp), p in zip(items, produced):
                    out_g[k] = [_save_single_cache(k, p.read_bytes(), pad=1, measure_baseline=(not sp.display))]
                return out_g, out_e

    # Fallback: compile individually so valid spans succeed and bad ones report their error.
    for k, sp in items:
        gl, err = _compile_single_math(typst_bin, sp, k, preamble=preamble, theme=theme)
        if gl is not None:
            out_g[k] = [gl]
        else:
            out_e[k] = err
    return out_g, out_e


def _compile_snippet(
    typst_bin: str,
    spec: TypstSpec,
    key: str,
    *,
    preamble: str,
    theme: dict[str, str] | None,
    base_dir: Path | None,
) -> tuple[list[RenderedGlyph] | None, str]:
    src = build_typst_doc(spec.expr, display=True, fg=spec.fg, is_snippet=True, preamble=preamble, theme=theme)
    with tempfile.TemporaryDirectory(prefix="ltx_typ_snip_") as tmpdir:
        out_tmpl = str(Path(tmpdir) / "p_{p}.png")
        ok, _, err = _run_typst_compile(typst_bin, src, spec.dpi, out_tmpl, root=base_dir)
        if not ok:
            return None, err or "typst snippet failed"
        produced = sorted(
            Path(tmpdir).glob("p_*.png"),
            key=lambda p: int(p.stem.split("_")[1]),
        )
        if not produced:
            return None, "typst produced no output"
        return _save_snippet_cache(key, [p.read_bytes() for p in produced]), ""


def render_typst_batch(
    specs: Sequence[TypstSpec],
    *,
    preamble: str = "",
    no_cache: bool = False,
    theme: dict[str, str] | None = None,
    base_dir: Path | None = None,
) -> tuple[dict[str, list[RenderedGlyph]], dict[str, str]]:
    """Compile a batch of Typst math expressions and/or snippets into cached PNG glyphs."""
    results: dict[str, list[RenderedGlyph]] = {}
    errors: dict[str, str] = {}
    if not specs:
        return results, errors

    missing_math: dict[tuple[int, str], list[tuple[str, TypstSpec]]] = {}
    missing_snippets: list[tuple[str, TypstSpec]] = []

    for sp in specs:
        key = typst_spec_key(sp)
        if key in results or key in errors:
            continue
        if not no_cache:
            cached = _load_cached_glyphs(key, is_snippet=sp.is_snippet)
            if cached is not None:
                results[key] = cached
                continue
        if sp.is_snippet:
            missing_snippets.append((key, sp))
        else:
            missing_math.setdefault((sp.dpi, sp.fg), []).append((key, sp))

    if not missing_math and not missing_snippets:
        return results, errors

    typst_bin = find_typst()
    if typst_bin is None:
        msg = "typst executable not found"
        for items in missing_math.values():
            for k, _ in items:
                errors[k] = msg
        for k, _ in missing_snippets:
            errors[k] = msg
        return results, errors

    for (dpi, fg), items in missing_math.items():
        g_map, e_map = _compile_math_group(typst_bin, items, dpi, fg, preamble=preamble, theme=theme)
        results.update(g_map)
        errors.update(e_map)

    for k, sp in missing_snippets:
        gl_list, err = _compile_snippet(typst_bin, sp, k, preamble=preamble, theme=theme, base_dir=base_dir)
        if gl_list is not None:
            results[k] = gl_list
        else:
            errors[k] = err

    return results, errors


def _postprocess_typst_glyph(
    glyph: RenderedGlyph,
    key: str,
    page_idx: int,
    *,
    bg: str | None,
    card: bool,
    weight: float,
    theme: dict[str, str] | None,
) -> Path:
    if not bg and not card and abs(weight - 1.0) < 0.01:
        return glyph.png_path

    img_mod, draw_mod = get_pil()
    pal = theme if theme is not None else load_theme()
    with img_mod.open(glyph.png_path) as raw_im:
        im = raw_im.convert("RGBA") if raw_im.mode != "RGBA" else raw_im
        im.load()
    if abs(weight - 1.0) >= 0.01:
        im = apply_stroke_weight(im, weight)
    if card:
        out_im = _make_card(img_mod, draw_mod, im, bg, pal, scale=1.0)
    elif bg is not None:
        p = 20
        canvas = img_mod.new("RGBA", (im.width + p * 2, im.height + p * 2), (*hex_to_rgb(bg), 255))
        canvas.alpha_composite(im, (p, p))
        out_im = canvas
    else:
        p = 8
        canvas = img_mod.new("RGBA", (im.width + p * 2, im.height + p * 2), (0, 0, 0, 0))
        canvas.alpha_composite(im, (p, p))
        out_im = canvas

    _TYPST_EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    tsig = typst_theme_sig(pal) if card else ""
    exp_key = hashlib.sha256(f"{key}|{page_idx}|{bg}|{card}|{weight:.3f}|{tsig}".encode("utf-8")).hexdigest()[:24]
    out_path = _TYPST_EXPORT_DIR / f"typ_{exp_key}.png"
    _atomic_save_png(out_im, out_path)
    return out_path


def render_typst_export_pages(
    expr: str,
    *,
    display: bool,
    dpi: int,
    fg: str = DEFAULT_FG,
    bg: str | None = None,
    card: bool = False,
    weight: float = 1.0,
    theme: dict[str, str] | None = None,
    preamble: str = "",
    is_snippet: bool = False,
    no_cache: bool = False,
    base_dir: Path | None = None,
) -> tuple[list[Path], str | None]:
    """Render a Typst expression or multi-page snippet to export PNG path(s)."""
    p_hash = hashlib.sha256(preamble.strip().encode("utf-8")).hexdigest()[:16] if preamble.strip() else "default"
    tsig = typst_theme_sig(theme) if is_snippet else ""
    rsig = str(base_dir.resolve()) if (is_snippet and base_dir is not None) else ""
    spec = TypstSpec(
        expr=expr,
        display=display,
        dpi=dpi,
        fg=fg,
        is_snippet=is_snippet,
        preamble_hash=p_hash,
        theme_sig=tsig,
        root_sig=rsig,
    )
    key = typst_spec_key(spec)
    glyphs, errors = render_typst_batch([spec], preamble=preamble, no_cache=no_cache, theme=theme, base_dir=base_dir)
    gl_list = glyphs.get(key)
    if not gl_list:
        return [], errors.get(key, "typst render failed")
    paths = [
        _postprocess_typst_glyph(gl, key, idx, bg=bg, card=card, weight=weight, theme=theme)
        for idx, gl in enumerate(gl_list)
    ]
    return paths, None


def render_typst_export(
    expr: str,
    *,
    display: bool,
    dpi: int,
    fg: str = DEFAULT_FG,
    bg: str | None = None,
    card: bool = False,
    weight: float = 1.0,
    theme: dict[str, str] | None = None,
    preamble: str = "",
    is_snippet: bool = False,
    no_cache: bool = False,
    base_dir: Path | None = None,
) -> tuple[Path | None, str | None]:
    """Render a single Typst expression or snippet to an export PNG (optional bg/card)."""
    paths, err = render_typst_export_pages(
        expr,
        display=display,
        dpi=dpi,
        fg=fg,
        bg=bg,
        card=card,
        weight=weight,
        theme=theme,
        preamble=preamble,
        is_snippet=is_snippet,
        no_cache=no_cache,
        base_dir=base_dir,
    )
    if not paths:
        return None, err
    return paths[0], None


def compile_typst_pdf(src_path: Path, out_pdf: Path, *, root: Path | None = None) -> tuple[bool, str]:
    """Compile a `.typ` note file directly to a printable PDF handout (auto-including shared `preamble.typ`)."""
    typst_bin = find_typst()
    if typst_bin is None:
        return False, "typst executable not found"
    try:
        src_resolved = src_path.resolve()
        src_text = src_resolved.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return False, f"cannot read {src_path}: {exc}"
    try:
        out_pdf.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return False, f"cannot create output directory {out_pdf.parent}: {exc}"

    preamble_path, shared = find_project_preamble_path(src_resolved.parent, "preamble.typ")
    prelude_parts: list[str] = []
    if shared and (preamble_path is None or preamble_path.resolve() != src_resolved):
        if not _has_typst_import_of(src_text, "preamble.typ"):
            prelude_parts.append(shared)
    if (
        _TYPST_EQ_REF_RE.search(_strip_typst_comments_and_raw(src_text))
        and "math.equation(numbering" not in src_text
        and "math.equation(numbering" not in shared
    ):
        prelude_parts.append('#set math.equation(numbering: "(1)")')

    eff_root = root.resolve() if root is not None else src_resolved.parent
    if preamble_path is not None:
        try:
            common = Path(os.path.commonpath([eff_root, src_resolved.parent, preamble_path.resolve().parent]))
            eff_root = common
        except ValueError:
            pass

    tmp_src: Path | None = None
    use_stdin = False
    if prelude_parts:
        combined_src = "\n".join(prelude_parts) + "\n" + src_text
        cand = src_resolved.parent / f".ltx_pdf_{os.getpid()}_{threading.get_ident()}.typ"
        try:
            cand.write_text(combined_src, encoding="utf-8")
            tmp_src = cand
        except OSError:
            use_stdin = True
    else:
        combined_src = src_text

    cmd = [typst_bin, "compile", "--format", "pdf", "--root", str(eff_root)]
    if tmp_src is not None:
        cmd.extend([str(tmp_src), str(out_pdf)])
    elif use_stdin:
        cmd.extend(["-", str(out_pdf)])
    else:
        cmd.extend([str(src_resolved), str(out_pdf)])

    try:
        res = subprocess.run(
            cmd,
            input=combined_src.encode("utf-8") if use_stdin else None,
            capture_output=True,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    finally:
        if tmp_src is not None:
            try:
                tmp_src.unlink(missing_ok=True)
            except OSError:
                pass
    if res.returncode != 0:
        err = res.stderr.decode("utf-8", errors="replace").strip() if isinstance(res.stderr, bytes) else (res.stderr or "").strip()
        return False, err or f"typst failed (code {res.returncode})"
    return True, ""


def run_typst_worker(
    *,
    extra_preamble_path: Path | None = None,
    no_cache: bool = False,
    default_weight: float | None = None,
) -> int:
    """Run an NDJSON stdio worker serving `ping` and `typst` requests for `ltx.nvim`."""
    import sys

    from ltx_cli.theme import normalize_hex

    out_stream = sys.stdout.buffer

    def send(payload: dict[str, object]) -> None:
        raw = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        out_stream.write(raw)
        out_stream.flush()

    base_preamble = ""
    if extra_preamble_path is not None:
        try:
            base_preamble = extra_preamble_path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            base_preamble = ""

    try:
        for raw_line in sys.stdin.buffer:
            text = raw_line.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            try:
                msg = json.loads(text)
            except json.JSONDecodeError:
                send({"id": None, "ok": False, "error": "parse error"})
                continue
            if not isinstance(msg, dict):
                send({"id": None, "ok": False, "error": "invalid request"})
                continue
            req_id = msg.get("id")
            op = msg.get("op")
            if op == "ping":
                send({"id": req_id, "ok": True})
                continue
            if op != "typst":
                send({"id": req_id, "ok": False, "error": f"unknown op: {op}"})
                continue
            args = msg.get("args") if isinstance(msg.get("args"), dict) else {}
            code = args.get("code") if isinstance(args.get("code"), str) else args.get("expr")
            if not isinstance(code, str) or not code.strip():
                send({"id": req_id, "ok": False, "error": "missing typst code"})
                continue
            is_snippet = bool(args.get("snippet", False))
            if not is_snippet:
                stripped_code, forced_disp = strip_outer_typst_delims(code)
                code = stripped_code
                is_display = bool(args["display"]) if "display" in args else (True if forced_disp is None else forced_disp)
            else:
                is_display = True

            theme = load_theme()
            default_fg = theme.get("FG", DEFAULT_FG)
            card = bool(args.get("card", False))
            is_light = bool(args.get("light", False))
            bg_arg = args.get("bg")
            fg_arg = args.get("fg")
            try:
                bg = normalize_hex(bg_arg) if isinstance(bg_arg, str) and bg_arg.strip() else (
                    "#ffffff" if is_light else None
                )
                if isinstance(fg_arg, str) and fg_arg.strip():
                    fg = normalize_hex(fg_arg)
                elif is_light or (bg is not None and not is_dark_hex(bg)):
                    fg = "#1e1e2e"
                else:
                    fg = default_fg
            except ValueError as exc:
                send({"id": req_id, "ok": False, "error": str(exc)})
                continue

            raw_dpi = args.get("dpi")
            if isinstance(raw_dpi, (int, float)) and not isinstance(raw_dpi, bool) and math.isfinite(raw_dpi) and raw_dpi > 0:
                dpi = max(72, min(600, round(float(raw_dpi))))
            else:
                ch = args.get("cell_height")
                raw_scale = args.get("scale", 1.0)
                try:
                    scale = 1.0 if raw_scale is None else float(raw_scale)
                    if not math.isfinite(scale) or scale <= 0:
                        raise ValueError("scale must be a positive finite number")
                    scale = max(0.1, min(10.0, scale))
                except (TypeError, ValueError):
                    send({"id": req_id, "ok": False, "error": f"invalid scale: {raw_scale!r}"})
                    continue
                if isinstance(ch, (int, float)) and not isinstance(ch, bool) and math.isfinite(ch) and ch > 0:
                    factor = 6.5 if is_display else 5.2
                    dpi = max(72, min(600, round(factor * float(ch) * scale)))
                else:
                    dpi = max(72, min(600, round((240 if is_display else 180) * scale)))

            w_arg = args.get("weight")
            eff_weight = (
                float(w_arg)
                if isinstance(w_arg, (int, float)) and not isinstance(w_arg, bool) and math.isfinite(w_arg)
                else (default_weight if default_weight is not None else 1.0)
            )
            req_pre = args.get("preamble") if isinstance(args.get("preamble"), str) else ""
            preamble = "\n".join(p for p in (base_preamble, req_pre.strip()) if p)
            req_no_cache = bool(args.get("no_cache", no_cache))

            try:
                out_paths, err = render_typst_export_pages(
                    code,
                    display=is_display,
                    dpi=dpi,
                    fg=fg,
                    bg=bg,
                    card=card,
                    weight=eff_weight,
                    theme=theme,
                    preamble=preamble,
                    is_snippet=is_snippet,
                    no_cache=req_no_cache,
                )
            except Exception as exc:
                send({"id": req_id, "ok": False, "error": str(exc)})
                continue
            if not out_paths:
                send({"id": req_id, "ok": False, "error": err or "typst render failed"})
                continue
            try:
                img_mod, _ = get_pil()
                with img_mod.open(out_paths[0]) as im:
                    pw, ph = im.size
            except Exception as exc:
                send({"id": req_id, "ok": False, "error": f"failed reading rendered PNG: {exc}"})
                continue
            send({
                "id": req_id,
                "ok": True,
                "result": {
                    "path": str(out_paths[0]),
                    "paths": [str(p) for p in out_paths],
                    "width": pw,
                    "height": ph,
                    "dpi": dpi,
                },
            })
    except (KeyboardInterrupt, BrokenPipeError):
        return 0
    return 0
