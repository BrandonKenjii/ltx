"""Rich LaTeX pdflatex fallback and Ghostscript/pdftocairo PNG rasterization."""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

from ltx_render.cache import save_cache_entry
from ltx_render.constants import (
    ALL_DIAGRAM_ENVS,
    BASE_PACKAGES,
    DEFAULT_ACCENT,
    DEFAULT_BG,
    DEFAULT_BORDER,
    DEFAULT_FG_DARK,
    DEFAULT_TIKZ_LIBS,
    ENV_BEGIN_RE,
    PGFPLOTS_ENVS,
    PRELOADED_RICH_PACKAGES,
)
from ltx_render.formats import select_rich_fmt
from ltx_render.theme import is_dark_hex, load_theme
from ltx_render.types import RenderedGlyph, RenderSpec, TAG_CMD_RE, spec_key
from ltx_render.util import get_pil, safe_tex_env, sanitize_expr

_LINE_ERR_RE = re.compile(r"^l\.(\d+)\b(.*)$")
_PREAMBLE_USEPKG_RE = re.compile(r"\\usepackage(?:\[[^\]]*\])?\{([^{}]+)\}")
_PGFPLOTS_ENVS_ALT = "|".join(sorted(PGFPLOTS_ENVS))
_STALE_FMT_TOKENS = ("stymied", "fatal format file error", "can't find the format file")

_AUTODETECT_PKG_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            rf"\\begin\{{(?:{_PGFPLOTS_ENVS_ALT})\}}|"
            r"\\(?:addplot|pgfplotsset|usepgfplotslibrary)\b"
        ),
        "pgfplots",
    ),
    (re.compile(r"\\begin\{circuitikz\}|\\ctikzset\b"), "circuitikz"),
    (re.compile(r"\\begin\{forest\}|\\(?:forestset|useforestlibrary)\b"), "forest"),
    (re.compile(r"\\tdplot[A-Za-z]*\b"), "tikz-3dplot"),
    (re.compile(r"\\tkz[A-Z][A-Za-z]*\b"), "tkz-euclide"),
    (re.compile(r"\\chemfig\b"), "chemfig"),
    (re.compile(r"\\Tree(?![A-Za-z])"), "tikz-qtree"),
)


def extract_pdflatex_error(output: str, body_offset: int = 0) -> str:
    """Extract concise, actionable lines from pdflatex output on failure."""
    picked: list[str] = []
    for ln in output.splitlines():
        st = ln.strip()
        if not st:
            continue
        if st.startswith("!") or "Error:" in st:
            picked.append(st)
        else:
            m = _LINE_ERR_RE.match(st)
            if m:
                if body_offset > 0:
                    num = int(m.group(1))
                    if num > body_offset:
                        st = f"l.{num - body_offset}{m.group(2)}"
                picked.append(st)
        if len(picked) >= 6:
            break
    return "\n".join(picked)[:600] or "pdflatex failed"


def _declared_packages(preamble: str) -> set[str]:
    found: set[str] = set()
    for ln in preamble.splitlines():
        code = ln.split("%", 1)[0]
        for m in _PREAMBLE_USEPKG_RE.finditer(code):
            for pkg in m.group(1).split(","):
                p = pkg.strip()
                if p:
                    found.add(p)
    return found


def autodetect_rich_packages(code: str, existing_pkgs: set[str]) -> list[str]:
    """Detect optional TeX sibling packages implied by rich LaTeX source."""
    pkgs: list[str] = []
    seen = set(existing_pkgs) | PRELOADED_RICH_PACKAGES
    for pattern, pkg in _AUTODETECT_PKG_RULES:
        if pkg not in seen and pattern.search(code):
            seen.add(pkg)
            pkgs.append(pkg)
    return pkgs


def _run_converter(cmd: list[str], cwd: str, out_path: Path, fallback_err: str) -> str | None:
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return str(exc)
    if r.returncode == 0 and out_path.is_file():
        return None
    return (r.stderr.strip() or r.stdout.strip() or fallback_err)


def rasterize_pdf(pdf_path: Path, png_path: Path, dpi: int, cwd: str) -> str | None:
    """Rasterize PDF to RGBA PNG via Ghostscript (falling back to pdftocairo on error)."""
    gs_err: str | None = None
    if shutil.which("gs"):
        cmd = [
            "gs", "-q", "-dNOPAUSE", "-dBATCH", "-dSAFER",
            "-sDEVICE=pngalpha", f"-r{dpi}",
            "-dTextAlphaBits=4", "-dGraphicsAlphaBits=4",
            f"-sOutputFile={png_path.name}", pdf_path.name,
        ]
        gs_err = _run_converter(cmd, cwd, png_path, "gs failed")
        if gs_err is None:
            return None
        png_path.unlink(missing_ok=True)

    if shutil.which("pdftocairo"):
        stem = png_path.with_suffix("").name
        cmd = ["pdftocairo", "-png", "-transp", "-r", str(dpi), "-singlefile", pdf_path.name, stem]
        cairo_err = _run_converter(cmd, cwd, png_path, "pdftocairo failed")
        if cairo_err is None:
            return None
        return gs_err or cairo_err

    return gs_err or "neither gs nor pdftocairo is installed"


