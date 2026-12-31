"""Fast-path batched latex + dvipng compilation with binary-split fault isolation."""

from __future__ import annotations

import re
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path

from ltx_render.cache import save_cache_entry
from ltx_render.constants import BASE_PACKAGES
from ltx_render.formats import build_fast_preamble
from ltx_render.pdf import compile_rich_single
from ltx_render.theme import hex_to_rgb
from ltx_render.types import RenderedGlyph, RenderSpec, spec_key, wrap_preview
from ltx_render.util import get_pil, safe_tex_env

DVIPNG_PAGE_RE = re.compile(r"\[(\d+)\b[^\]]*?depth=(-?\d+)\s+height=(-?\d+)\]")
STALE_FMT_TOKENS = ("stymied", "fatal format file error", "can't find the format file")


def is_stale_fmt_output(stdout: str, stderr: str) -> bool:
    low = (stdout + "\n" + stderr).lower()
    return any(tok in low for tok in STALE_FMT_TOKENS)


def _build_fast_tex(
    specs: Sequence[RenderSpec], preamble: str, fmt_path: Path | None, base_packages: str
) -> tuple[str, list[str]]:
    body = "\n".join(wrap_preview(s) for s in specs)
    if fmt_path is not None and fmt_path.is_file():
        src = f"\\begin{{document}}\n{body}\n\\end{{document}}\n"
        cmd = ["latex", "-no-shell-escape", f"-fmt={fmt_path}", "-interaction=nonstopmode", "-halt-on-error", "doc.tex"]
        return src, cmd
    src = build_fast_preamble(base_packages, preamble) + f"\\begin{{document}}\n{body}\n\\end{{document}}\n"
    cmd = ["latex", "-no-shell-escape", "-interaction=nonstopmode", "-halt-on-error", "doc.tex"]
    return src, cmd


def _collect_dvipng_glyphs(
    specs: Sequence[RenderSpec],
    tp: Path,
    rd: subprocess.CompletedProcess[str],
    preamble: str,
    get_rich_fmt: Callable[[], Path | None] | None,
    invalidate_rich_fmt: Callable[[], None] | None,
    base_packages: str,
    warm_addon_fmt: bool,
) -> tuple[dict[str, RenderedGlyph], dict[str, str]]:
    metrics = {int(pm.group(1)): (int(pm.group(2)), int(pm.group(3))) for pm in DVIPNG_PAGE_RE.finditer(rd.stdout)}
    combined = rd.stderr + rd.stdout
    ps_warn = rd.returncode != 0 or "PostScript" in combined or "warning: unimplemented" in combined.lower()

    img_mod, _ = get_pil()
    glyphs: dict[str, RenderedGlyph] = {}
    errors: dict[str, str] = {}
    for idx, s in enumerate(specs, start=1):
        key = spec_key(s)
        pfile = tp / f"p-{idx}.png"
        if ps_warn or not pfile.is_file():
            rfmt = get_rich_fmt() if get_rich_fmt is not None else None
            glyph, rerr = compile_rich_single(
                s, preamble, fmt_path=rfmt, warm_addon_fmt=warm_addon_fmt,
                base_packages=base_packages, invalidate_fmt=invalidate_rich_fmt,
            )
            if glyph is not None:
                glyphs[key] = glyph
            else:
                errors[key] = rerr
            continue
        try:
            with img_mod.open(pfile) as raw_im:
                im = raw_im.convert("RGBA")
                bbox = im.getbbox()
                if not bbox:
                    errors[key] = "empty render"
                    continue
                if s.display or s.is_env:
                    im = im.crop(bbox)
                    glyphs[key] = save_cache_entry(key, im, depth=0, height=im.height, has_baseline=False)
                else:
                    # Crop horizontally only so dvipng vertical baseline metrics remain exact
                    im = im.crop((bbox[0], 0, bbox[2], im.height))
                    depth, height = metrics.get(idx, (0, im.height))
                    glyphs[key] = save_cache_entry(key, im, depth=depth, height=height, has_baseline=(idx in metrics))
        except Exception as exc:
            errors[key] = f"invalid dvipng output: {exc}"
    return glyphs, errors


