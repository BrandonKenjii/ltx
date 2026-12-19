"""Rich/TikZ pdflatex compilation, Ghostscript/pdftocairo rasterization, and SVG export."""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from ltx.constants import (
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
from ltx.render.cache import save_cache_entry
from ltx.render.formats import select_rich_fmt
from ltx.render.types import RenderedGlyph, RenderSpec, spec_key
from ltx.theme import is_dark_hex
from ltx.util import get_pil, safe_tex_env, sanitize_expr

_LINE_ERR_RE = re.compile(r"^l\.(\d+)\b(.*)$")

_AUTODETECT_PKG_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"\\begin\{(?:axis|semilogxaxis|semilogyaxis|loglogaxis|polaraxis|groupplot)\}|"
            r"\\(?:addplot|pgfplotsset|usepgfplotslibrary)\b"
        ),
        "pgfplots",
    ),
    (re.compile(r"\\begin\{circuitikz\}|\\ctikzset\b"), "circuitikz"),
    (re.compile(r"\\begin\{forest\}|\\(?:forestset|useforestlibrary)\b"), "forest"),
    (re.compile(r"\\tdplot[A-Za-z]*\b"), "tikz-3dplot"),
    (re.compile(r"\\tkz[A-Z][A-Za-z]*\b"), "tkz-euclide"),
    (re.compile(r"\\chemfig\b"), "chemfig"),
    (re.compile(r"\\Tree\b"), "tikz-qtree"),
)


def extract_pdflatex_error(stdout: str, body_offset: int = 0) -> str:
    """Extract concise, actionable lines from pdflatex stdout on failure."""
    picked: list[str] = []
    for ln in stdout.splitlines():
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


def autodetect_tikz_packages(code: str, existing_pkgs: set[str]) -> list[str]:
    """Detect optional TeX sibling packages implied by TikZ/diagram source."""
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
    return r.stderr.strip() or fallback_err


def rasterize_pdf(pdf_path: Path, png_path: Path, dpi: int, cwd: str) -> str | None:
    """Rasterize PDF to RGBA PNG via Ghostscript (with pdftocairo fallback). Returns error or None."""
    if shutil.which("gs"):
        cmd = [
            "gs", "-q", "-dNOPAUSE", "-dBATCH", "-dSAFER",
            "-sDEVICE=pngalpha", f"-r{dpi}",
            "-dTextAlphaBits=4", "-dGraphicsAlphaBits=4",
            f"-sOutputFile={png_path.name}", pdf_path.name,
        ]
        return _run_converter(cmd, cwd, png_path, "gs failed")

    if shutil.which("pdftocairo"):
        stem = png_path.with_suffix("").name
        cmd = ["pdftocairo", "-png", "-transp", "-r", str(dpi), "-singlefile", pdf_path.name, stem]
        return _run_converter(cmd, cwd, png_path, "pdftocairo failed")

    return "neither gs nor pdftocairo is installed"


def pdf_to_svg(pdf_path: Path, svg_path: Path, cwd: str) -> str | None:
    """Convert PDF to SVG via pdftocairo (with dvisvgm fallback). Returns error or None."""
    if shutil.which("pdftocairo"):
        return _run_converter(
            ["pdftocairo", "-svg", pdf_path.name, svg_path.name], cwd, svg_path, "pdftocairo -svg failed"
        )
    if shutil.which("dvisvgm"):
        return _run_converter(
            ["dvisvgm", "--pdf", "--no-fonts", "--exact-bbox", "-o", svg_path.name, pdf_path.name],
            cwd,
            svg_path,
            "dvisvgm failed",
        )
    return "SVG export requires pdftocairo or dvisvgm"