def _build_rich_tex_doc(
    body: str,
    preamble_lines: str,
    fg_hex: str,
    border: float,
    fmt_path: Path | None,
    *,
    theme: dict[str, str] | None,
    adapt_dark: bool,
    base_packages: str,
) -> tuple[str, int, list[str]]:
    fg = fg_hex.lstrip("#").upper()
    pal = theme or {}
    bg = pal.get("BG", DEFAULT_BG).lstrip("#").upper()
    acc = pal.get("ACCENT", DEFAULT_ACCENT).lstrip("#").upper()
    dim = pal.get("FG_DARK", DEFAULT_FG_DARK).lstrip("#").upper()
    bdr = pal.get("BG_SELECTED", DEFAULT_BORDER).lstrip("#").upper()

    colors = (
        f"\\definecolor{{ltxfg}}{{HTML}}{{{fg}}}\n"
        f"\\definecolor{{ltxbg}}{{HTML}}{{{bg}}}\n"
        f"\\definecolor{{ltxaccent}}{{HTML}}{{{acc}}}\n"
        f"\\definecolor{{ltxdim}}{{HTML}}{{{dim}}}\n"
        f"\\definecolor{{ltxborder}}{{HTML}}{{{bdr}}}\n"
    )

    border_str = f"{max(0.0, border):g}pt"
    compress_line = "\\pdfcompresslevel=0\\pdfobjcompresslevel=0\n"
    if fmt_path is not None and fmt_path.is_file():
        header = f"\\standaloneconfig{{border={border_str}}}\n" if abs(border - 4.0) > 1e-6 else ""
        cmd = ["pdflatex", "-no-shell-escape", f"-fmt={fmt_path}", "-interaction=nonstopmode", "-halt-on-error", "doc.tex"]
    else:
        libs = ",".join(DEFAULT_TIKZ_LIBS)
        header = (
            f"\\documentclass[border={border_str},12pt]{{standalone}}\n"
            "\\usepackage[dvipsnames,svgnames]{xcolor}\n"
            f"\\usepackage{{{base_packages},varwidth,cancel,tikz,tikz-cd}}\n"
            f"\\usetikzlibrary{{{libs}}}\n"
        )
        cmd = ["pdflatex", "-no-shell-escape", "-interaction=nonstopmode", "-halt-on-error", "doc.tex"]

    doc_setup = "\\color{ltxfg}\n"
    if adapt_dark:
        doc_setup += "\\colorlet{black}{ltxfg}\n\\colorlet{white}{ltxbg}\n"

    pre = (preamble_lines.rstrip() + "\n") if preamble_lines.strip() else ""
    prefix = f"{header}{compress_line}{colors}{pre}\\begin{{document}}\n{doc_setup}"
    return f"{prefix}{body}\n\\end{{document}}\n", prefix.count("\n"), cmd


