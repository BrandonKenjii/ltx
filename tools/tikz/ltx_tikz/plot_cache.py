"""PGFPlots coordinate table caching (`\\addplot {expr};` -> cached `.dat` tables)."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from ltx_tikz.constants import PLOT_CACHE_DIR, TIKZ_CACHE_VERSION
from ltx_tikz.lexer import (
    find_env_spans,
    is_in_tex_comment,
    parse_kv_options,
    read_delimited,
    skip_ws_and_comments,
    split_top_level_csv,
    strip_tex_comments,
)
from ltx_tikz.util import atomic_write_text, prune_cache_dir

_MAX_PLOT_FILES = 512

_PLOT_CAP_PREAMBLE = (
    "\\newwrite\\ltxplotout\n"
    "\\pgfplotsset{ltx cap/.style={filter point/.code={"
    "\\immediate\\write\\ltxplotout{#1\\space\\pgfkeysvalueof{/data point/x}\\space\\pgfkeysvalueof{/data point/y}}"
    "}}}\n"
)

_SKIP_PLOT_OPTS_RE = re.compile(
    r"\b(?:xmode\s*=\s*log|ymode\s*=\s*log|zmode\s*=\s*log|hist|boxplot|"
    r"quiver|surf|mesh|patch|contour|scatter|nodes\s+near\s+coords|stack\s+plots|"
    r"raw\s+gnuplot|gnuplot|shell|graphics|matrix|ybar|xbar|error\s+bars|"
    r"restrict\s+[xyz]|x\s+filter|y\s+filter|z\s+filter|filter\s+point|"
    r"x\s+expr|y\s+expr|point\s+meta|table|file|coordinates|expression|"
    r"variable\s+y|parametric|each\s+nth\s+point)\b"
)
_ADDPLOT_RE = re.compile(r"\\addplot(\+)?(?![A-Za-z0-9])")
_VISUAL_PLOT_KEYS = frozenset({
    "draw", "fill", "color", "line width", "draw opacity", "fill opacity",
    "opacity", "text opacity", "dash pattern", "dash phase", "mark",
    "mark size", "mark options", "mark repeat", "mark phase", "forget plot",
    "name path", "area legend", "line legend", "legend image",
    "no marks", "no markers", "only marks", "smooth", "sharp plot",
    "const plot", "const plot mark left", "const plot mark right",
    "const plot mark mid", "jump mark left", "jump mark right",
    "jump mark mid", "ultra thin", "very thin", "thin", "semithick",
    "thick", "very thick", "ultra thick", "solid", "dotted",
    "densely dotted", "loosely dotted", "dashed", "densely dashed",
    "loosely dashed", "dash dot", "densely dash dot", "loosely dash dot",
    "dash dot dot", "densely dash dot dot", "loosely dash dot dot",
    "rounded corners", "line cap", "line join", "miter limit",
})
_COLOR_TOKEN_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]*(?:![0-9.]+(?:![A-Za-z0-9!.]*)?)?$")
_AXIS_MATH_KEYS = frozenset({
    "domain", "domain y", "samples", "samples at", "variable", "trig format",
    "trig format plots", "declare function", "unbounded coords",
    "xmode", "ymode", "zmode", "compat",
})


@dataclass(frozen=True)
class _PlotItem:
    plot_idx: int
    key: str
    axis_idx: int
    cache_path: Path


@dataclass(frozen=True)
class PlotPlan:
    body: str
    preamble_extra: str
    captures: tuple[_PlotItem, ...]


def _normalize_plot_math_opts(opts: str) -> str:
    kept: list[str] = []
    for s, e in split_top_level_csv(opts):
        part = " ".join(strip_tex_comments(opts[s:e]).split())
        if not part:
            continue
        if "=" in part:
            k = part.split("=", 1)[0].strip().lower()
            if k in _VISUAL_PLOT_KEYS:
                continue
            kept.append(part)
        else:
            low = part.lower()
            if low in _VISUAL_PLOT_KEYS or _COLOR_TOKEN_RE.match(part):
                continue
            kept.append(part)
    return ",".join(sorted(kept))


def _plot_cache_key(expr: str, axis_env: str, axis_kv: dict[str, str], plot_opts: str, preamble_hash: str) -> str:
    axis_math = {k: " ".join(v.split()) for k, v in axis_kv.items() if k.lower() in _AXIS_MATH_KEYS}
    norm_expr = " ".join(expr.split())
    norm_opts = _normalize_plot_math_opts(plot_opts)
    payload = f"plot-v{TIKZ_CACHE_VERSION}|{axis_env}|{preamble_hash}|{json.dumps(axis_math, sort_keys=True)}|{norm_opts}|{norm_expr}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def _parse_pgf_float(tok: str) -> str | None:
    if len(tok) < 3 or tok[1] != "Y":
        return None
    flag, body = tok[0], tok[2:].rstrip("]")
    if flag == "0":
        return "0"
    if flag == "1":
        return body
    if flag == "2":
        return "-" + body
    if flag == "3":
        return "nan"
    if flag == "4":
        return "inf"
    if flag == "5":
        return "-inf"
    return None


def _outside_axis_hash(src: str, preamble: str) -> str:
    envs = find_env_spans(src)
    axis_envs = [e for e in envs if e[0] == "axis"]
    outside_chunks: list[str] = []
    prev_end = 0
    for _, b_start, _, _, e_end in axis_envs:
        if b_start >= prev_end:
            outside_chunks.append(strip_tex_comments(src[prev_end:b_start]))
            prev_end = e_end
    outside_chunks.append(strip_tex_comments(src[prev_end:]))
    return hashlib.sha256((preamble + "\x00" + "\n".join(outside_chunks)).encode("utf-8")).hexdigest()[:16]


def prepare_pgfplots_cache(body: str, preamble: str, td: Path, *, hash_body: str | None = None) -> PlotPlan | None:
    """Rewrite standard linear `axis` `\\addplot {expr};` plots to reuse or capture cached `.dat` tables."""
    envs = find_env_spans(body)
    # Only cache plain `axis` (skip semilog*/loglogaxis/polaraxis/groupplot whose filter coords are transformed)
    axis_envs = [e for e in envs if e[0] == "axis"]
    if not axis_envs:
        return None
    if "\\foreach" in strip_tex_comments(body):
        return None

    pre_hash = _outside_axis_hash(hash_body if hash_body is not None else body, preamble)
    edits: list[tuple[int, int, str]] = []
    captures: list[_PlotItem] = []
    plot_idx = 0
    need_capture_axes: set[int] = set()

    for ax_idx, (env, _b_start, b_end, e_start, _e_end) in enumerate(axis_envs):
        pos = skip_ws_and_comments(body, b_end)
        axis_kv: dict[str, str] = {}
        if pos < e_start and body[pos] == "[":
            ag = read_delimited(body, pos, "[", "]")
            if ag is not None and ag[1] <= e_start:
                axis_kv = parse_kv_options(ag[0])
                if _SKIP_PLOT_OPTS_RE.search(strip_tex_comments(ag[0])):
                    continue
        if axis_kv.get("xmode", "").lower() == "log" or axis_kv.get("ymode", "").lower() == "log":
            continue

        cur = b_end
        while True:
            m = _ADDPLOT_RE.search(body, cur, e_start)
            if not m:
                break
            if is_in_tex_comment(body, m.start()):
                cur = m.end()
                continue
            p = skip_ws_and_comments(body, m.end())
            opts_str = ""
            opts_end = -1
            has_opts = False
            if p < e_start and body[p] == "[":
                og = read_delimited(body, p, "[", "]")
                if not og or og[1] > e_start:
                    cur = m.end()
                    continue
                opts_str = og[0]
                opts_end = og[1] - 1
                has_opts = True
                p = skip_ws_and_comments(body, og[1])
            if p >= e_start or body[p] != "{":
                cur = p + 1
                continue
            eg = read_delimited(body, p, "{", "}")
            if not eg or eg[1] > e_start:
                cur = p + 1
                continue
            cur = eg[1]
            tail_p = skip_ws_and_comments(body, eg[1])
            if tail_p >= e_start or body[tail_p] != ";":
                continue
            if _SKIP_PLOT_OPTS_RE.search(strip_tex_comments(opts_str)):
                continue
            expr = eg[0]
            if not expr.strip():
                continue

            pkey = _plot_cache_key(expr, env, axis_kv, opts_str, pre_hash)
            cache_path = PLOT_CACHE_DIR / f"{pkey}.dat"
            cached_ready = False
            try:
                cached_ready = cache_path.is_file() and cache_path.stat().st_size > 0
            except OSError:
                cached_ready = False

            if cached_ready:
                local_name = f"ltx_p{plot_idx}.dat"
                try:
                    shutil.copy2(cache_path, td / local_name)
                except OSError:
                    continue
                edits.append((p, eg[1], f"table[header=false] {{{local_name}}}"))
            else:
                if has_opts:
                    ins = f", ltx cap={plot_idx}" if opts_str.strip() else f"ltx cap={plot_idx}"
                    edits.append((opts_end, opts_end, ins))
                else:
                    # Preserve PGFPlots cycle list when adding options to a bare `\addplot {expr};`
                    plus = "" if m.group(1) else "+"
                    edits.append((m.end(), m.end(), f"{plus}[ltx cap={plot_idx}]"))
                captures.append(_PlotItem(plot_idx=plot_idx, key=pkey, axis_idx=ax_idx, cache_path=cache_path))
                need_capture_axes.add(ax_idx)
            plot_idx += 1

    if not edits:
        return None

    for ax_idx in sorted(need_capture_axes):
        _, b_start, _, _, e_end = axis_envs[ax_idx]
        edits.append((b_start, b_start, f"\\immediate\\openout\\ltxplotout=ltx_raw_{ax_idx}.dat\n"))
        edits.append((e_end, e_end, "\n\\immediate\\closeout\\ltxplotout"))

    edits.sort(key=lambda x: (x[0], x[1]), reverse=True)
    out = body
    for st, en, repl in edits:
        out = out[:st] + repl + out[en:]
    return PlotPlan(
        body=out,
        preamble_extra=_PLOT_CAP_PREAMBLE if captures else "",
        captures=tuple(captures),
    )


def save_pgfplots_captures(plan: PlotPlan, td: Path) -> None:
    if not plan.captures:
        return
    try:
        buckets: dict[int, list[str]] = {c.plot_idx: [] for c in plan.captures}
        for ax_idx in {c.axis_idx for c in plan.captures}:
            raw_path = td / f"ltx_raw_{ax_idx}.dat"
            if not raw_path.is_file():
                continue
            for ln in raw_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                ps = ln.split()
                if len(ps) != 3:
                    continue
                try:
                    pidx = int(ps[0])
                except ValueError:
                    continue
                if pidx not in buckets:
                    continue
                x = _parse_pgf_float(ps[1])
                y = _parse_pgf_float(ps[2])
                if x is not None and y is not None:
                    buckets[pidx].append(f"{x} {y}")
        PLOT_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        for cap in plan.captures:
            rows = buckets[cap.plot_idx]
            if len(rows) < 2:
                continue
            atomic_write_text(cap.cache_path, "\n".join(rows) + "\n", stem=cap.key, ext="dat")
        prune_cache_dir(PLOT_CACHE_DIR, _MAX_PLOT_FILES)
    except OSError:
        pass