def _build_rich_tex_doc(
    body: str,
    preamble_lines: str,
    fg_hex: str,
    border: float,
    fmt_path: Path | None,
    *,
    theme: dict[str, str] | None,
    adapt_dark: bool,
    map_white: bool,
    page_bg: str | None,
    compress_pdf: bool,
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
    if page_bg:
        colors += f"\\definecolor{{ltxpagebg}}{{HTML}}{{{page_bg.lstrip('#').upper()}}}\n"

    border_str = f"{max(0.0, border):g}pt"
    compress_line = "" if compress_pdf else "\\pdfcompresslevel=0\\pdfobjcompresslevel=0\n"
    if fmt_path is not None:
        header = f"\\standaloneconfig{{border={border_str}}}\n" if abs(border - 4.0) > 1e-6 else ""
        cmd = ["pdflatex", "-no-shell-escape", f"-fmt={fmt_path}", "-interaction=nonstopmode", "-halt-on-error", "doc.tex"]
    else:
        libs = ",".join(DEFAULT_TIKZ_LIBS)
        header = (
            f"\\documentclass[border={border_str},12pt]{{standalone}}\n"
            "\\usepackage[dvipsnames,svgnames]{xcolor}\n"
            f"\\usepackage{{{base_packages},cancel,tikz,tikz-cd}}\n"
            f"\\usetikzlibrary{{{libs}}}\n"
        )
        cmd = ["pdflatex", "-no-shell-escape", "-interaction=nonstopmode", "-halt-on-error", "doc.tex"]

    doc_setup = "\\pagecolor{ltxpagebg}\n" if page_bg else ""
    doc_setup += "\\color{ltxfg}\n"
    if adapt_dark:
        doc_setup += "\\colorlet{black}{ltxfg}\n"
        if map_white:
            doc_setup += "\\colorlet{white}{ltxbg}\n"

    pre = (preamble_lines.rstrip() + "\n") if preamble_lines.strip() else ""
    prefix = f"{header}{compress_line}{pre}{colors}\\begin{{document}}\n{doc_setup}"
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
    map_white: bool = False,
    page_bg: str | None = None,
    timeout: int = 30,
    compress_pdf: bool = False,
    warm_addon_fmt: bool = False,
    base_packages: str = BASE_PACKAGES,
    _fallback_preamble: str | None = None,
) -> tuple[Path | None, str]:
    """Compile a standalone rich/TikZ document to doc.pdf inside td."""
    orig_preamble = _fallback_preamble if _fallback_preamble is not None else preamble_lines
    if fmt_path is not None and _fallback_preamble is None:
        fmt_path, preamble_lines = select_rich_fmt(preamble_lines, fmt_path, warm_addon=warm_addon_fmt)

    tp = Path(td)
    src, body_offset, cmd = _build_rich_tex_doc(
        body,
        preamble_lines,
        fg_hex,
        border,
        fmt_path,
        theme=theme,
        adapt_dark=adapt_dark,
        map_white=map_white,
        page_bg=page_bg,
        compress_pdf=compress_pdf,
        base_packages=base_packages,
    )
    (tp / "doc.tex").write_text(src, encoding="utf-8")

    try:
        r1 = subprocess.run(cmd, cwd=td, env=safe_tex_env(), capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, str(exc)

    if fmt_path is not None and r1.returncode != 0 and any(
        tok in r1.stdout.lower() for tok in ("stymied", "fatal format file error")
    ):
        try:
            fmt_path.unlink(missing_ok=True)
        except OSError:
            pass
        return compile_rich_pdf(
            body,
            orig_preamble,
            fg_hex,
            border,
            None,
            td,
            theme=theme,
            adapt_dark=adapt_dark,
            map_white=map_white,
            page_bg=page_bg,
            timeout=timeout,
            compress_pdf=compress_pdf,
            warm_addon_fmt=False,
            base_packages=base_packages,
            _fallback_preamble=orig_preamble,
        )

    if r1.returncode == 0 and ("Rerun to get" in r1.stdout or "Please rerun" in r1.stdout):
        try:
            r1 = subprocess.run(cmd, cwd=td, env=safe_tex_env(), capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return None, str(exc)

    pdf = tp / "doc.pdf"
    if r1.returncode != 0 or not pdf.is_file():
        return None, extract_pdflatex_error(r1.stdout, body_offset=body_offset)
    return pdf, ""


def compile_rich_single(
    spec: RenderSpec,
    preamble: str,
    fmt_path: Path | None = None,
    *,
    warm_addon_fmt: bool = False,
    base_packages: str = BASE_PACKAGES,
) -> tuple[RenderedGlyph | None, str]:
    """Compile a single rich equation (TikZ, tikz-cd, cancel, xcolor) via pdflatex + gs."""
    key = spec_key(spec)
    expr = sanitize_expr(spec.expr)
    if spec.is_env:
        em = ENV_BEGIN_RE.match(expr)
        if em and em.group(1) in PGFPLOTS_ENVS:
            body = f"\\begin{{tikzpicture}}\n{expr}\n\\end{{tikzpicture}}"
        else:
            body = expr
    elif spec.display:
        body = f"$\\displaystyle {expr}$"
    else:
        body = f"${expr}$"

    extra_pkgs = autodetect_tikz_packages(body + "\n" + preamble, set())
    extra_pre_parts = [f"\\usepackage{{{pkg}}}" for pkg in extra_pkgs]
    if "pgfplots" in extra_pkgs and "compat=" not in preamble:
        extra_pre_parts.append("\\pgfplotsset{compat=newest}")
    if preamble.strip():
        extra_pre_parts.append(preamble.strip())
    full_preamble = "\n".join(extra_pre_parts)

    adapt_dark = not is_dark_hex(spec.fg)
    with tempfile.TemporaryDirectory(prefix="ltx-rich-") as td:
        tp = Path(td)
        pdf, err = compile_rich_pdf(
            body,
            full_preamble,
            spec.fg,
            3.0,
            fmt_path,
            td,
            adapt_dark=adapt_dark,
            map_white=adapt_dark,
            timeout=25,
            compress_pdf=False,
            warm_addon_fmt=warm_addon_fmt,
            base_packages=base_packages,
        )
        if pdf is None:
            return None, err

        png = tp / "doc.png"
        rerr = rasterize_pdf(pdf, png, spec.dpi, td)
        if rerr is not None:
            return None, rerr

        img_mod, _ = get_pil()
        with img_mod.open(png) as raw_im:
            im = raw_im.convert("RGBA")
            bbox = im.getbbox()
            if not bbox:
                return None, "empty render"
            glyph = save_cache_entry(key, im.crop(bbox), depth=0, height=bbox[3] - bbox[1], has_baseline=False)
            return glyph, ""
