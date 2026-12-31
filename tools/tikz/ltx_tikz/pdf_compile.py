"""TikZ standalone pdflatex compilation, `.fmt` caching, rasterization, and SVG export."""

from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any

from ltx_tikz.constants import (
    BASE_PACKAGES,
    DEFAULT_ACCENT,
    DEFAULT_BG,
    DEFAULT_BORDER,
    DEFAULT_FG_DARK,
    DEFAULT_TIKZ_LIBS,
    FMT_DIR,
    IMG_CACHE_DIR,
    PGFPLOTS_ENVS,
    PRELOADED_RICH_PACKAGES,
    RICH_VERSION,
)
from ltx_tikz.render_client import RenderedGlyph
from ltx_tikz.util import atomic_copy, atomic_tmp, keyed_lock, safe_tex_env

ADDON_FMT_PKGS = frozenset({"pgfplots", "circuitikz", "forest"})
_USEPKG_LINE_RE = re.compile(r"^\\usepackage\{([^{}]+)\}$")
_LINE_ERR_RE = re.compile(r"^l\.(\d+)\b(.*)$")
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

_fmt_locks_guard = threading.Lock()
_fmt_locks: dict[str, tuple[threading.Lock, int]] = {}
_addon_guard = threading.Lock()
_addon_inflight: set[str] = set()
_addon_failed: set[str] = set()


def clear_addon_state() -> None:
    with _addon_guard:
        _addon_failed.clear()


