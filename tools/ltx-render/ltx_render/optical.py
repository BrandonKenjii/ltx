"""Terminal font discovery, optical DPI/weight resolution, and stroke-weight compensation."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ltx_render.constants import BASELINE_RATIO, CACHE_DIR, FONT_CACHE_VERSION, HOME
from ltx_render.fonts import AUTO_FONT_ORDER, MATH_FONTS, MathFont, available_math_fonts
from ltx_render.util import atomic_write_text, clamp, get_pil, stat_sig

_KITTY_LEN_RE = re.compile(r"^([+-]?\d+(?:\.\d+)?)\s*(%|px|pt)?$")
_KITTY_FAMILY_RE = re.compile(r'\bfamily=(?:"([^"]+)"|\'([^\']+)\'|(\S+))')
_PCT_RE = re.compile(r"^([+-]?\d+(?:\.\d+)?)\s*%$")


@dataclass(frozen=True)
class TermFontMetrics:
    family: str
    path: str | None
    x_ratio: float           # x-height / cell_height
    cap_ratio: float         # cap-height / cell_height
    baseline_ratio: float    # distance from cell top to baseline / cell_height
    stroke_ratio: float      # stroke width / x-height
    cell_height_pct: float = 100.0
    baseline_shift_pct: float = 0.0
    detected: bool = False


DEFAULT_TERM_FONT = TermFontMetrics(
    family="default (JetBrainsMono 108%)",
    path=None,
    x_ratio=0.386,
    cap_ratio=0.512,
    baseline_ratio=0.753,
    stroke_ratio=0.105,
    cell_height_pct=108.0,
    baseline_shift_pct=0.0,
    detected=False,
)

_term_cache_lock = threading.Lock()
_term_cache_entry: tuple[object, TermFontMetrics] | None = None


def clear_term_cache() -> None:
    global _term_cache_entry
    with _term_cache_lock:
        _term_cache_entry = None

_lut_lock = threading.Lock()
_weight_luts: dict[int, list[int]] = {}


def _parse_kitty_length(raw: str, is_cell: bool, cur: float, font_size: float) -> float:
    tok = raw.strip()
    if not tok:
        return cur
    m = _KITTY_LEN_RE.match(tok)
    if not m:
        return cur
    num = float(m.group(1))
    unit = m.group(2) or "pt"
    if unit == "%":
        if is_cell and tok[0] not in "+-":
            return num
        return (cur + num) if is_cell else num
    nom = max(8.0, font_size * (1.73 if unit == "px" else 1.3))
    delta = (num / nom) * 100.0
    return (100.0 + delta) if is_cell else delta


def _parse_kitty_font_conf(conf_path: Path) -> tuple[str | None, float, float, list[Path]]:
    """Parse kitty.conf (plus up to two include levels) for font_family, cell_height %, baseline %."""
    family: str | None = None
    cell_pct = 100.0
    base_pct = 0.0
    font_size = 11.0
    visited: list[Path] = []
    seen: set[Path] = set()

    def _read(path: Path, depth: int) -> None:
        nonlocal family, cell_pct, base_pct, font_size
        try:
            rp = path.resolve()
        except OSError:
            return
        if rp in seen or not rp.is_file() or depth > 2:
            return
        seen.add(rp)
        visited.append(rp)
        try:
            text = rp.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return
        for raw_ln in text.splitlines():
            ln = raw_ln.strip()
            if not ln or ln.startswith("#"):
                continue
            parts = ln.split(None, 1)
            if len(parts) < 2:
                continue
            key, val = parts[0], parts[1].strip()
            if key == "include":
                inc = Path(os.path.expanduser(val))
                if not inc.is_absolute():
                    inc = rp.parent / inc
                if "*" in inc.name or "?" in inc.name:
                    for match in sorted(inc.parent.glob(inc.name)):
                        _read(match, depth + 1)
                else:
                    _read(inc, depth + 1)
            elif key == "font_family":
                fm = _KITTY_FAMILY_RE.search(val)
                if fm:
                    family = fm.group(1) or fm.group(2) or fm.group(3)
                elif val.lower() != "auto":
                    family = val
            elif key == "font_size":
                try:
                    font_size = max(4.0, float(val))
                except ValueError:
                    pass
            elif key == "modify_font":
                mp = val.split(None, 1)
                if len(mp) == 2:
                    if mp[0] == "cell_height":
                        cell_pct = _parse_kitty_length(mp[1], True, cell_pct, font_size)
                    elif mp[0] == "baseline":
                        base_pct = _parse_kitty_length(mp[1], False, base_pct, font_size)
            elif key == "adjust_line_height":
                cell_pct = _parse_kitty_length(val, True, cell_pct, font_size)
            elif key == "adjust_baseline":
                base_pct = _parse_kitty_length(val, False, base_pct, font_size)

    _read(conf_path, 0)
    return family, clamp(cell_pct, 60.0, 220.0), clamp(base_pct, -30.0, 30.0), visited


def _parse_ghostty_font_conf(conf_path: Path) -> tuple[str | None, float, float, list[Path]]:
    if not conf_path.is_file():
        return None, 100.0, 0.0, []
    family: str | None = None
    cell_pct = 100.0
    base_pct = 0.0
    try:
        for raw_ln in conf_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            ln = raw_ln.strip()
            if not ln or ln.startswith("#") or "=" not in ln:
                continue
            k, v = (x.strip() for x in ln.split("=", 1))
            if k == "font-family" and v and family is None:
                family = v.strip("\"'")
            elif k == "adjust-cell-height" and v:
                m = _PCT_RE.match(v)
                if m:
                    cell_pct = 100.0 + float(m.group(1))
            elif k == "adjust-font-baseline" and v:
                m = _PCT_RE.match(v)
                if m:
                    base_pct = float(m.group(1))
    except OSError:
        return None, 100.0, 0.0, []
    return family, clamp(cell_pct, 60.0, 220.0), clamp(base_pct, -30.0, 30.0), [conf_path]


def _resolve_term_font_config() -> tuple[str | None, float, float, list[Path]]:
    override = os.environ.get("LTX_TERM_FONT", "").strip()
    xdg = Path(os.environ.get("XDG_CONFIG_HOME") or (HOME / ".config"))
    term = os.environ.get("TERM", "").lower()
    term_prog = os.environ.get("TERM_PROGRAM", "").lower()
    kitty_conf = xdg / "kitty" / "kitty.conf"
    ghostty_conf = xdg / "ghostty" / "config"

    is_ghostty = bool(os.environ.get("GHOSTTY_RESOURCES_DIR")) or "ghostty" in term or term_prog == "ghostty"
    is_kitty = bool(os.environ.get("KITTY_WINDOW_ID")) or "kitty" in term or (not is_ghostty and kitty_conf.is_file())

    fam: str | None = None
    cell_pct = 100.0
    base_pct = 0.0
    files: list[Path] = []
    if is_kitty and kitty_conf.is_file():
        fam, cell_pct, base_pct, files = _parse_kitty_font_conf(kitty_conf)
    elif is_ghostty and ghostty_conf.is_file():
        fam, cell_pct, base_pct, files = _parse_ghostty_font_conf(ghostty_conf)
    if override:
        fam = override
    return fam, cell_pct, base_pct, files


def _estimate_stroke_width(crop: Any, x_h: int) -> float:
    w, h = crop.size
    cp = crop.load()
    area = 0
    perim = 0
    for y in range(h):
        for x in range(w):
            if cp[x, y] >= 128:
                area += 1
                if x == 0 or cp[x - 1, y] < 128:
                    perim += 1
                if x == w - 1 or cp[x + 1, y] < 128:
                    perim += 1
                if y == 0 or cp[x, y - 1] < 128:
                    perim += 1
                if y == h - 1 or cp[x, y + 1] < 128:
                    perim += 1
    return (2.0 * area / perim) if perim > 0 else (0.09 * x_h)


def _measure_font_file(font_path: str, cell_height_pct: float, baseline_shift_pct: float) -> TermFontMetrics | None:
    try:
        from PIL import ImageFont

        img_mod, draw_mod = get_pil()
        tf = ImageFont.truetype(font_path, 100)
        asc, desc = tf.getmetrics()
        line_h = max(1, asc + desc)
        bx = tf.getbbox("x", anchor="ls")
        bh = tf.getbbox("H", anchor="ls")
        if not bx or not bh:
            return None
        x_h = max(1, -bx[1])
        cap_h = max(x_h, -bh[1])

        imx = img_mod.new("L", (200, 200), 0)
        draw_mod.Draw(imx).text((20, 140), "x", font=tf, fill=255, anchor="ls")
        bb = imx.getbbox()
        if not bb:
            return None
        sw = _estimate_stroke_width(imx.crop(bb), x_h)
        cell_h = max(line_h * 0.5, line_h * (cell_height_pct / 100.0))
        pad_top = (cell_h - line_h) / 2.0
        base_y = asc + pad_top - (baseline_shift_pct / 100.0) * cell_h
        fam = " ".join(x for x in tf.getname() if x and x != "Regular").strip() or Path(font_path).stem
        return TermFontMetrics(
            family=fam,
            path=font_path,
            x_ratio=round(clamp(x_h / cell_h, 0.22, 0.65), 4),
            cap_ratio=round(clamp(cap_h / cell_h, 0.35, 0.85), 4),
            baseline_ratio=round(clamp(base_y / cell_h, 0.55, 0.90), 4),
            stroke_ratio=round(clamp(sw / x_h, 0.04, 0.22), 4),
            cell_height_pct=round(cell_height_pct, 2),
            baseline_shift_pct=round(baseline_shift_pct, 2),
            detected=True,
        )
    except Exception:
        return None


def _locate_font_file(fam: str | None) -> str | None:
    if fam and Path(os.path.expanduser(fam)).is_file():
        return str(Path(os.path.expanduser(fam)).resolve())
    fc = shutil.which("fc-match")
    if not fc:
        return None
    query = fam if fam else "monospace"
    try:
        r = subprocess.run([fc, "--format=%{file}\n", query], capture_output=True, text=True, timeout=5)
        cand = r.stdout.strip().splitlines()[0].strip() if r.stdout.strip() else ""
        if cand and Path(cand).is_file():
            return cand
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def _read_metrics_cache(
    cache_file: Path, sig_json: list[object], cell_pct: float, base_pct: float
) -> TermFontMetrics | None:
    if not cache_file.is_file():
        return None
    try:
        data = json.loads(cache_file.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("v") == FONT_CACHE_VERSION and data.get("sig") == sig_json:
            fp = data.get("path")
            fsig = data.get("font_sig")
            if fp and list(stat_sig(Path(fp)) or ()) == fsig:
                return TermFontMetrics(
                    family=str(data["family"]),
                    path=fp,
                    x_ratio=float(data["x_ratio"]),
                    cap_ratio=float(data["cap_ratio"]),
                    baseline_ratio=float(data["baseline_ratio"]),
                    stroke_ratio=float(data["stroke_ratio"]),
                    cell_height_pct=float(data.get("cell_height_pct", cell_pct)),
                    baseline_shift_pct=float(data.get("baseline_shift_pct", base_pct)),
                    detected=bool(data.get("detected", True)),
                )
    except Exception:
        pass
    return None


def _write_metrics_cache(cache_file: Path, sig_json: list[object], result: TermFontMetrics) -> None:
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        payload = {
            "v": FONT_CACHE_VERSION,
            "sig": sig_json,
            "font_sig": list(stat_sig(Path(result.path)) or ()) if result.path else None,
            "family": result.family,
            "path": result.path,
            "x_ratio": result.x_ratio,
            "cap_ratio": result.cap_ratio,
            "baseline_ratio": result.baseline_ratio,
            "stroke_ratio": result.stroke_ratio,
            "cell_height_pct": result.cell_height_pct,
            "baseline_shift_pct": result.baseline_shift_pct,
            "detected": result.detected,
        }
        atomic_write_text(
            cache_file,
            json.dumps(payload, separators=(",", ":")),
            stem="font_metrics",
            ext="json",
        )
    except OSError:
        pass


def load_term_font_metrics() -> TermFontMetrics:
    """Detect and measure the active terminal font (cached in memory and on disk)."""
    global _term_cache_entry
    env_sig = (
        os.environ.get("LTX_TERM_FONT", ""),
        bool(os.environ.get("KITTY_WINDOW_ID")),
        bool(os.environ.get("GHOSTTY_RESOURCES_DIR")),
        os.environ.get("TERM_PROGRAM", ""),
    )
    fam, cell_pct, base_pct, conf_files = _resolve_term_font_config()
    conf_sigs = [(str(p), stat_sig(p)) for p in conf_files]
    sig = (env_sig, fam or "", round(cell_pct, 2), round(base_pct, 2), tuple(conf_sigs))
    with _term_cache_lock:
        if _term_cache_entry is not None and _term_cache_entry[0] == sig:
            return _term_cache_entry[1]

    sig_json: list[object] = [
        list(env_sig),
        fam or "",
        round(cell_pct, 2),
        round(base_pct, 2),
        [[p, list(s) if s else None] for p, s in conf_sigs],
    ]
    cache_file = CACHE_DIR / "font_metrics.json"
    cached = _read_metrics_cache(cache_file, sig_json, cell_pct, base_pct)
    if cached is not None:
        with _term_cache_lock:
            _term_cache_entry = (sig, cached)
        return cached

    font_path = _locate_font_file(fam)
    measured = _measure_font_file(font_path, cell_pct, base_pct) if font_path else None
    result = measured if measured is not None else DEFAULT_TERM_FONT
    if result.detected:
        _write_metrics_cache(cache_file, sig_json, result)
    with _term_cache_lock:
        _term_cache_entry = (sig, result)
    return result


@dataclass(frozen=True)
class OpticalProfile:
    font: MathFont
    term: TermFontMetrics
    inline_dpi_factor: float
    display_dpi_factor: float
    weight: float
    baseline_ratio: float
    enabled: bool = True

    def inline_dpi(self, cell_height: float, scale: float = 1.0) -> int:
        return max(72, min(600, round(self.inline_dpi_factor * cell_height * scale)))

    def display_dpi(self, cell_height: float, scale: float = 1.0) -> int:
        return max(96, min(600, round(self.display_dpi_factor * cell_height * scale)))


def _select_math_font(
    font_arg: str | None, avail: set[str], term: TermFontMetrics, optical: bool
) -> tuple[MathFont | None, str | None]:
    fname = (font_arg or "auto").strip().lower()
    if fname == "auto":
        if not optical or term.stroke_ratio <= 0.072:
            return MATH_FONTS["cm"], None
        cands = [MATH_FONTS[n] for n in AUTO_FONT_ORDER if n in avail]
        chosen = min(cands, key=lambda mf: (abs(mf.stroke_ratio - term.stroke_ratio), AUTO_FONT_ORDER.index(mf.name)))
        return chosen, None

    mf = MATH_FONTS.get(fname)
    if mf is None:
        opts = ", ".join(("auto", *MATH_FONTS.keys()))
        return None, f"unknown math font {font_arg!r} (valid: {opts})"
    if fname not in avail:
        missing = ", ".join(mf.probe)
        return None, f"math font {fname!r} is not installed (requires {missing})"
    return mf, None


def _compute_weight(weight_arg: float | None, term: TermFontMetrics, chosen: MathFont, is_light: bool) -> float:
    if weight_arg is not None:
        return round(weight_arg, 3)
    ratio = term.stroke_ratio / max(0.03, chosen.stroke_ratio)
    if ratio <= 1.05:
        return 1.0
    raw_w = 1.0 + 0.50 * math.log2(ratio)
    if is_light:
        return round(clamp(1.0 + (raw_w - 1.0) * 0.65, 1.0, 1.30), 2)
    return round(clamp(raw_w, 1.0, 1.50), 2)


def resolve_optical_profile(
    font_arg: str | None = "auto",
    weight_arg: float | None = None,
    *,
    optical: bool = True,
    is_light: bool = False,
) -> tuple[OpticalProfile | None, str | None]:
    """Resolve math font, optical DPI factors, stroke weight, and baseline ratio."""
    if weight_arg is not None and (not math.isfinite(weight_arg) or weight_arg < 0.7 or weight_arg > 2.0):
        return None, "weight must be between 0.7 and 2.0"

    avail = available_math_fonts()
    term = load_term_font_metrics() if optical else DEFAULT_TERM_FONT
    chosen, err = _select_math_font(font_arg, avail, term, optical)
    if err or chosen is None:
        return None, err

    if not optical:
        w = round(weight_arg, 3) if weight_arg is not None else 1.0
        return OpticalProfile(
            font=chosen,
            term=term,
            inline_dpi_factor=5.2,
            display_dpi_factor=6.5,
            weight=w,
            baseline_ratio=BASELINE_RATIO,
            enabled=False,
        ), None

    x_fac = term.x_ratio * 72.0 / chosen.x_pt
    cap_fac = term.cap_ratio * 72.0 / chosen.cap_pt
    inline_fac = clamp(0.65 * x_fac + 0.35 * cap_fac, 3.2, 8.0)
    display_fac = clamp(inline_fac * 1.25, 4.5, 9.5)
    w = _compute_weight(weight_arg, term, chosen, is_light)

    return OpticalProfile(
        font=chosen,
        term=term,
        inline_dpi_factor=inline_fac,
        display_dpi_factor=display_fac,
        weight=w,
        baseline_ratio=term.baseline_ratio,
        enabled=True,
    ), None


def format_font_info(opt: OpticalProfile, avail: set[str]) -> str:
    t = opt.term
    f = opt.font
    src = t.path or "fallback"
    return (
        f"terminal_font={t.family} ({src}, detected={t.detected})\n"
        f"cell_height_pct={t.cell_height_pct:g}% baseline_shift_pct={t.baseline_shift_pct:g}%\n"
        f"metrics: x_ratio={t.x_ratio:.3f} cap_ratio={t.cap_ratio:.3f} baseline_ratio={opt.baseline_ratio:.3f} stroke_ratio={t.stroke_ratio:.3f}\n"
        f"math_font={f.name} (x_pt={f.x_pt:.2f} cap_pt={f.cap_pt:.2f} stroke_ratio={f.stroke_ratio:.3f})\n"
        f"optical={opt.enabled} inline_dpi_factor={opt.inline_dpi_factor:.2f} display_dpi_factor={opt.display_dpi_factor:.2f} weight={opt.weight:.2f}\n"
        f"available_fonts={','.join(sorted(avail))}"
    )


def optical_to_dict(opt: OpticalProfile, avail: set[str] | None = None) -> dict[str, object]:
    """Serialize an OpticalProfile to a JSON-friendly dictionary."""
    avail_set = avail if avail is not None else available_math_fonts()
    t = opt.term
    f = opt.font
    return {
        "font": {
            "name": f.name,
            "preamble": f.preamble,
            "x_pt": f.x_pt,
            "cap_pt": f.cap_pt,
            "stroke_ratio": f.stroke_ratio,
            "auto_serif": f.auto_serif,
            "replaces_amssymb": f.replaces_amssymb,
        },
        "term": {
            "family": t.family,
            "path": t.path,
            "x_ratio": t.x_ratio,
            "cap_ratio": t.cap_ratio,
            "baseline_ratio": t.baseline_ratio,
            "stroke_ratio": t.stroke_ratio,
            "cell_height_pct": t.cell_height_pct,
            "baseline_shift_pct": t.baseline_shift_pct,
            "detected": t.detected,
        },
        "inline_dpi_factor": opt.inline_dpi_factor,
        "display_dpi_factor": opt.display_dpi_factor,
        "weight": opt.weight,
        "baseline_ratio": opt.baseline_ratio,
        "enabled": opt.enabled,
        "available_fonts": sorted(avail_set),
        "formatted": format_font_info(opt, avail_set),
    }


def apply_stroke_weight(im: Any, weight: float) -> Any:
    """Apply subtle alpha-gamma weight compensation without altering RGB hues."""
    if abs(weight - 1.0) < 0.01:
        return im
    w = clamp(weight, 0.7, 2.0)
    key = round(w * 1000)
    with _lut_lock:
        lut = _weight_luts.get(key)
    if lut is None:
        inv = 1.0 / w
        lut = [min(255, max(0, round(255.0 * ((i / 255.0) ** inv)))) for i in range(256)]
        with _lut_lock:
            _weight_luts[key] = lut
    r, g, b, a = im.split()
    img_mod, _ = get_pil()
    return img_mod.merge("RGBA", (r, g, b, a.point(lut)))
