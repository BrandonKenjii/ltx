"""Precompiled LaTeX and pdflatex `.fmt` format cache management."""

from __future__ import annotations

import fcntl
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from ltx_render.constants import BASE_PACKAGES, DEFAULT_TIKZ_LIBS, FMT_DIR, RICH_VERSION, VERSION
from ltx_render.util import atomic_copy, keyed_lock, safe_tex_env

ADDON_FMT_PKGS = frozenset({"pgfplots", "circuitikz", "forest"})
_USEPKG_LINE_RE = re.compile(r"^\\usepackage\{([^{}]+)\}$")

_fmt_locks_guard = threading.Lock()
_fmt_locks: dict[str, tuple[threading.Lock, int]] = {}
_addon_guard = threading.Lock()
_addon_inflight: set[str] = set()
_addon_failed: set[str] = set()


def clear_addon_state() -> None:
    with _addon_guard:
        _addon_failed.clear()


def build_fast_preamble(base_packages: str, preamble: str) -> str:
    """Return the shared fast-path LaTeX document header (used by formats, fast, and slots)."""
    pre = (preamble.rstrip() + "\n") if preamble.strip() else ""
    return (
        "\\documentclass[12pt]{article}\n"
        f"\\usepackage{{{base_packages}}}\n"
        "\\usepackage[active,tightpage]{preview}\n"
        "\\usepackage{varwidth}\n"
        "\\pagestyle{empty}\n"
        f"{pre}"
    )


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


def ensure_format(
    preamble: str,
    preamble_hash: str,
    rebuild: bool = False,
    base_packages: str = BASE_PACKAGES,
) -> Path | None:
    """Build or reuse a precompiled LaTeX .fmt file for fast batch compilation."""
    fmt_name = f"ltxfmt-v{VERSION}-{preamble_hash[:12]}"
    src = build_fast_preamble(base_packages, preamble) + "\\dump\n"
    return _build_format_cached("latex", fmt_name, src, rebuild=rebuild, timeout=30, tmp_prefix="ltxfmt-")


def ensure_rich_format(rebuild: bool = False, addon_pkg: str | None = None) -> Path | None:
    """Build or reuse a precompiled pdflatex .fmt file for rich expression fallback."""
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
    """Rebuild any already-cached single-package addon `.fmt` files and reset failure state."""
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
    """Warm a single-package rich .fmt on a daemon thread without blocking the current compile."""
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

    threading.Thread(target=_worker, name=f"ltx-fmt-{pkg}", daemon=True).start()


def select_rich_fmt(
    preamble_lines: str,
    base_fmt: Path | None,
    *,
    warm_addon: bool = False,
) -> tuple[Path | None, str]:
    """Use an existing single-package addon .fmt when preamble loads one supported heavy package."""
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
