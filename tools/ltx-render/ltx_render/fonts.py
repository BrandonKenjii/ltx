"""Math font catalog and cached TeX Live availability probing."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from ltx_render.constants import CACHE_DIR, FONT_CACHE_VERSION
from ltx_render.util import atomic_write_text, stat_sig


@dataclass(frozen=True)
class MathFont:
    name: str
    preamble: str
    probe: tuple[str, ...]
    x_pt: float         # measured x-height in pt at 12pt
    cap_pt: float       # measured cap-height in pt at 12pt
    stroke_ratio: float # stroke width (2*area/perimeter) / x-height
    auto_serif: bool = True
    replaces_amssymb: bool = False


MATH_FONTS: dict[str, MathFont] = {
    "cm": MathFont("cm", "", (), 5.40, 8.16, 0.060, auto_serif=True),
    "mlmodern": MathFont("mlmodern", r"\usepackage{mlmodern}", ("mlmodern.sty", "mlmr10.tfm", "mlmmi10.tfm"), 5.40, 8.16, 0.088, auto_serif=True),
    "stix2": MathFont("stix2", r"\usepackage{stix2}", ("stix2.sty", "stix2-mathrm.tfm", "stix2-mathit.tfm"), 5.64, 8.04, 0.090, auto_serif=True, replaces_amssymb=True),
    "newpx": MathFont("newpx", r"\usepackage{newpxtext,newpxmath}", ("newpxtext.sty", "newpxmath.sty", "zplr7m.tfm"), 5.64, 8.28, 0.088, auto_serif=True, replaces_amssymb=True),
    "mathpazo": MathFont("mathpazo", r"\usepackage{mathpazo}", ("mathpazo.sty", "pplr7t.tfm", "zplm7m.tfm"), 5.64, 8.28, 0.084, auto_serif=True),
    "newtx": MathFont("newtx", r"\usepackage{newtxtext,newtxmath}", ("newtxtext.sty", "newtxmath.sty", "ntxmi.tfm"), 5.52, 8.04, 0.086, auto_serif=True, replaces_amssymb=True),
    "mathptmx": MathFont("mathptmx", r"\usepackage{mathptmx}", ("mathptmx.sty", "ptmr7t.tfm", "zptmcm7m.tfm"), 5.40, 8.04, 0.084, auto_serif=True),
    "euler": MathFont("euler", r"\usepackage{euler}", ("euler.sty", "eurm10.tfm"), 5.76, 8.16, 0.082, auto_serif=False),
    "sfmath": MathFont("sfmath", r"\usepackage{sfmath}", ("sfmath.sty", "cmss10.tfm", "cmssi10.tfm"), 5.28, 8.28, 0.093, auto_serif=False),
    "sansmath": MathFont("sansmath", "\\usepackage{sansmath}\n\\AtBeginDocument{\\sansmath}", ("sansmath.sty", "cmss10.tfm", "cmssi10.tfm"), 5.28, 8.28, 0.093, auto_serif=False),
}
AUTO_FONT_ORDER = ("mlmodern", "stix2", "newpx", "mathpazo", "newtx", "mathptmx", "cm")

_LSR_PATHS = (
    Path("/usr/share/texmf-dist/ls-R"),
    Path("/usr/local/texlive/texmf-local/ls-R"),
)

_cache_lock = threading.Lock()
_cache_entry: tuple[object, set[str]] | None = None


def clear_font_cache() -> None:
    global _cache_entry
    with _cache_lock:
        _cache_entry = None


def _read_font_cache(cache_file: Path, sig_json: list[object]) -> set[str] | None:
    if not cache_file.is_file():
        return None
    try:
        data = json.loads(cache_file.read_text(encoding="utf-8"))
        if (
            isinstance(data, dict)
            and data.get("v") == FONT_CACHE_VERSION
            and data.get("sig") == sig_json
            and (time.time() - float(data.get("ts", 0))) < 86400
            and isinstance(data.get("fonts"), list)
        ):
            return {f for f in data["fonts"] if f in MATH_FONTS} | {"cm"}
    except Exception:
        pass
    return None


def _write_font_cache(cache_file: Path, sig_json: list[object], avail: set[str]) -> None:
    try:
        payload = {"v": FONT_CACHE_VERSION, "sig": sig_json, "ts": time.time(), "fonts": sorted(avail)}
        atomic_write_text(cache_file, json.dumps(payload, separators=(",", ":")), stem="fonts", ext="json")
    except OSError:
        pass


def available_math_fonts() -> set[str]:
    """Return names of MATH_FONTS whose .sty and required .tfm files are installed."""
    global _cache_entry
    kpse = shutil.which("kpsewhich")
    sig = (kpse or "", *(stat_sig(p) for p in _LSR_PATHS))
    with _cache_lock:
        if _cache_entry is not None and _cache_entry[0] == sig:
            return set(_cache_entry[1])

    cache_file = CACHE_DIR / "fonts.json"
    sig_json: list[object] = [kpse or "", [list(x) if x else None for x in sig[1:]]]
    cached = _read_font_cache(cache_file, sig_json)
    if cached is not None:
        with _cache_lock:
            _cache_entry = (sig, cached)
        return set(cached)

    found_files: set[str] = set()
    probe_ok = True
    if kpse:
        probes = sorted({p for mf in MATH_FONTS.values() for p in mf.probe})
        if probes:
            try:
                r = subprocess.run([kpse, *probes], capture_output=True, text=True, timeout=10)
                for ln in r.stdout.splitlines():
                    st = ln.strip()
                    if st:
                        found_files.add(Path(st).name)
            except (OSError, subprocess.TimeoutExpired):
                probe_ok = False

    avail = {name for name, mf in MATH_FONTS.items() if all(p in found_files for p in mf.probe)}
    avail.add("cm")
    if probe_ok:
        _write_font_cache(cache_file, sig_json, avail)
        with _cache_lock:
            _cache_entry = (sig, avail)
    return set(avail)
