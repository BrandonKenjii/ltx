"""Fast TeX hbox rendering with exact TeX box metrics (used by incremental TikZ label slots)."""

from __future__ import annotations

import hashlib
import json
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
from ltx_render.fast import DVIPNG_PAGE_RE, is_stale_fmt_output
from ltx_render.formats import build_fast_preamble, ensure_format
from ltx_render.theme import hex_to_rgb
from ltx_render.types import RenderedGlyph
from ltx_render.util import atomic_write_text, check_unsafe, check_unsafe_preamble, get_pil, safe_tex_env

_SLOT_METRIC_RE = re.compile(r"LTXSLOT:(\d+):([0-9.-]+)pt:([0-9.-]+)pt:([0-9.-]+)pt")

_fast_fmt_guard = threading.Lock()
_fast_fmt_memo: dict[str, Path] = {}


@dataclass(frozen=True)
class SlotGlyph:
    glyph: RenderedGlyph
    w_pt: float
    h_pt: float
    d_pt: float


def clear_fmt_memo() -> None:
    with _fast_fmt_guard:
        _fast_fmt_memo.clear()


def _get_fast_fmt(fast_preamble: str, base_packages: str) -> tuple[str, Path | None]:
    if not fast_preamble and base_packages == BASE_PACKAGES:
        pre_hash = "default"
    else:
        pre_hash = hashlib.sha256(f"slot|{base_packages}|{fast_preamble}".encode("utf-8")).hexdigest()[:16]
    with _fast_fmt_guard:
        memo = _fast_fmt_memo.get(pre_hash)
        if memo is not None:
            if memo.is_file():
                return pre_hash, memo
            _fast_fmt_memo.pop(pre_hash, None)
    fmt = ensure_format(fast_preamble, pre_hash, rebuild=False, base_packages=base_packages)
    if fmt is not None and fmt.is_file():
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
    atomic_write_text(
        mpath,
        json.dumps({"w_pt": w_pt, "h_pt": h_pt, "d_pt": d_pt}, separators=(",", ":")),
        stem=key,
        ext="slot.json",
    )


def _format_hbox_content(size_cmd: str, txt: str) -> str:
    if size_cmd and size_cmd[-1].isalpha() and txt and txt[0].isalpha():
        return f"{size_cmd} {txt}\n"
    return f"{size_cmd}{txt}\n"


def _compile_slot_batch_latex(
    body_lines: list[str],
    fast_preamble: str,
    base_packages: str,
    fmt_path: Path | None,
    pre_hash: str,
    td: str,
) -> subprocess.CompletedProcess[str] | None:
    eff_fmt = fmt_path if (fmt_path is not None and fmt_path.is_file()) else None
    if eff_fmt is not None:
        src = "\\begin{document}\n" + "\n".join(body_lines) + "\n\\end{document}\n"
        cmd = ["latex", "-no-shell-escape", f"-fmt={eff_fmt}", "-interaction=nonstopmode", "-halt-on-error", "doc.tex"]
    else:
        src = build_fast_preamble(base_packages, fast_preamble) + "\\begin{document}\n" + "\n".join(body_lines) + "\n\\end{document}\n"
        cmd = ["latex", "-no-shell-escape", "-interaction=nonstopmode", "-halt-on-error", "doc.tex"]

    (Path(td) / "doc.tex").write_text(src, encoding="utf-8")
    try:
        rl = subprocess.run(cmd, cwd=td, env=safe_tex_env(), capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return None

    if eff_fmt is not None and rl.returncode != 0 and is_stale_fmt_output(rl.stdout, rl.stderr):
        try:
            eff_fmt.unlink(missing_ok=True)
        except OSError:
            pass
        with _fast_fmt_guard:
            _fast_fmt_memo.pop(pre_hash, None)
        return _compile_slot_batch_latex(body_lines, fast_preamble, base_packages, None, pre_hash, td)
    return rl


def compile_slot_glyphs(
    reqs: Sequence[tuple[str, int, str, str]],  # (text, dpi, fg, size_cmd)
    fast_preamble: str,
    base_packages: str = BASE_PACKAGES,
) -> dict[tuple[str, int, str, str], SlotGlyph] | None:
    """Batch-compile TeX hboxes via latex + dvipng and return cached PNG + exact TeX box metrics."""
    if not reqs or not shutil.which("latex") or not shutil.which("dvipng"):
        return None
    if check_unsafe_preamble(fast_preamble):
        return None
    for text, _, _, size_cmd in reqs:
        if not text.strip() or check_unsafe(text) or check_unsafe(size_cmd):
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
            f"\\setbox0=\\hbox{{{_format_hbox_content(sc, txt)}}}"
            f"\\typeout{{LTXSLOT:{idx}:\\the\\wd0:\\the\\ht0:\\the\\dp0}}"
            f"\\begin{{preview}}\\box0\\end{{preview}}"
            for idx, (txt, _, _, sc) in enumerate(grp, start=1)
        ]

        with tempfile.TemporaryDirectory(prefix="ltx-slot-") as td:
            tp = Path(td)
            rl = _compile_slot_batch_latex(body_lines, fast_preamble, base_packages, fmt_path, pre_hash, td)
            if rl is None or rl.returncode != 0 or not (tp / "doc.dvi").is_file():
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
            if rd.returncode != 0 or "PostScript" in combined or "warning: unimplemented" in combined.lower():
                return None
            metrics = {int(pm.group(1)): (int(pm.group(2)), int(pm.group(3))) for pm in DVIPNG_PAGE_RE.finditer(rd.stdout)}
            for idx, req in enumerate(grp, start=1):
                pfile = tp / f"p-{idx}.png"
                if not pfile.is_file() or idx not in metrics or idx not in tex_metrics:
                    return None
                depth, height = metrics[idx]
                w_pt, h_pt, d_pt = tex_metrics[idx]
                try:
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
                except Exception:
                    return None
    return out