def compile_rich_pdf(
    body: str,
    preamble_lines: str,
    fg_hex: str,
    border: float,
    fmt_path: Path | None,
    td: str,
    theme: dict[str, str] | None = None,
    adapt_dark: bool = False,
    timeout: int = 30,
    warm_addon_fmt: bool = False,
    base_packages: str = BASE_PACKAGES,
    invalidate_fmt: Callable[[], None] | None = None,
    _fallback_preamble: str | None = None,
) -> tuple[Path | None, str]:
    """Compile a standalone rich LaTeX document to doc.pdf inside td."""
    orig_preamble = _fallback_preamble if _fallback_preamble is not None else preamble_lines
    eff_fmt = fmt_path if (fmt_path is not None and fmt_path.is_file()) else None
    if eff_fmt is not None and _fallback_preamble is None:
        eff_fmt, preamble_lines = select_rich_fmt(preamble_lines, eff_fmt, warm_addon=warm_addon_fmt)

    tp = Path(td)
    src, body_offset, cmd = _build_rich_tex_doc(
        body,
        preamble_lines,
        fg_hex,
        border,
        eff_fmt,
        theme=theme,
        adapt_dark=adapt_dark,
        base_packages=base_packages,
    )
    (tp / "doc.tex").write_text(src, encoding="utf-8")

    try:
        r1 = subprocess.run(cmd, cwd=td, env=safe_tex_env(), capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, str(exc)

    combined = r1.stdout + "\n" + r1.stderr
    if eff_fmt is not None and r1.returncode != 0 and any(tok in combined.lower() for tok in _STALE_FMT_TOKENS):
        try:
            eff_fmt.unlink(missing_ok=True)
        except OSError:
            pass
        if invalidate_fmt is not None:
            invalidate_fmt()
        return compile_rich_pdf(
            body,
            orig_preamble,
            fg_hex,
            border,
            None,
            td,
            theme=theme,
            adapt_dark=adapt_dark,
            timeout=timeout,
            warm_addon_fmt=False,
            base_packages=base_packages,
            _fallback_preamble=orig_preamble,
        )

    if r1.returncode == 0 and ("Rerun to get" in r1.stdout or "Please rerun" in r1.stdout):
        try:
            r1 = subprocess.run(cmd, cwd=td, env=safe_tex_env(), capture_output=True, text=True, timeout=timeout)
            combined = r1.stdout + "\n" + r1.stderr
        except (OSError, subprocess.TimeoutExpired) as exc:
            return None, str(exc)

    pdf = tp / "doc.pdf"
    if r1.returncode != 0 or not pdf.is_file():
        return None, extract_pdflatex_error(combined, body_offset=body_offset)
    return pdf, ""


def compile_rich_single(
    spec: RenderSpec,
    preamble: str,
    fmt_path: Path | None = None,
    *,
    warm_addon_fmt: bool = False,
    base_packages: str = BASE_PACKAGES,
    theme: dict[str, str] | None = None,
    invalidate_fmt: Callable[[], None] | None = None,
) -> tuple[RenderedGlyph | None, str]:
    """Compile a single rich equation (TikZ, tikz-cd, cancel, xcolor) via pdflatex + gs."""
    key = spec_key(spec)
    expr = sanitize_expr(spec.expr)
    if spec.is_env:
        em = ENV_BEGIN_RE.match(expr)
        env_name = em.group(1) if em else ""
        if env_name in PGFPLOTS_ENVS:
            body = f"\\begin{{tikzpicture}}\n{expr}\n\\end{{tikzpicture}}"
        elif env_name in ALL_DIAGRAM_ENVS:
            body = expr
        else:
            # Non-diagram AMS environments (align, equation, gather, ...) require paragraph mode
            body = f"\\begin{{varwidth}}{{44em}}\n{expr}\n\\end{{varwidth}}"
    elif spec.display:
        if TAG_CMD_RE.search(expr):
            body = f"\\begin{{varwidth}}{{44em}}\n\\begin{{equation*}}{expr}\n\\end{{equation*}}\n\\end{{varwidth}}"
        else:
            body = f"$\\displaystyle {expr}\n$"
    else:
        body = f"${expr}\n$"

    existing = _declared_packages(preamble)
    extra_pkgs = autodetect_rich_packages(body + "\n" + preamble, existing)
    extra_pre_parts = [f"\\usepackage{{{pkg}}}" for pkg in extra_pkgs]
    if "pgfplots" in extra_pkgs and "compat=" not in preamble:
        extra_pre_parts.append("\\pgfplotsset{compat=newest}")
    if preamble.strip():
        extra_pre_parts.append(preamble.strip())
    full_preamble = "\n".join(extra_pre_parts)

    adapt_dark = not is_dark_hex(spec.fg)
    eff_theme = theme if theme is not None else load_theme()
    with tempfile.TemporaryDirectory(prefix="ltx-rich-") as td:
        tp = Path(td)
        pdf, err = compile_rich_pdf(
            body,
            full_preamble,
            spec.fg,
            3.0,
            fmt_path,
            td,
            theme=eff_theme,
            adapt_dark=adapt_dark,
            timeout=25,
            warm_addon_fmt=warm_addon_fmt,
            base_packages=base_packages,
            invalidate_fmt=invalidate_fmt,
        )
        if pdf is None:
            return None, err

        png = tp / "doc.png"
        rerr = rasterize_pdf(pdf, png, spec.dpi, td)
        if rerr is not None:
            return None, rerr

        img_mod, _ = get_pil()
        try:
            with img_mod.open(png) as raw_im:
                im = raw_im.convert("RGBA")
                bbox = im.getbbox()
                if not bbox:
                    return None, "empty render"
                glyph = save_cache_entry(key, im.crop(bbox), depth=0, height=bbox[3] - bbox[1], has_baseline=False)
                return glyph, ""
        except Exception as exc:
            return None, f"invalid rasterized PNG: {exc}"