def save_cache_entry(key: str, im: Any, depth: int, height: int, has_baseline: bool) -> RenderedGlyph:
    IMG_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    png_path = IMG_CACHE_DIR / f"{key}.png"
    meta_path = IMG_CACHE_DIR / f"{key}.json"
    tmp_png = atomic_tmp(IMG_CACHE_DIR, key, "png")
    tmp_meta = atomic_tmp(IMG_CACHE_DIR, key, "json")
    try:
        im.save(tmp_png, format="PNG", compress_level=1, optimize=False)
        meta = {"w": im.width, "h": im.height, "depth": depth, "height": height, "has_baseline": has_baseline}
        tmp_meta.write_text(json.dumps(meta, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp_png, png_path)
        os.replace(tmp_meta, meta_path)
    except BaseException:
        tmp_png.unlink(missing_ok=True)
        tmp_meta.unlink(missing_ok=True)
        raise
    return RenderedGlyph(png_path=png_path, **meta)


def load_cache_entry(key: str) -> RenderedGlyph | None:
    png_path = IMG_CACHE_DIR / f"{key}.png"
    meta_path = IMG_CACHE_DIR / f"{key}.json"
    if not (png_path.is_file() and meta_path.is_file()):
        return None
    try:
        if png_path.stat().st_size <= 0:
            return None
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        w = int(meta["w"])
        h = int(meta["h"])
        if w <= 0 or h <= 0:
            return None
        return RenderedGlyph(
            png_path=png_path,
            w=w,
            h=h,
            depth=int(meta["depth"]),
            height=int(meta["height"]),
            has_baseline=bool(meta["has_baseline"]),
        )
    except Exception:
        return None


def _build_format_cached(
    engine: str,
    fmt_name: str,
    src: str,
    *,
    rebuild: bool,
    timeout: int,
    tmp_prefix: str,
) -> Path | None:
    try:
        FMT_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    fmt_path = FMT_DIR / f"{fmt_name}.fmt"
    if fmt_path.is_file() and not rebuild:
        return fmt_path

    lock_path = FMT_DIR / f"{fmt_name}.lock"
    with keyed_lock(_fmt_locks, _fmt_locks_guard, fmt_name):
        try:
            with open(lock_path, "w") as lf:
                fcntl.flock(lf, fcntl.LOCK_EX)
                if fmt_path.is_file() and not rebuild:
                    return fmt_path
                if rebuild:
                    fmt_path.unlink(missing_ok=True)
                with tempfile.TemporaryDirectory(prefix=tmp_prefix) as td:
                    tp = Path(td)
                    (tp / "fmt.tex").write_text(src, encoding="utf-8")
                    try:
                        res = subprocess.run(
                            [engine, "-no-shell-escape", "-ini", f"-jobname={fmt_name}", f"&{engine}", r"\input{fmt.tex}"],
                            cwd=td,
                            env=safe_tex_env(),
                            capture_output=True,
                            text=True,
                            timeout=timeout,
                        )
                    except (OSError, subprocess.TimeoutExpired):
                        return None
                    built = tp / f"{fmt_name}.fmt"
                    if res.returncode == 0 and built.is_file():
                        atomic_copy(built, fmt_path, stem=fmt_name, ext="fmt")
                        return fmt_path
        except OSError:
            return None
    return None


def ensure_rich_format(rebuild: bool = False, addon_pkg: str | None = None) -> Path | None:
    """Build or reuse a precompiled pdflatex .fmt file for fast TikZ compilation."""
    if not shutil.which("pdflatex"):
        return None
    if addon_pkg is not None and addon_pkg not in ADDON_FMT_PKGS:
        return None
    fmt_name = f"ltxrich-v{RICH_VERSION}-{addon_pkg}" if addon_pkg else f"ltxrich-v{RICH_VERSION}"
    libs = ",".join(DEFAULT_TIKZ_LIBS)
    extra = f"\\usepackage{{{addon_pkg}}}\n" if addon_pkg else ""
    src = (
        "\\documentclass[border=4pt,12pt]{standalone}\n"
        "\\usepackage[dvipsnames,svgnames]{xcolor}\n"
        f"\\usepackage{{{BASE_PACKAGES},varwidth,cancel,tikz,tikz-cd}}\n"
        f"\\usetikzlibrary{{{libs}}}\n"
        f"{extra}"
        "\\dump\n"
    )
    return _build_format_cached("pdflatex", fmt_name, src, rebuild=rebuild, timeout=60, tmp_prefix="ltxrichfmt-")


def rebuild_existing_addon_fmts() -> list[Path]:
    clear_addon_state()
    rebuilt: list[Path] = []
    for pkg in sorted(ADDON_FMT_PKGS):
        addon_path = FMT_DIR / f"ltxrich-v{RICH_VERSION}-{pkg}.fmt"
        if addon_path.is_file():
            res = ensure_rich_format(rebuild=True, addon_pkg=pkg)
            if res is not None:
                rebuilt.append(res)
    return rebuilt


def schedule_addon_fmt_build(pkg: str) -> None:
    if pkg not in ADDON_FMT_PKGS:
        return
    if (FMT_DIR / f"ltxrich-v{RICH_VERSION}-{pkg}.fmt").is_file():
        return
    with _addon_guard:
        if pkg in _addon_inflight or pkg in _addon_failed:
            return
        _addon_inflight.add(pkg)

    def _worker() -> None:
        built = None
        try:
            built = ensure_rich_format(rebuild=False, addon_pkg=pkg)
        finally:
            with _addon_guard:
                _addon_inflight.discard(pkg)
                if built is None:
                    _addon_failed.add(pkg)

    threading.Thread(target=_worker, name=f"tikz-fmt-{pkg}", daemon=True).start()


def select_rich_fmt(
    preamble_lines: str,
    base_fmt: Path | None,
    *,
    warm_addon: bool = False,
) -> tuple[Path | None, str]:
    lines = preamble_lines.splitlines()
    found_addons: list[str] = []
    for ln in lines:
        m = _USEPKG_LINE_RE.match(ln.strip())
        if not m:
            continue
        for p in (x.strip() for x in m.group(1).split(",") if x.strip()):
            if p in ADDON_FMT_PKGS and p not in found_addons:
                found_addons.append(p)

    if len(found_addons) == 1:
        pkg = found_addons[0]
        addon_path = FMT_DIR / f"ltxrich-v{RICH_VERSION}-{pkg}.fmt"
        if addon_path.is_file():
            kept: list[str] = []
            for ln in lines:
                m = _USEPKG_LINE_RE.match(ln.strip())
                if m:
                    pkgs = [p.strip() for p in m.group(1).split(",") if p.strip() and p.strip() != pkg]
                    if pkgs:
                        kept.append(f"\\usepackage{{{','.join(pkgs)}}}")
                    continue
                kept.append(ln)
            return addon_path, "\n".join(kept)
        if warm_addon:
            schedule_addon_fmt_build(pkg)
    return base_fmt, preamble_lines


def extract_pdflatex_error(output: str, body_offset: int = 0) -> str:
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


def autodetect_tikz_packages(code: str, existing_pkgs: set[str]) -> list[str]:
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
    return r.stderr.strip() or r.stdout.strip() or fallback_err


def rasterize_pdf(pdf_path: Path, png_path: Path, dpi: int, cwd: str) -> str | None:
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


def pdf_to_svg(pdf_path: Path, svg_path: Path, cwd: str) -> str | None:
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

    doc_setup = "\\pagecolor{ltxpagebg}\n" if page_bg else ""
    doc_setup += "\\color{ltxfg}\n"
    if adapt_dark:
        doc_setup += "\\colorlet{black}{ltxfg}\n"
        if map_white:
            doc_setup += "\\colorlet{white}{ltxbg}\n"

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
    map_white: bool = False,
    page_bg: str | None = None,
    timeout: int = 30,
    compress_pdf: bool = False,
    warm_addon_fmt: bool = False,
    base_packages: str = BASE_PACKAGES,
    _fallback_preamble: str | None = None,
) -> tuple[Path | None, str]:
    """Compile a standalone TikZ document to doc.pdf inside td."""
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

    combined = r1.stdout + "\n" + r1.stderr
    if eff_fmt is not None and r1.returncode != 0 and any(tok in combined.lower() for tok in _STALE_FMT_TOKENS):
        try:
            eff_fmt.unlink(missing_ok=True)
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
            combined = r1.stdout + "\n" + r1.stderr
        except (OSError, subprocess.TimeoutExpired) as exc:
            return None, str(exc)

    pdf = tp / "doc.pdf"
    if r1.returncode != 0 or not pdf.is_file():
        return None, extract_pdflatex_error(combined, body_offset=body_offset)
    return pdf, ""
