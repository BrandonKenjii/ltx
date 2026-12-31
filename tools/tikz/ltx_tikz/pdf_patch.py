"""PDF stream layout parser, xref-safe slot stripper, and incremental PIL layer compositor."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ltx_tikz.constants import LAYER_CACHE_DIR, RICH_VERSION, TIKZ_CACHE_VERSION
from ltx_tikz.lexer import read_delimited, skip_ws_and_comments
from ltx_tikz.pdf_compile import rasterize_pdf, save_cache_entry
from ltx_tikz.render_client import RenderedGlyph, SlotGlyph, get_shared_render_client
from ltx_tikz.theme import hex_to_rgb
from ltx_tikz.util import atomic_tmp, get_pil, new_pool, prune_cache_dir

if TYPE_CHECKING:
    from ltx_tikz.incremental import SlotPlan, SlotSpec

# Standard 12pt LaTeX font sizes (pt) with trailing space so `\small` + `Text` never merges into `\smallText`.
_SIZE_CMDS_12PT: tuple[tuple[float, str], ...] = (
    (6.0, r"\tiny "),
    (8.0, r"\scriptsize "),
    (9.96, r"\footnotesize "),
    (10.91, r"\small "),
    (11.96, ""),
    (14.35, r"\large "),
    (17.22, r"\Large "),
    (20.66, r"\LARGE "),
    (24.79, r"\huge "),
)
_NORMALSZ_PT = 11.9552

_SKIP_FAST_PKGS = frozenset({
    "pgfplots", "circuitikz", "forest", "tikz", "tikz-cd", "tikz-3dplot",
    "tkz-euclide", "chemfig", "tikz-qtree", "xcolor", "standalone",
})
_SKIP_SINGLE_BRACED = frozenset({
    "usetikzlibrary", "usepgflibrary", "usepgfplotslibrary", "useforestlibrary",
    "tikzset", "pgfplotsset", "ctikzset", "forestset",
    "pgfdeclarelayer", "pgfsetlayers", "standaloneconfig",
})
_CMD_RE = re.compile(r"\\([A-Za-z@]+)")

_MEDIABOX_RE = re.compile(rb"/MediaBox\s*\[\s*(-?[0-9.]+)\s+(-?[0-9.]+)\s+(-?[0-9.]+)\s+(-?[0-9.]+)\s*\]")
_STREAM_HDR_RE = re.compile(rb"/Length\s+(\d+)")
_STREAM_START_RE = re.compile(rb"\bstream\r?\n")
_NUM = r"-?(?:\d+(?:\.\d+)?|\.\d+)"
_LTX_SLOT_RE = re.compile(
    rf"q /LTX <</s \((\d+)\) /w \(({_NUM})pt\) /h \(({_NUM})pt\) /d \(({_NUM})pt\)>> BDC(.*?)EMC Q",
    re.S,
)
_CM_RE = re.compile(rf"({_NUM})\s+({_NUM})\s+({_NUM})\s+({_NUM})\s+({_NUM})\s+({_NUM})\s+cm(?![A-Za-z])")
_RG_RE = re.compile(rf"({_NUM})\s+({_NUM})\s+({_NUM})\s+rg(?![A-Za-z])")
_K_RE = re.compile(rf"({_NUM})\s+({_NUM})\s+({_NUM})\s+({_NUM})\s+k(?![A-Za-z])")
_G_RE = re.compile(rf"({_NUM})\s+g(?![A-Za-z])")
_TF_RE = re.compile(rf"/\S+\s+({_NUM})\s+Tf(?![A-Za-z])")
_XREF_LINE_RE = re.compile(r"^(\d{10}) (\d{5}) ([nf])( ?\r?\n)$")

_layer_lock = threading.Lock()
_MAX_LAYER_FILES = 180


def _template_cache_key(
    template_body: str,
    preamble: str,
    fg: str,
    border: float,
    theme: dict[str, str],
    adapt_dark: bool,
    map_white: bool,
    page_bg: str | None,
    base_packages: str,
) -> str:
    payload = (
        f"layer-v{TIKZ_CACHE_VERSION}-r{RICH_VERSION}|{fg}|{max(0.0, border):.2f}|"
        f"{theme.get('BG','')}|{theme.get('ACCENT','')}|{theme.get('FG_DARK','')}|{theme.get('BG_SELECTED','')}|"
        f"{adapt_dark}|{map_white}|{page_bg or ''}|{base_packages}|{preamble}\x00{template_body}"
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def _mat_mul(m1: tuple[float, ...], m2: tuple[float, ...]) -> tuple[float, ...]:
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def _rgb_to_hex(r: float, g: float, b: float) -> str:
    ri = max(0, min(255, round(r * 255)))
    gi = max(0, min(255, round(g * 255)))
    bi = max(0, min(255, round(b * 255)))
    return f"#{ri:02x}{gi:02x}{bi:02x}"


def _find_ltx_stream(pdf_bytes: bytes) -> tuple[int, int, int, int] | None:
    """Locate the PDF content stream containing `/LTX` slot BDC markers."""
    for sm in _STREAM_START_RE.finditer(pdf_bytes):
        dict_search_start = max(0, sm.start() - 512)
        dict_start = pdf_bytes.rfind(b"<<", dict_search_start, sm.start())
        if dict_start == -1:
            continue
        header_slice = pdf_bytes[dict_start : sm.start()]
        lm = _STREAM_HDR_RE.search(header_slice)
        if not lm:
            continue
        stream_len = int(lm.group(1))
        stream_start = sm.end()
        stream_end = stream_start + stream_len
        if stream_end > len(pdf_bytes):
            continue
        if b"/LTX <<" in pdf_bytes[stream_start:stream_end]:
            return stream_start, stream_end, dict_start + lm.start(1), dict_start + lm.end(1)
    return None


def _skip_pdf_string(s: str, i: int) -> int:
    """Skip a PDF literal string `(...)` with balanced nested parens and backslash escapes."""
    n = len(s)
    depth = 1
    j = i + 1
    while j < n and depth > 0:
        ch = s[j]
        if ch == "\\" and j + 1 < n:
            j += 2
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        j += 1
    return j


def _extract_pdf_layout(pdf_bytes: bytes, default_fg: str) -> dict[str, Any] | None:
    mb = _MEDIABOX_RE.search(pdf_bytes)
    if not mb:
        return None
    mediabox = [float(mb.group(i)) for i in range(1, 5)]
    loc = _find_ltx_stream(pdf_bytes)
    if loc is None:
        return None
    stream_start, stream_end, len_start, len_end = loc
    stream_str = pdf_bytes[stream_start:stream_end].decode("latin1")

    ctm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    fg = default_fg
    stack: list[tuple[tuple[float, ...], str]] = []
    seen_counts: dict[int, int] = {}
    slots_meta: dict[str, dict[str, Any]] = {}

    n = len(stream_str)
    i = 0
    while i < n:
        ch = stream_str[i]
        if ch in " \t\r\n":
            i += 1
            continue
        if ch == "%":
            nl = stream_str.find("\n", i + 1)
            i = n if nl == -1 else nl + 1
            continue
        if ch == "(":
            i = _skip_pdf_string(stream_str, i)
            continue
        if ch == "<" and not stream_str.startswith("<<", i):
            close = stream_str.find(">", i + 1)
            i = n if close == -1 else close + 1
            continue

        if stream_str.startswith("q /LTX <<", i):
            sm = _LTX_SLOT_RE.match(stream_str, i)
            if sm:
                sid = int(sm.group(1))
                seen_counts[sid] = seen_counts.get(sid, 0) + 1
                if seen_counts[sid] > 1:
                    slots_meta.pop(str(sid), None)
                else:
                    tf_sizes = [float(t.group(1)) for t in _TF_RE.finditer(sm.group(5))]
                    tf_pt = max(tf_sizes) if tf_sizes else _NORMALSZ_PT
                    slots_meta[str(sid)] = {
                        "w_pt": float(sm.group(2)),
                        "h_pt": float(sm.group(3)),
                        "d_pt": float(sm.group(4)),
                        "ctm": list(ctm),
                        "fg": fg,
                        "tf_pt": tf_pt,
                        "start": sm.start(),
                        "end": sm.end(),
                    }
                i = sm.end()
                continue

        if ch == "q" and (i == 0 or not stream_str[i - 1].isalpha()) and (i + 1 >= n or not stream_str[i + 1].isalpha()):
            stack.append((ctm, fg))
            i += 1
            continue
        if ch == "Q" and (i == 0 or not stream_str[i - 1].isalpha()) and (i + 1 >= n or not stream_str[i + 1].isalpha()):
            if stack:
                ctm, fg = stack.pop()
            i += 1
            continue

        if ch in "-.0123456789" and (i == 0 or stream_str[i - 1] in " \t\r\n[]()<>"):
            cm = _CM_RE.match(stream_str, i)
            if cm:
                op = tuple(float(cm.group(k)) for k in range(1, 7))
                ctm = _mat_mul(ctm, op)
                i = cm.end()
                continue
            km = _K_RE.match(stream_str, i)
            if km:
                c_v, m_v, y_v, k_v = (float(km.group(k)) for k in range(1, 5))
                fg = _rgb_to_hex((1.0 - c_v) * (1.0 - k_v), (1.0 - m_v) * (1.0 - k_v), (1.0 - y_v) * (1.0 - k_v))
                i = km.end()
                continue
            rgm = _RG_RE.match(stream_str, i)
            if rgm:
                fg = _rgb_to_hex(float(rgm.group(1)), float(rgm.group(2)), float(rgm.group(3)))
                i = rgm.end()
                continue
            gm = _G_RE.match(stream_str, i)
            if gm:
                gv = float(gm.group(1))
                fg = _rgb_to_hex(gv, gv, gv)
                i = gm.end()
                continue

        i += 1

    if not slots_meta:
        return None
    return {
        "mediabox": mediabox,
        "stream_start": stream_start,
        "stream_end": stream_end,
        "length_start": len_start,
        "length_end": len_end,
        "slots": slots_meta,
    }


def _strip_pdf_slots(pdf_bytes: bytes, meta: dict[str, Any], strip_ids: list[str]) -> bytes:
    stream_start = int(meta["stream_start"])
    stream_end = int(meta["stream_end"])
    s_bytes = pdf_bytes[stream_start:stream_end]
    ranges = sorted(
        ((int(meta["slots"][sid]["start"]), int(meta["slots"][sid]["end"])) for sid in strip_ids),
        reverse=True,
    )
    out = s_bytes
    for st, en in ranges:
        out = out[:st] + out[en:]
    head = pdf_bytes[:stream_start]
    tail = pdf_bytes[stream_end:]
    old_len = stream_end - stream_start
    delta = len(out) - old_len
    ls = meta.get("length_start")
    le = meta.get("length_end")
    if isinstance(ls, int) and isinstance(le, int) and 0 <= ls <= le <= len(head):
        new_len_tok = str(len(out)).encode("ascii")
        head = head[:ls] + new_len_tok + head[le:]
        delta += len(new_len_tok) - (le - ls)
    rebuilt = head + out + tail
    sx = re.search(rb"startxref\r?\n(\d+)\r?\n%%EOF", rebuilt)
    if sx:
        old_xref = int(sx.group(1))
        if old_xref >= stream_end:
            new_xref = old_xref + delta
            if 0 <= new_xref < len(rebuilt):
                xref_end = sx.start()
                xref_blk = rebuilt[new_xref:xref_end].decode("latin1")
                lines = xref_blk.splitlines(keepends=True)
                fixed: list[str] = []
                for ln in lines:
                    xm = _XREF_LINE_RE.match(ln)
                    if xm and xm.group(3) == "n":
                        off = int(xm.group(1))
                        if off >= stream_end:
                            off += delta
                        fixed.append(f"{off:010d} {xm.group(2)} n{xm.group(4)}")
                    else:
                        fixed.append(ln)
                rebuilt = (
                    rebuilt[:new_xref]
                    + "".join(fixed).encode("latin1")
                    + f"startxref\n{new_xref}\n%%EOF\n".encode("ascii")
                )
    return rebuilt


def save_layer_template(
    plan: SlotPlan,
    pdf_path: Path,
    preamble: str,
    fg: str,
    border: float,
    theme: dict[str, str],
    adapt_dark: bool,
    map_white: bool,
    page_bg: str | None,
    base_packages: str,
) -> None:
    try:
        pdf_bytes = pdf_path.read_bytes()
        layout = _extract_pdf_layout(pdf_bytes, fg)
        if layout is None:
            return
        tkey = _template_cache_key(
            plan.template_body, preamble, fg, border, theme, adapt_dark, map_white, page_bg, base_packages,
        )
        orig_contents = {str(sp.slot_id): sp.content for sp in plan.slots}
        meta = {
            "version": TIKZ_CACHE_VERSION,
            "orig_contents": orig_contents,
            "layout": layout,
        }
        LAYER_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        with _layer_lock:
            dst_pdf = LAYER_CACHE_DIR / f"{tkey}.pdf"
            dst_meta = LAYER_CACHE_DIR / f"{tkey}.json"
            tmp_pdf = atomic_tmp(LAYER_CACHE_DIR, tkey, "pdf")
            tmp_meta = atomic_tmp(LAYER_CACHE_DIR, tkey, "json")
            try:
                tmp_pdf.write_bytes(pdf_bytes)
                tmp_meta.write_text(json.dumps(meta, separators=(",", ":")), encoding="utf-8")
                os.replace(tmp_pdf, dst_pdf)
                os.replace(tmp_meta, dst_meta)
            except BaseException:
                tmp_pdf.unlink(missing_ok=True)
                tmp_meta.unlink(missing_ok=True)
                raise
            prune_cache_dir(LAYER_CACHE_DIR, _MAX_LAYER_FILES)
    except (OSError, ValueError):
        pass


def _extract_fast_preamble(preamble: str) -> str:
    """Strip TikZ/PGFPlots/standalone directives (including multiline blocks) for fast `ltx-render` slots."""
    out: list[str] = []
    n = len(preamble)
    i = 0
    while i < n:
        ch = preamble[i]
        if ch == "%":
            nl = preamble.find("\n", i + 1)
            i = n if nl == -1 else nl + 1
            continue
        if ch == "\\":
            cm = _CMD_RE.match(preamble, i)
            if cm:
                cmd = cm.group(1)
                p = skip_ws_and_comments(preamble, cm.end())
                if cmd == "usepackage":
                    opt = read_delimited(preamble, p, "[", "]")
                    p2 = skip_ws_and_comments(preamble, opt[1]) if opt is not None else p
                    grp = read_delimited(preamble, p2, "{", "}")
                    if grp is not None:
                        pkgs = [x.strip() for x in grp[0].split(",") if x.strip()]
                        if pkgs and all(pk in _SKIP_FAST_PKGS for pk in pkgs):
                            i = grp[1]
                            continue
                elif cmd in _SKIP_SINGLE_BRACED:
                    grp = read_delimited(preamble, p, "{", "}")
                    if grp is not None:
                        i = grp[1]
                        continue
                elif cmd == "tdplotsetmaincoords":
                    g1 = read_delimited(preamble, p, "{", "}")
                    if g1 is not None:
                        g2 = read_delimited(preamble, skip_ws_and_comments(preamble, g1[1]), "{", "}")
                        if g2 is not None:
                            i = g2[1]
                            continue
                elif cmd == "tikzstyle":
                    g1 = read_delimited(preamble, p, "{", "}")
                    if g1 is not None:
                        eq_p = skip_ws_and_comments(preamble, g1[1])
                        if eq_p < n and preamble[eq_p] == "=":
                            br = read_delimited(preamble, skip_ws_and_comments(preamble, eq_p + 1), "[", "]")
                            if br is not None:
                                sp = skip_ws_and_comments(preamble, br[1])
                                i = (sp + 1) if (sp < n and preamble[sp] == ";") else br[1]
                                continue
        out.append(ch)
        i += 1
    lines = [ln for ln in "".join(out).splitlines() if ln.strip()]
    return "\n".join(lines).strip()


def _pick_size_cmd(tf_pt: float) -> tuple[str, float]:
    best_pt, best_cmd = min(_SIZE_CMDS_12PT, key=lambda x: abs(x[0] - tf_pt))
    if abs(best_pt - tf_pt) <= 0.35:
        return best_cmd, 1.0
    return "", max(0.25, tf_pt / _NORMALSZ_PT)


def _axis_aligned_rotation(a: float, b: float, c: float, d: float) -> tuple[int, float] | None:
    tol = 1e-3
    if abs(b) < tol and abs(c) < tol and abs(a - d) < tol and a > tol:
        return 0, a
    if abs(a) < tol and abs(d) < tol and abs(b + c) < tol and b > tol:
        return 90, b
    if abs(b) < tol and abs(c) < tol and abs(a - d) < tol and a < -tol:
        return 180, -a
    if abs(a) < tol and abs(d) < tol and abs(b + c) < tol and b < -tol:
        return 270, -b
    return None


def _rasterize_base_pdf(pdf_bytes: bytes, base_png_path: Path, dpi: int) -> Any | None:
    img_mod, _ = get_pil()
    if base_png_path.is_file():
        try:
            with img_mod.open(base_png_path) as raw:
                return raw.convert("RGBA")
        except Exception:
            pass
    if not pdf_bytes:
        return None
    with tempfile.TemporaryDirectory(prefix="ltx-base-") as td:
        tp = Path(td)
        p = tp / "base.pdf"
        png = tp / "base.png"
        p.write_bytes(pdf_bytes)
        if rasterize_pdf(p, png, dpi, td) is not None:
            return None
        try:
            with img_mod.open(png) as raw:
                im = raw.convert("RGBA")
            with _layer_lock:
                LAYER_CACHE_DIR.mkdir(parents=True, exist_ok=True)
                tmp = atomic_tmp(LAYER_CACHE_DIR, base_png_path.stem, "png")
                try:
                    im.save(tmp, format="PNG", compress_level=1, optimize=False)
                    os.replace(tmp, base_png_path)
                except BaseException:
                    tmp.unlink(missing_ok=True)
                    raise
                prune_cache_dir(LAYER_CACHE_DIR, _MAX_LAYER_FILES)
            return im
        except Exception:
            return None


def _aligned_origin_local(
    w_old: float, h_old: float, d_old: float,
    w_new: float, h_new: float, d_new: float,
    halign: str, valign: str,
) -> tuple[float, float]:
    if halign == "left":
        dx = 0.0
    elif halign == "right":
        dx = w_old - w_new
    else:
        dx = (w_old - w_new) / 2.0
    if valign == "bottom":
        dy = d_new - d_old
    elif valign == "top":
        dy = h_old - h_new
    elif valign == "base":
        dy = 0.0
    else:
        dy = ((h_old - d_old) - (h_new - d_new)) / 2.0
    return dx, dy


def _composite_slots(
    base_im: Any,
    mediabox: list[float],
    dpi: int,
    placements: list[tuple[SlotSpec, dict[str, Any], SlotGlyph, int, int]],
    page_bg: str | None,
) -> Any | None:
    img_mod, _ = get_pil()
    x0, _y0, _x1, y1 = mediabox
    px_per_pt = dpi / 72.0

    ops: list[tuple[Any, int, int]] = []
    min_x, min_y = 0, 0
    max_x, max_y = base_im.width, base_im.height

    for sp, sinfo, sg, rot_deg, eff_dpi in placements:
        glyph = sg.glyph
        try:
            with img_mod.open(glyph.png_path) as raw_g:
                gim = raw_g.convert("RGBA")
        except Exception:
            return None
        dx, dy = _aligned_origin_local(
            float(sinfo["w_pt"]), float(sinfo["h_pt"]), float(sinfo["d_pt"]),
            sg.w_pt, sg.h_pt, sg.d_pt,
            sp.halign, sp.valign,
        )
        pt_per_px = 72.0 / max(1, eff_dpi)
        img_h_pt = (gim.height - glyph.depth) * pt_per_px
        img_d_pt = glyph.depth * pt_per_px
        img_w_pt = gim.width * pt_per_px
        lx_pad = (sg.w_pt - img_w_pt) / 2.0
        local_x0, local_x1 = dx + lx_pad, dx + lx_pad + img_w_pt
        local_y0, local_y1 = dy - img_d_pt, dy + img_h_pt
        a, b, c, d, tx, ty = (float(v) for v in sinfo["ctm"])
        corners_pdf = [
            (a * lx + c * ly + tx, b * lx + d * ly + ty)
            for lx in (local_x0, local_x1)
            for ly in (local_y0, local_y1)
        ]
        left_px = round((min(px for px, _ in corners_pdf) - x0) * px_per_pt)
        top_px = round((y1 - max(py for _, py in corners_pdf)) * px_per_pt)
        if rot_deg != 0:
            gim = gim.rotate(rot_deg, expand=True)
        ops.append((gim, left_px, top_px))
        min_x = min(min_x, left_px)
        min_y = min(min_y, top_px)
        max_x = max(max_x, left_px + gim.width)
        max_y = max(max_y, top_px + gim.height)

    cw = max_x - min_x
    ch = max_y - min_y
    if cw <= 0 or ch <= 0:
        return None
    if page_bg is not None:
        r, g, b = hex_to_rgb(page_bg)
        canvas = img_mod.new("RGBA", (cw, ch), (r, g, b, 255))
    else:
        canvas = img_mod.new("RGBA", (cw, ch), (0, 0, 0, 0))
    canvas.alpha_composite(base_im, (-min_x, -min_y))
    for gim, lx, ly in ops:
        canvas.alpha_composite(gim, (lx - min_x, ly - min_y))
    if page_bg is None:
        bbox = canvas.getbbox()
        if not bbox:
            return None
        canvas = canvas.crop(bbox)
    return canvas


def try_patch_from_layer_cache(
    plan: SlotPlan,
    out_key: str,
    preamble: str,
    dpi: int,
    fg: str,
    border: float,
    theme: dict[str, str],
    adapt_dark: bool,
    map_white: bool,
    page_bg: str | None,
    base_packages: str,
) -> RenderedGlyph | None:
    """Attempt fast incremental PNG render by reusing cached base layers and patching changed slots via `ltx-render`."""
    tkey = _template_cache_key(
        plan.template_body, preamble, fg, border, theme, adapt_dark, map_white, page_bg, base_packages,
    )
    meta_path = LAYER_CACHE_DIR / f"{tkey}.json"
    pdf_path = LAYER_CACHE_DIR / f"{tkey}.pdf"
    if not (meta_path.is_file() and pdf_path.is_file()):
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if meta.get("version") != TIKZ_CACHE_VERSION:
            return None
        orig_contents: dict[str, str] = meta["orig_contents"]
        layout: dict[str, Any] = meta["layout"]
        slots_meta: dict[str, dict[str, Any]] = layout["slots"]
    except (OSError, ValueError, KeyError):
        return None

    changed: list[SlotSpec] = []
    for sp in plan.slots:
        sid = str(sp.slot_id)
        if orig_contents.get(sid) != sp.content:
            if sid not in slots_meta:
                return None
            changed.append(sp)
    if not changed:
        return None

    slot_reqs: list[tuple[str, int, str, str]] = []
    slot_geom: list[tuple[SlotSpec, dict[str, Any], int, int, tuple[str, int, str, str]]] = []
    for sp in changed:
        sinfo = slots_meta[str(sp.slot_id)]
        ctm = sinfo["ctm"]
        rot = _axis_aligned_rotation(float(ctm[0]), float(ctm[1]), float(ctm[2]), float(ctm[3]))
        if rot is None:
            return None
        rot_deg, ctm_scale = rot
        size_cmd, tf_scale = _pick_size_cmd(float(sinfo.get("tf_pt", _NORMALSZ_PT)))
        eff_dpi = max(36, min(600, round(dpi * ctm_scale * tf_scale)))
        req = (sp.content, eff_dpi, str(sinfo.get("fg", fg)), size_cmd)
        slot_reqs.append(req)
        slot_geom.append((sp, sinfo, rot_deg, eff_dpi, req))

    strip_ids = [str(sp.slot_id) for sp in changed]
    strip_sig = hashlib.sha256(",".join(sorted(strip_ids)).encode("ascii")).hexdigest()[:12]
    base_png_path = LAYER_CACHE_DIR / f"{tkey}-b{strip_sig}-{dpi}.png"
    fast_pre = _extract_fast_preamble(preamble)
    client = get_shared_render_client()

    base_im: Any | None = None
    glyphs: dict[tuple[str, int, str, str], SlotGlyph] | None = None
    if base_png_path.is_file():
        base_im = _rasterize_base_pdf(b"", base_png_path, dpi)
        if base_im is not None:
            glyphs = client.compile_slots(slot_reqs, fast_pre, base_packages)
            if glyphs is None:
                return None

    if base_im is None:
        try:
            pdf_bytes = pdf_path.read_bytes()
        except OSError:
            return None
        stripped_pdf = _strip_pdf_slots(pdf_bytes, layout, strip_ids)
        with new_pool(2, prefix="ltx-tikz-patch") as pool:
            f_base = pool.submit(_rasterize_base_pdf, stripped_pdf, base_png_path, dpi)
            f_slots = pool.submit(client.compile_slots, slot_reqs, fast_pre, base_packages)
            base_im = f_base.result()
            glyphs = f_slots.result()
        if base_im is None or glyphs is None:
            return None

    assert glyphs is not None
    legend_max_w: dict[int, float] = {}
    for sp in plan.slots:
        if sp.kind == "legend":
            si = slots_meta.get(str(sp.slot_id))
            if si is not None:
                legend_max_w[sp.legend_group] = max(legend_max_w.get(sp.legend_group, 0.0), float(si["w_pt"]))

    placements: list[tuple[SlotSpec, dict[str, Any], SlotGlyph, int, int]] = []
    for sp, sinfo, rot_deg, eff_dpi, req in slot_geom:
        sg = glyphs[req]
        if sp.kind == "legend" and sp.legend_boxed:
            if (
                sg.w_pt > legend_max_w.get(sp.legend_group, 0.0) + 0.5
                or sg.h_pt > float(sinfo["h_pt"]) + 0.3
                or sg.d_pt > float(sinfo["d_pt"]) + 0.3
            ):
                return None
        if sp.kind == "node" and sp.has_min_box:
            if (
                sg.w_pt > float(sinfo["w_pt"]) + 1.0
                or sg.h_pt > float(sinfo["h_pt"]) + 1.0
                or sg.d_pt > float(sinfo["d_pt"]) + 1.0
            ):
                return None
        placements.append((sp, sinfo, sg, rot_deg, eff_dpi))

    composed = _composite_slots(base_im, layout["mediabox"], dpi, placements, page_bg)
    if composed is None:
        return None
    return save_cache_entry(out_key, composed, depth=0, height=composed.height, has_baseline=False)
