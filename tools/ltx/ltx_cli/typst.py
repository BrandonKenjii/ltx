"""Typst math and snippet scanning, compilation, caching, and export."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ltx_cli.constants import CACHE_DIR, DEFAULT_ACCENT, DEFAULT_BG, DEFAULT_BORDER, DEFAULT_FG, DEFAULT_FG_DARK, MAX_INLINE_MATH_LEN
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
    _fence_body,
    _fence_lang,
    _find_fence_close,
    _find_fence_open,
    _skip_inline_code,
    is_escaped,
)
from ltx_cli.theme import hex_to_rgb, is_dark_hex, load_theme

_TYPST_CACHE_VERSION = 1
_FENCED_TYPST_LANGS = frozenset({"typst", "typ"})
_IMG_CACHE_DIR = CACHE_DIR / "img"
_TYPST_EXPORT_DIR = CACHE_DIR / "renders"


@dataclass(frozen=True)
class TypstSpec:
    expr: str
    display: bool
    dpi: int
    fg: str
    is_snippet: bool = False
    preamble_hash: str = "default"


def find_typst() -> str | None:
    return shutil.which("typst")


def typst_spec_key(spec: TypstSpec) -> str:
    payload = f"typ-v{_TYPST_CACHE_VERSION}|{spec.display}|{spec.is_snippet}|{spec.dpi}|{spec.fg}|{spec.preamble_hash}|{spec.expr}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def strip_outer_typst_delims(expr: str) -> tuple[str, bool | None]:
    """If expr is wrapped in Typst `$...$` / `$ ... $` (or `$$...$$`), return (inner, forced_display)."""
    s = expr.strip()
    if s.startswith("$$") and s.endswith("$$") and len(s) > 4:
        return s[2:-2].strip(), True
    if s.startswith("$") and s.endswith("$") and len(s) > 2:
        raw_inner = s[1:-1]
        if "$" not in raw_inner.replace(r"\$", ""):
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


def _scan_typst_dollar(plain: str, i: int) -> tuple[MathSpan | None, int]:
    n = len(plain)
    j = i
    while j < n and plain[j] == "$":
        j += 1
    dlen = j - i
    if dlen == 2:
        # Also accept `$$...$$` for convenience in mixed markdown.
        k = plain.find("$$", j)
        while k != -1 and (is_escaped(plain, k) or (k + 2 < n and plain[k + 2] == "$")):
            k = plain.find("$$", k + 2)
        if k != -1:
            inner = plain[j:k].strip()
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
        inner = raw_inner.strip()
        if not inner:
            return None, j
        is_disp = starts_ws and (found > j and plain[found - 1].isspace())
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


def _format_typst_math(expr: str, display: bool) -> str:
    body = expr.strip()
    return f"$ {body} $" if display else f"${body}$"


def build_typst_doc(
    expr: str,
    *,
    display: bool,
    fg: str,
    is_snippet: bool = False,
    preamble: str = "",
    theme: dict[str, str] | None = None,
) -> str:
    """Build a standalone Typst source document with transparent background and theme color."""
    margin = "4pt" if is_snippet else "2pt"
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
    return head + _format_typst_math(expr, display) + "\n"


def _get_pil() -> tuple[Any, Any]:
    from PIL import Image, ImageDraw

    return Image, ImageDraw


def _crop_and_save_png(raw_png: bytes, out_path: Path, *, pad: int = 1) -> tuple[int, int]:
    img_mod, _ = _get_pil()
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
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(f".{out_path.name}.{os.getpid()}.tmp")
    im.save(tmp, format="PNG", compress_level=1, optimize=False)
    os.replace(tmp, out_path)
    return im.width, im.height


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
        return [RenderedGlyph(png_path=png_path, w=w, h=h, depth=0, height=h, has_baseline=False)]
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None


def _save_single_cache(key: str, raw_png: bytes, *, pad: int = 1) -> RenderedGlyph:
    png_path = _IMG_CACHE_DIR / f"typ_{key}.png"
    meta_path = _IMG_CACHE_DIR / f"typ_{key}.json"
    w, h = _crop_and_save_png(raw_png, png_path, pad=pad)
    tmp = meta_path.with_name(f".{meta_path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"w": w, "h": h, "depth": 0, "height": h, "has_baseline": False}), encoding="utf-8")
    os.replace(tmp, meta_path)
    return RenderedGlyph(png_path=png_path, w=w, h=h, depth=0, height=h, has_baseline=False)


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
    tmp = meta_path.with_name(f".{meta_path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"pages": manifest_pages}), encoding="utf-8")
    os.replace(tmp, meta_path)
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
    src = build_typst_doc(spec.expr, display=spec.display, fg=spec.fg, is_snippet=False, preamble=preamble, theme=theme)
    ok, raw_png, err = _run_typst_compile(typst_bin, src, spec.dpi, "-")
    if not ok or not raw_png:
        return None, err or "typst produced no output"
    return _save_single_cache(key, raw_png, pad=1), ""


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
        "#set page(width: auto, height: auto, margin: 2pt, fill: none)\n"
        f'#set text(fill: rgb("{fg}"), size: 11pt)\n'
    )
    if preamble.strip():
        head += preamble.strip() + "\n"
    pages = "\n#pagebreak()\n".join(_format_typst_math(sp.expr, sp.display) for _, sp in items)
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
                for (k, _), p in zip(items, produced):
                    out_g[k] = [_save_single_cache(k, p.read_bytes(), pad=1)]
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
    spec = TypstSpec(expr=expr, display=display, dpi=dpi, fg=fg, is_snippet=is_snippet)
    key = typst_spec_key(spec)
    glyphs, errors = render_typst_batch([spec], preamble=preamble, no_cache=no_cache, theme=theme, base_dir=base_dir)
    gl_list = glyphs.get(key)
    if not gl_list:
        return None, errors.get(key, "typst render failed")
    glyph = gl_list[0]
    if not bg and not card and abs(weight - 1.0) < 0.01:
        return glyph.png_path, None

    img_mod, draw_mod = _get_pil()
    pal = theme if theme is not None else load_theme()
    with img_mod.open(glyph.png_path) as raw_im:
        im = raw_im.convert("RGBA") if raw_im.mode != "RGBA" else raw_im
        im.load()
    if abs(weight - 1.0) >= 0.01:
        from ltx_cli.layout import apply_stroke_weight

        im = apply_stroke_weight(im, weight)
    if card:
        card_bg = bg or pal.get("BG", DEFAULT_BG)
        border = pal.get("BG_SELECTED", DEFAULT_BORDER) if is_dark_hex(card_bg) else "#d0d4dc"
        pad_x, pad_y = 32, 24
        cw, ch = im.width + pad_x * 2, im.height + pad_y * 2
        canvas = img_mod.new("RGBA", (cw, ch), (0, 0, 0, 0))
        draw_mod.Draw(canvas).rounded_rectangle(
            (1, 1, cw - 2, ch - 2),
            radius=18,
            fill=(*hex_to_rgb(card_bg), 255),
            outline=(*hex_to_rgb(border), 255),
            width=2,
        )
        canvas.alpha_composite(im, (pad_x, pad_y))
        out_im = canvas
    else:
        p = 20
        canvas = img_mod.new("RGBA", (im.width + p * 2, im.height + p * 2), (*hex_to_rgb(bg or DEFAULT_BG), 255))
        canvas.alpha_composite(im, (p, p))
        out_im = canvas

    _TYPST_EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    exp_key = hashlib.sha256(f"{key}|{bg}|{card}|{weight:.3f}".encode("utf-8")).hexdigest()[:24]
    out_path = _TYPST_EXPORT_DIR / f"typ_{exp_key}.png"
    tmp = out_path.with_name(f".{out_path.name}.{os.getpid()}.tmp")
    out_im.save(tmp, format="PNG", compress_level=1, optimize=False)
    os.replace(tmp, out_path)
    return out_path, None


def run_typst_worker(
    *,
    no_cache: bool = False,
    default_weight: float | None = None,
) -> int:
    """Run an NDJSON stdio worker serving `ping` and `typst` requests for `ltx.nvim`."""
    import sys

    from ltx_cli.theme import is_dark_hex, normalize_hex

    out_stream = sys.stdout.buffer

    def send(payload: dict[str, object]) -> None:
        raw = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        out_stream.write(raw)
        out_stream.flush()

    theme = load_theme()
    default_fg = theme.get("FG", DEFAULT_FG)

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
            is_display = True if is_snippet else bool(args.get("display", True))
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
            if isinstance(raw_dpi, (int, float)) and raw_dpi > 0:
                dpi = max(72, min(600, round(float(raw_dpi))))
            else:
                ch = args.get("cell_height")
                scale = float(args.get("scale", 1.0) or 1.0)
                if isinstance(ch, (int, float)) and ch > 0:
                    factor = 6.5 if is_display else 5.2
                    dpi = max(72, min(600, round(factor * float(ch) * scale)))
                else:
                    dpi = max(72, min(600, round((240 if is_display else 180) * scale)))

            w_arg = args.get("weight")
            eff_weight = float(w_arg) if isinstance(w_arg, (int, float)) else (default_weight if default_weight is not None else 1.0)
            preamble = args.get("preamble") if isinstance(args.get("preamble"), str) else ""
            req_no_cache = bool(args.get("no_cache", no_cache))

            try:
                out_path, err = render_typst_export(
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
            if out_path is None:
                send({"id": req_id, "ok": False, "error": err or "typst render failed"})
                continue
            img_mod, _ = _get_pil()
            with img_mod.open(out_path) as im:
                pw, ph = im.size
            send({
                "id": req_id,
                "ok": True,
                "result": {
                    "path": str(out_path),
                    "paths": [str(out_path)],
                    "width": pw,
                    "height": ph,
                    "dpi": dpi,
                },
            })
    except (KeyboardInterrupt, BrokenPipeError):
        return 0
    return 0
