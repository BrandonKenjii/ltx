"""Fast TeX hbox rendering with exact TeX box metrics (used by incremental TikZ label slots)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from ltx_render.cache import load_cache_entry, save_cache_entry
from ltx_render.constants import BASE_PACKAGES, IMG_CACHE_DIR, SLOT_CACHE_VERSION
from ltx_render.fast import DVIPNG_PAGE_RE
from ltx_render.formats import ensure_format
from ltx_render.theme import hex_to_rgb
from ltx_render.types import RenderedGlyph
from ltx_render.util import atomic_tmp, check_unsafe, get_pil, safe_tex_env

_SLOT_METRIC_RE = re.compile(r"LTXSLOT:(\d+):([0-9.-]+)pt:([0-9.-]+)pt:([0-9.-]+)pt")

_fast_fmt_guard = threading.Lock()
_fast_fmt_memo: dict[str, Path | None] = {}


@dataclass(frozen=True)
class SlotGlyph:
    glyph: RenderedGlyph
    w_pt: float
    h_pt: float
    d_pt: float


def _get_fast_fmt(fast_preamble: str, base_packages: str) -> tuple[str, Path | None]:
    if not fast_preamble and base_packages == BASE_PACKAGES:
        pre_hash = "default"
    else:
        pre_hash = hashlib.sha256(f"slot|{base_packages}|{fast_preamble}".encode("utf-8")).hexdigest()[:16]
    with _fast_fmt_guard:
        if pre_hash in _fast_fmt_memo:
            return pre_hash, _fast_fmt_memo[pre_hash]
    fmt = ensure_format(fast_preamble, pre_hash, rebuild=False, base_packages=base_packages)
    with _fast_fmt_guard:
        _fast_fmt_memo[pre_hash] = fmt
    return pre_hash, fmt


def _slot_glyph_key(text: str, dpi: int, fg: str, pre_hash: str, size_cmd: str) -> str:
    payload = f"slot-v{SLOT_CACHE_VERSION}|{dpi}|{fg}|{pre_hash}|{size_cmd}|{text}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def _slot_metrics_path(key: str) -> Path:
    return IMG_CACHE_DIR / f"{key}.slot.json"


def _load_slot_glyph(key: str) -> SlotGlyph | None:
    glyph = load_cache_entry(key)
    mpath = _slot_metrics_path(key)
    if glyph is None or not mpath.is_file():
        return None
    try:
        m = json.loads(mpath.read_text(encoding="utf-8"))
        return SlotGlyph(glyph=glyph, w_pt=float(m["w_pt"]), h_pt=float(m["h_pt"]), d_pt=float(m["d_pt"]))
    except (OSError, ValueError, KeyError):
        return None


def _save_slot_metrics(key: str, w_pt: float, h_pt: float, d_pt: float) -> None:
    mpath = _slot_metrics_path(key)
    tmp = atomic_tmp(IMG_CACHE_DIR, key, "slot.json")
    tmp.write_text(json.dumps({"w_pt": w_pt, "h_pt": h_pt, "d_pt": d_pt}, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, mpath)


def compile_slot_glyphs(
    reqs: Sequence[tuple[str, int, str, str]],  # (text, dpi, fg, size_cmd)
    fast_preamble: str,
    base_packages: str = BASE_PACKAGES,
) -> dict[tuple[str, int, str, str], SlotGlyph] | None:
    """Batch-compile TeX hboxes via latex + dvipng and return cached PNG + exact TeX box metrics."""
    if not reqs or not shutil.which("latex") or not shutil.which("dvipng"):
        return None
    for text, _, _, size_cmd in reqs:
        if check_unsafe(text) or check_unsafe(size_cmd):
            return None

    pre_hash, fmt_path = _get_fast_fmt(fast_preamble, base_packages)
    out: dict[tuple[str, int, str, str], SlotGlyph] = {}
    missing_by_group: dict[tuple[int, str], list[tuple[str, int, str, str]]] = {}
    for req in dict.fromkeys(reqs):
        text, dpi, fg, size_cmd = req
        key = _slot_glyph_key(text, dpi, fg, pre_hash, size_cmd)
        cached = _load_slot_glyph(key)
        if cached is not None:
            out[req] = cached
        else:
            missing_by_group.setdefault((dpi, fg), []).append(req)

    if not missing_by_group:
        return out

    img_mod, _ = get_pil()
    for (dpi, fg), grp in missing_by_group.items():
        r, g, b = hex_to_rgb(fg)
        fg_arg = f"rgb {r / 255:.4f} {g / 255:.4f} {b / 255:.4f}"
        body_lines = [
            f"\\setbox0=\\hbox{{{sc}{txt}}}"
            f"\\typeout{{LTXSLOT:{idx}:\\the\\wd0:\\the\\ht0:\\the\\dp0}}"
            f"\\begin{{preview}}\\box0\\end{{preview}}"
            for idx, (txt, _, _, sc) in enumerate(grp, start=1)
        ]
        if fmt_path is not None:
            src = "\\begin{document}\n" + "\n".join(body_lines) + "\n\\end{document}\n"
            cmd = ["latex", "-no-shell-escape", f"-fmt={fmt_path}", "-interaction=nonstopmode", "-halt-on-error", "doc.tex"]
        else:
            src = (
                "\\documentclass[12pt]{article}\n"
                f"\\usepackage{{{base_packages}}}\n"
                "\\usepackage[active,tightpage]{preview}\n"
                "\\usepackage{varwidth}\n"
                "\\pagestyle{empty}\n"
                f"{fast_preamble}\n"
                "\\begin{document}\n" + "\n".join(body_lines) + "\n\\end{document}\n"
            )
            cmd = ["latex", "-no-shell-escape", "-interaction=nonstopmode", "-halt-on-error", "doc.tex"]

        with tempfile.TemporaryDirectory(prefix="ltx-slot-") as td:
            tp = Path(td)
            (tp / "doc.tex").write_text(src, encoding="utf-8")
            try:
                rl = subprocess.run(cmd, cwd=td, env=safe_tex_env(), capture_output=True, text=True, timeout=15)
            except (OSError, subprocess.TimeoutExpired):
                return None
            if rl.returncode != 0 or not (tp / "doc.dvi").is_file():
                return None
            tex_metrics = {
                int(mm.group(1)): (float(mm.group(2)), float(mm.group(3)), float(mm.group(4)))
                for mm in _SLOT_METRIC_RE.finditer(rl.stdout)
            }
            try:
                rd = subprocess.run(
                    [
                        "dvipng", "--truecolor", "-D", str(dpi),
                        "-T", "tight", "-bg", "Transparent",
                        "-fg", fg_arg, "--depth", "--height",
                        "-o", "p-%d.png", "doc.dvi",
                    ],
                    cwd=td, capture_output=True, text=True, timeout=15,
                )
            except (OSError, subprocess.TimeoutExpired):
                return None
            combined = rd.stderr + rd.stdout
            if "PostScript" in combined or "warning: unimplemented" in combined.lower():
                return None
            metrics = {int(pm.group(1)): (int(pm.group(2)), int(pm.group(3))) for pm in DVIPNG_PAGE_RE.finditer(rd.stdout)}
            for idx, req in enumerate(grp, start=1):
                pfile = tp / f"p-{idx}.png"
                if not pfile.is_file() or idx not in metrics or idx not in tex_metrics:
                    return None
                depth, height = metrics[idx]
                w_pt, h_pt, d_pt = tex_metrics[idx]
                with img_mod.open(pfile) as raw_im:
                    im = raw_im.convert("RGBA")
                    bbox = im.getbbox()
                    if not bbox:
                        return None
                    im = im.crop((bbox[0], 0, bbox[2], im.height))
                    key = _slot_glyph_key(req[0], req[1], req[2], pre_hash, req[3])
                    glyph = save_cache_entry(key, im, depth=depth, height=height, has_baseline=True)
                    _save_slot_metrics(key, w_pt, h_pt, d_pt)
                    out[req] = SlotGlyph(glyph=glyph, w_pt=w_pt, h_pt=h_pt, d_pt=d_pt)
    return out