def compile_fast_group(
    specs: Sequence[RenderSpec],
    dpi: int,
    fg: str,
    preamble: str,
    fmt_path: Path | None,
    get_rich_fmt: Callable[[], Path | None] | None = None,
    base_packages: str = BASE_PACKAGES,
    *,
    warm_addon_fmt: bool = False,
    invalidate_fmt: Callable[[], None] | None = None,
    invalidate_rich_fmt: Callable[[], None] | None = None,
) -> tuple[dict[str, RenderedGlyph], dict[str, str]]:
    """Compile a batch of fast-path specs (same dpi & fg) with binary-split fault isolation."""
    if not specs:
        return {}, {}

    eff_fmt = fmt_path if (fmt_path is not None and fmt_path.is_file()) else None
    r, g, b = hex_to_rgb(fg)
    fg_arg = f"rgb {r / 255:.4f} {g / 255:.4f} {b / 255:.4f}"
    src, cmd = _build_fast_tex(specs, preamble, eff_fmt, base_packages)

    with tempfile.TemporaryDirectory(prefix="ltx-fast-") as td:
        tp = Path(td)
        (tp / "doc.tex").write_text(src, encoding="utf-8")
        os_err = False
        try:
            rl: subprocess.CompletedProcess[str] | None = subprocess.run(
                cmd, cwd=td, env=safe_tex_env(), capture_output=True, text=True, timeout=20
            )
            err_msg = ""
        except OSError as exc:
            rl = None
            os_err = True
            err_msg = str(exc)
        except subprocess.TimeoutExpired as exc:
            rl = None
            err_msg = str(exc)

        # If a precompiled format failed due to a stale/missing TeX Live format, retry without fmt once
        if rl is not None and rl.returncode != 0 and eff_fmt is not None and is_stale_fmt_output(rl.stdout, rl.stderr):
            try:
                eff_fmt.unlink(missing_ok=True)
            except OSError:
                pass
            if invalidate_fmt is not None:
                invalidate_fmt()
            return compile_fast_group(
                specs, dpi, fg, preamble, None,
                get_rich_fmt=get_rich_fmt, base_packages=base_packages,
                warm_addon_fmt=warm_addon_fmt, invalidate_rich_fmt=invalidate_rich_fmt,
            )

        if rl is None or rl.returncode != 0 or not (tp / "doc.dvi").is_file():
            if os_err:
                return {}, {spec_key(s): err_msg for s in specs}
            if len(specs) == 1:
                s = specs[0]
                if not err_msg and rl is not None:
                    err_lines = [ln for ln in (rl.stdout + "\n" + rl.stderr).splitlines() if ln.startswith("!") or "Error" in ln]
                    err_msg = "\n".join(err_lines[:4]) or "latex failed"
                rfmt = get_rich_fmt() if get_rich_fmt is not None else None
                glyph, rerr = compile_rich_single(
                    s, preamble, fmt_path=rfmt, warm_addon_fmt=warm_addon_fmt,
                    base_packages=base_packages, invalidate_fmt=invalidate_rich_fmt,
                )
                if glyph is not None:
                    return {spec_key(s): glyph}, {}
                return {}, {spec_key(s): rerr or err_msg}
            mid = len(specs) // 2
            g1, e1 = compile_fast_group(
                specs[:mid], dpi, fg, preamble, eff_fmt,
                get_rich_fmt=get_rich_fmt, base_packages=base_packages,
                warm_addon_fmt=warm_addon_fmt, invalidate_fmt=invalidate_fmt,
                invalidate_rich_fmt=invalidate_rich_fmt,
            )
            g2, e2 = compile_fast_group(
                specs[mid:], dpi, fg, preamble, eff_fmt,
                get_rich_fmt=get_rich_fmt, base_packages=base_packages,
                warm_addon_fmt=warm_addon_fmt, invalidate_fmt=invalidate_fmt,
                invalidate_rich_fmt=invalidate_rich_fmt,
            )
            g1.update(g2)
            e1.update(e2)
            return g1, e1

        try:
            rd = subprocess.run(
                [
                    "dvipng", "--truecolor", "-D", str(dpi),
                    "-T", "tight", "-bg", "Transparent",
                    "-fg", fg_arg, "--depth", "--height",
                    "-o", "p-%d.png", "doc.dvi",
                ],
                cwd=td,
                capture_output=True,
                text=True,
                timeout=20,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {}, {spec_key(s): str(exc) for s in specs}

        return _collect_dvipng_glyphs(
            specs, tp, rd, preamble, get_rich_fmt, invalidate_rich_fmt, base_packages, warm_addon_fmt
        )
