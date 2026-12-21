"""Incremental TikZ/PGFPlots caching: PDF label-slot patching and coordinate table caching."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ltx.constants import (
    BASE_PACKAGES,
    IMG_CACHE_DIR,
    LAYER_CACHE_DIR,
    PGFPLOTS_ENVS,
    PLOT_CACHE_DIR,
    RICH_VERSION,
    TIKZ_CACHE_VERSION,
)
from ltx.render.cache import load_cache_entry, save_cache_entry
from ltx.render.fast import DVIPNG_PAGE_RE
from ltx.render.formats import ensure_format
from ltx.render.pdf import rasterize_pdf
from ltx.render.types import RenderedGlyph
from ltx.scanner import is_escaped
from ltx.theme import hex_to_rgb
from ltx.tikz.lexer import read_delimited, skip_ws_and_comments, strip_tex_comments
from ltx.util import atomic_tmp, get_pil, safe_tex_env

# Standard 12pt LaTeX font sizes (pt) for optical font matching in slot overlays
_SIZE_CMDS_12PT: tuple[tuple[float, str], ...] = (
    (6.0, r"\tiny"),
    (8.0, r"\scriptsize"),
    (9.96, r"\footnotesize"),
    (10.91, r"\small"),
    (11.96, ""),
    (14.35, r"\large"),
    (17.22, r"\Large"),
    (20.66, r"\LARGE"),
    (24.79, r"\huge"),
)
_NORMALSZ_PT = 11.9552

_AXIS_LABEL_KEYS = ("xlabel", "ylabel", "zlabel", "title", "subtitle")
_AXIS_OPT_KEY_RE = re.compile(r"(?:^|,)\s*(xlabel|ylabel|zlabel|title|subtitle)\s*=\s*")
_NODE_CMD_RE = re.compile(r"\\node(?![A-Za-z])|\bnode(?![A-Za-z])")
_ENV_RE = re.compile(r"\\(begin|end)\{([A-Za-z*]+)\}")
_ANCHOR_RE = re.compile(r"\banchor\s*=\s*([a-z]+(?:\s+[a-z]+)?)\b")
_AXIS_LINES_RE = re.compile(r"\baxis\s+lines\s*\*?\s*=\s*([a-z]+)")
_LEGEND_DRAW_NONE_RE = re.compile(r"\bdraw\s*=\s*none\b")
_STYLE_MIN_W_RE = re.compile(r"\bminimum\s+(?:width|size)\b")
_STYLE_MIN_H_RE = re.compile(r"\bminimum\s+(?:height|size)\b")
_STYLE_ALIGN_RE = re.compile(r"\balign\s*=")
_REF_PARENS_RE = re.compile(r"\(([A-Za-z0-9_.:-]+)\)")
_REF_OF_RE = re.compile(r"\bof\s+([A-Za-z0-9_.:-]+)")
_SKIP_NODE_TEXT_RE = re.compile(
    r"\\\\|\\(?:par|begin|end|tikz|foreach|color|textcolor|colorbox|fcolorbox|"
    r"pagecolor|definecolor|colorlet|node|draw|fill|path|coord|ref|pgf|includegraphics)\b"
)
_SKIP_PLOT_OPTS_RE = re.compile(
    r"\b(?:xmode\s*=\s*log|ymode\s*=\s*log|zmode\s*=\s*log|hist|boxplot|"
    r"quiver|surf|mesh|patch|contour|scatter|nodes\s+near\s+coords|"
    r"raw\s+gnuplot|gnuplot|shell|graphics|matrix|ybar|xbar|error\s+bars|"
    r"restrict\s+[xyz]|x\s+filter|y\s+filter|z\s+filter|filter\s+point|"
    r"x\s+expr|y\s+expr|point\s+meta|table|file|coordinates|expression|"
    r"variable\s+y|parametric|each\s+nth\s+point)\b"
)
_ADDPLOT_RE = re.compile(r"\\addplot(\+)?(?![A-Za-z])")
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
    "unbounded coords", "xmode", "ymode", "zmode", "compat",
})
_SLOT_PREAMBLE = (
    "\\newbox\\ltxslotbox\n"
    "\\newcommand{\\ltxslot}[2]{%\n"
    "  \\setbox\\ltxslotbox=\\hbox{#2}%\n"
    "  \\pdfliteral{q /LTX <</s (#1) /w (\\the\\wd\\ltxslotbox) /h (\\the\\ht\\ltxslotbox) /d (\\the\\dp\\ltxslotbox)>> BDC}%\n"
    "  \\box\\ltxslotbox\n"
    "  \\pdfliteral{EMC Q}%\n"
    "}\n"
)
_PLOT_CAP_PREAMBLE = (
    "\\newwrite\\ltxplotout\n"
    "\\pgfplotsset{ltx cap/.style={filter point/.code={"
    "\\immediate\\write\\ltxplotout{#1\\space\\pgfkeysvalueof{/data point/x}\\space\\pgfkeysvalueof{/data point/y}}"
    "}}}\n"
)
_SKIP_FAST_PRE_RE = re.compile(
    r"^\\(?:usepackage(?:\[[^\]]*\])?\{(?:pgfplots|circuitikz|forest|tikz|"
    r"tikz-cd|tikz-3dplot|tkz-euclide|chemfig|tikz-qtree|xcolor|standalone)\}|"
    r"usetikzlibrary|usepgflibrary|usepgfplotslibrary|useforestlibrary|"
    r"tikzset|pgfplotsset|ctikzset|forestset|tikzstyle|"
    r"pgfdeclarelayer|pgfsetlayers|tdplotsetmaincoords|standaloneconfig)\b"
)

_MEDIABOX_RE = re.compile(rb"/MediaBox\s*\[\s*(-?[0-9.]+)\s+(-?[0-9.]+)\s+(-?[0-9.]+)\s+(-?[0-9.]+)\s*\]")
_STREAM_RE = re.compile(rb"<<([^>]*?/Length\s+(\d+)[^>]*?)>>\s*stream\r?\n", re.S)
_SLOT_TAG_RE = re.compile(
    r"q /LTX <</s \((\d+)\) /w \(([0-9.-]+)pt\) /h \(([0-9.-]+)pt\) /d \(([0-9.-]+)pt\)>> BDC(.*?)EMC Q",
    re.S,
)
_TOKEN_RE = re.compile(
    r"(?:q /LTX <</s \((\d+)\) /w \(([0-9.-]+)pt\) /h \(([0-9.-]+)pt\) /d \(([0-9.-]+)pt\)>> BDC.*?EMC Q)"
    r"|(-?[0-9.]+)\s+(-?[0-9.]+)\s+(-?[0-9.]+)\s+(-?[0-9.]+)\s+(-?[0-9.]+)\s+(-?[0-9.]+)\s+cm"
    r"|([0-9.]+)\s+([0-9.]+)\s+([0-9.]+)\s+rg"
    r"|([0-9.]+)\s+g"
    r"|(\bq\b)|(\bQ\b)",
    re.S,
)
_TF_RE = re.compile(r"/\S+\s+([0-9.]+)\s+Tf")
_SLOT_METRIC_RE = re.compile(r"LTXSLOT:(\d+):([0-9.-]+)pt:([0-9.-]+)pt:([0-9.-]+)pt")

_layer_lock = threading.Lock()
_fast_fmt_guard = threading.Lock()
_fast_fmt_memo: dict[str, Path | None] = {}
_MAX_LAYER_FILES = 180
_MAX_PLOT_FILES = 512


@dataclass(frozen=True)
class SlotSpec:
    slot_id: int
    kind: str  # "axis_label" | "legend" | "node"
    content: str
    start: int
    end: int
    halign: str  # "left" | "center" | "right"
    valign: str  # "bottom" | "center" | "top" | "base"
    has_min_box: bool = False
    node_name: str = ""
    legend_group: int = -1
    legend_boxed: bool = False
    in_axis: bool = False


@dataclass(frozen=True)
class SlotPlan:
    template_body: str
    tagged_body: str
    slots: tuple[SlotSpec, ...]


@dataclass(frozen=True)
class _PlotItem:
    plot_idx: int
    key: str
    expr_start: int
    expr_end: int
    opts_end: int  # index right before closing ']'
    has_opts: bool
    axis_idx: int
    cache_path: Path


@dataclass(frozen=True)
class PlotPlan:
    body: str
    preamble_extra: str
    captures: tuple[_PlotItem, ...]
    hits: int


def _prune_dir(directory: Path, max_files: int) -> None:
    try:
        files = [p for p in directory.iterdir() if p.is_file() and ".tmp." not in p.name]
        if len(files) <= max_files:
            return
        files.sort(key=lambda p: p.stat().st_mtime)
        for p in files[: len(files) - max_files]:
            p.unlink(missing_ok=True)
    except OSError:
        pass


def _split_top_level_csv(text: str) -> list[tuple[int, int]]:
    """Return (start, end) ranges of comma-separated items at brace/bracket depth 0."""
    items: list[tuple[int, int]] = []
    n = len(text)
    depth = 0
    start = 0
    i = 0
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "%":
            nl = text.find("\n", i + 1)
            i = n if nl == -1 else nl + 1
            continue
        if ch in "{[":
            depth += 1
        elif ch in "}]":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            items.append((start, i))
            start = i + 1
        i += 1
    if start < n:
        items.append((start, n))
    return items


def _parse_axis_kv(opts: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for s, e in _split_top_level_csv(opts):
        part = opts[s:e].strip()
        if not part:
            continue
        eq = -1
        depth = 0
        for i, ch in enumerate(part):
            if ch in "{[":
                depth += 1
            elif ch in "}]":
                depth = max(0, depth - 1)
            elif ch == "=" and depth == 0:
                eq = i
                break
        if eq == -1:
            out[part.strip()] = ""
        else:
            k = part[:eq].strip()
            v = part[eq + 1 :].strip()
            if v.startswith("{") and v.endswith("}"):
                grp = read_delimited(v, 0, "{", "}")
                if grp and grp[1] == len(v):
                    v = grp[0]
            out[k] = v
    return out


def _anchor_to_align(anchor: str) -> tuple[str, str] | None:
    a = " ".join(anchor.lower().split())
    mapping = {
        "center": ("center", "center"),
        "mid": ("center", "center"),
        "north": ("center", "top"),
        "south": ("center", "bottom"),
        "west": ("left", "center"),
        "east": ("right", "center"),
        "north west": ("left", "top"),
        "north east": ("right", "top"),
        "south west": ("left", "bottom"),
        "south east": ("right", "bottom"),
        "base": ("center", "base"),
        "base west": ("left", "base"),
        "base east": ("right", "base"),
        "mid west": ("left", "center"),
        "mid east": ("right", "center"),
        "above": ("center", "bottom"),
        "below": ("center", "top"),
        "left": ("right", "center"),
        "right": ("left", "center"),
        "above left": ("right", "bottom"),
        "above right": ("left", "bottom"),
        "below left": ("right", "top"),
        "below right": ("left", "top"),
    }
    return mapping.get(a)


def _node_align_from_opts(opts_str: str) -> tuple[str, str] | None:
    am = _ANCHOR_RE.search(opts_str)
    if am:
        res = _anchor_to_align(am.group(1))
        if res is not None:
            return res
    halign = "center"
    valign = "center"
    saw_dir = False
    for s, e in _split_top_level_csv(opts_str):
        tok = " ".join(opts_str[s:e].strip().lower().split())
        if tok in ("above", "below", "left", "right", "above left", "above right", "below left", "below right"):
            res = _anchor_to_align(tok)
            if res is not None:
                halign, valign = res
                saw_dir = True
        elif tok.startswith("above=") or tok.startswith("above ="):
            valign, saw_dir = "bottom", True
        elif tok.startswith("below=") or tok.startswith("below ="):
            valign, saw_dir = "top", True
        elif tok.startswith("left=") or tok.startswith("left ="):
            halign, saw_dir = "right", True
        elif tok.startswith("right=") or tok.startswith("right ="):
            halign, saw_dir = "left", True
    if saw_dir:
        return halign, valign
    # Default TikZ node anchor is center
    return ("center", "center")


def _axis_label_align(key: str, axis_kv: dict[str, str]) -> tuple[str, str] | None:
    style = axis_kv.get(f"{key} style", "") + "," + axis_kv.get(f"every axis {key[0]} label", "")
    am = _ANCHOR_RE.search(style)
    if am:
        return _anchor_to_align(am.group(1))
    if key == "title" or key == "subtitle":
        return ("center", "bottom")
    axis_lines = axis_kv.get("axis lines", axis_kv.get("axis lines*", "box")).strip().lower()
    if axis_lines in ("middle", "center"):
        if key == "xlabel":
            return ("left", "center")
        if key == "ylabel":
            return ("center", "bottom")
        return None
    if key == "xlabel":
        return ("center", "top")
    if key == "ylabel":
        return ("center", "bottom")
    return None


def _is_safe_slot_content(content: str) -> bool:
    s = content.strip()
    if not s or len(s) > 400:
        return False
    if _SKIP_NODE_TEXT_RE.search(s):
        return False
    # Skip content containing TikZ/pgf macro loops like \i, \op inside strings if any
    return True


def _find_env_spans(text: str) -> list[tuple[str, int, int, int, int]]:
    """Return list of (env_name, begin_start, body_start, end_start, end_end) for top-level/axis envs."""
    stack: list[tuple[str, int, int]] = []
    out: list[tuple[str, int, int, int, int]] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            if text.startswith("\\begin{", i) or text.startswith("\\end{", i):
                em = _ENV_RE.match(text, i)
                if em:
                    kind, env = em.group(1), em.group(2)
                    if kind == "begin":
                        stack.append((env, i, em.end()))
                    else:
                        for idx in range(len(stack) - 1, -1, -1):
                            if stack[idx][0] == env:
                                _, b_start, b_end = stack[idx]
                                del stack[idx:]
                                out.append((env, b_start, b_end, i, em.end()))
                                break
                    i = em.end()
                    continue
            i += 2
            continue
        if ch == "%":
            nl = text.find("\n", i + 1)
            i = n if nl == -1 else nl + 1
            continue
        i += 1
    return out


def _collect_foreach_ranges(text: str) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    pat = re.compile(r"\\foreach\b")
    n = len(text)
    pos = 0
    while True:
        m = pat.search(text, pos)
        if not m:
            break
        i = m.end()
        # Skip until opening '{' of foreach body (after `in {list}`)
        saw_in = False
        while i < n:
            i = skip_ws_and_comments(text, i)
            if i >= n:
                break
            if text.startswith("in", i) and (i + 2 >= n or not text[i + 2].isalpha()):
                saw_in = True
                i += 2
                i = skip_ws_and_comments(text, i)
                if i < n and text[i] == "{":
                    grp = read_delimited(text, i, "{", "}")
                    if grp:
                        i = grp[1]
                        continue
            if saw_in and text[i] == "{":
                body_grp = read_delimited(text, i, "{", "}")
                if body_grp:
                    ranges.append((m.start(), body_grp[1]))
                    pos = body_grp[1]
                    break
                pos = i + 1
                break
            if text[i] == ";":
                ranges.append((m.start(), i + 1))
                pos = i + 1
                break
            i += 1
        else:
            break
    return ranges


def _is_in_tex_comment(text: str, pos: int) -> bool:
    ln_start = text.rfind("\n", 0, pos) + 1
    ci = ln_start
    while ci < pos:
        if text[ci] == "\\" and ci + 1 < pos:
            ci += 2
            continue
        if text[ci] == "%":
            return True
        ci += 1
    return False


def _in_ranges(pos: int, ranges: list[tuple[int, int]]) -> bool:
    return any(s <= pos < e for s, e in ranges)


def _node_ref_counts(text: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for m in _REF_PARENS_RE.finditer(text):
        nm = m.group(1)
        counts[nm] = counts.get(nm, 0) + 1
    for m in _REF_OF_RE.finditer(text):
        nm = m.group(1)
        counts[nm] = counts.get(nm, 0) + 1
    return counts


def _scan_axis_slots(
    body: str,
    axis_start: int,
    axis_body_start: int,
    axis_end_start: int,
    legend_group: int,
    slots: list[SlotSpec],
) -> None:
    pos = skip_ws_and_comments(body, axis_body_start)
    axis_kv: dict[str, str] = {}
    opt_start = -1
    opt_str = ""
    if pos < axis_end_start and body[pos] == "[":
        grp = read_delimited(body, pos, "[", "]")
        if grp is not None and grp[1] <= axis_end_start:
            opt_str = grp[0]
            opt_start = pos + 1
            axis_kv = _parse_axis_kv(opt_str)
            # Tag xlabel/ylabel/zlabel/title/subtitle inside axis options
            for s, e in _split_top_level_csv(opt_str):
                item = opt_str[s:e]
                m = re.match(r"^(\s*)(xlabel|ylabel|zlabel|title|subtitle)(\s*=\s*)(.*)$", item, re.S)
                if not m:
                    continue
                key = m.group(2)
                align = _axis_label_align(key, axis_kv)
                if align is None:
                    continue
                val_rel = s + len(m.group(1)) + len(m.group(2)) + len(m.group(3))
                val_abs = opt_start + val_rel
                if val_abs < len(body) and body[val_abs] == "{":
                    vgrp = read_delimited(body, val_abs, "{", "}")
                    if vgrp and _is_safe_slot_content(vgrp[0]):
                        slots.append(SlotSpec(
                            slot_id=len(slots),
                            kind="axis_label",
                            content=vgrp[0],
                            start=val_abs + 1,
                            end=vgrp[1] - 1,
                            halign=align[0],
                            valign=align[1],
                            in_axis=True,
                        ))

    # Tag \addlegendentry{...} inside axis body
    leg_style = axis_kv.get("legend style", "")
    legend_boxed = not bool(_LEGEND_DRAW_NONE_RE.search(leg_style))
    leg_pat = re.compile(r"\\addlegendentry(?![A-Za-z*])")
    cur = axis_body_start
    while True:
        m = leg_pat.search(body, cur, axis_end_start)
        if not m:
            break
        p = skip_ws_and_comments(body, m.end())
        if p < axis_end_start and body[p] == "[":
            og = read_delimited(body, p, "[", "]")
            if og is not None:
                p = skip_ws_and_comments(body, og[1])
        if p < axis_end_start and body[p] == "{":
            lg = read_delimited(body, p, "{", "}")
            if lg and lg[1] <= axis_end_start and _is_safe_slot_content(lg[0]):
                slots.append(SlotSpec(
                    slot_id=len(slots),
                    kind="legend",
                    content=lg[0],
                    start=p + 1,
                    end=lg[1] - 1,
                    halign="left",
                    valign="center",
                    legend_group=legend_group,
                    legend_boxed=legend_boxed,
                    in_axis=True,
                ))
            cur = lg[1] if lg else p + 1
        else:
            cur = p + 1


def _scan_node_slots(
    body: str,
    skip_ranges: list[tuple[int, int]],
    ref_counts: dict[str, int],
    slots: list[SlotSpec],
) -> None:
    n = len(body)
    pos = 0
    while True:
        m = _NODE_CMD_RE.search(body, pos)
        if not m:
            break
        start = m.start()
        if _in_ranges(start, skip_ranges) or (start > 0 and is_escaped(body, start) and not m.group(0).startswith("\\")):
            pos = m.end()
            continue
        # Skip matches inside % comments
        if _is_in_tex_comment(body, start):
            pos = m.end()
            continue

        p = m.end()
        opts_str = ""
        node_name = ""
        while p < n:
            p = skip_ws_and_comments(body, p)
            if p >= n:
                break
            ch = body[p]
            if ch == "[":
                og = read_delimited(body, p, "[", "]")
                if not og:
                    break
                opts_str = (opts_str + "," + og[0]) if opts_str else og[0]
                p = og[1]
            elif ch == "(":
                ng = read_delimited(body, p, "(", ")")
                if not ng:
                    break
                node_name = ng[0].strip()
                p = ng[1]
            elif body.startswith("at", p) and (p + 2 >= n or not body[p + 2].isalpha()):
                ap = skip_ws_and_comments(body, p + 2)
                if ap < n and body[ap] == "(":
                    ag = read_delimited(body, ap, "(", ")")
                    if not ag:
                        break
                    p = ag[1]
                elif ap < n and body[ap] == "{":
                    ag = read_delimited(body, ap, "{", "}")
                    if not ag:
                        break
                    p = ag[1]
                else:
                    break
            elif ch == "{":
                break
            else:
                break

        if p >= n or body[p] != "{":
            pos = m.end()
            continue
        tg = read_delimited(body, p, "{", "}")
        if not tg:
            pos = m.end()
            continue
        pos = tg[1]
        content = tg[0]
        if not _is_safe_slot_content(content):
            continue
        # Skip nodes with align= (multi-line text boxes) or arbitrary rotation expressions
        if _STYLE_ALIGN_RE.search(opts_str):
            continue
        # Skip nodes whose name is referenced elsewhere unless they have a fixed minimum size
        has_min_box = bool(_STYLE_MIN_W_RE.search(opts_str) and _STYLE_MIN_H_RE.search(opts_str))
        if node_name and ref_counts.get(node_name, 0) > 1 and not has_min_box:
            continue
        align = _node_align_from_opts(opts_str)
        if align is None:
            continue
        slots.append(SlotSpec(
            slot_id=len(slots),
            kind="node",
            content=content,
            start=p + 1,
            end=tg[1] - 1,
            halign=align[0],
            valign=align[1],
            has_min_box=has_min_box,
            node_name=node_name,
        ))


def plan_slots(body: str) -> SlotPlan | None:
    """Identify independently patchable text/label slots inside a TikZ/PGFPlots diagram."""
    envs = _find_env_spans(body)
    # Skip diagrams whose structure depends on matrix/tree auto-sizing
    if any(env in ("tikzcd", "forest") for env, *_ in envs):
        return None

    slots: list[SlotSpec] = []
    skip_ranges = _collect_foreach_ranges(body)
    axis_ranges: list[tuple[int, int]] = []
    leg_group = 0
    for env, b_start, b_end, e_start, e_end in envs:
        if env in PGFPLOTS_ENVS:
            axis_ranges.append((b_start, e_end))
            _scan_axis_slots(body, b_start, b_end, e_start, leg_group, slots)
            leg_group += 1

    node_skip = skip_ranges + axis_ranges
    refs = _node_ref_counts(body)
    _scan_node_slots(body, node_skip, refs, slots)
    if not slots:
        return None

    # Sort non-overlapping by start offset and reassign sequential ids
    slots.sort(key=lambda s: s.start)
    dedup: list[SlotSpec] = []
    last_end = -1
    for sp in slots:
        if sp.start >= last_end:
            dedup.append(SlotSpec(
                slot_id=len(dedup),
                kind=sp.kind,
                content=sp.content,
                start=sp.start,
                end=sp.end,
                halign=sp.halign,
                valign=sp.valign,
                has_min_box=sp.has_min_box,
                node_name=sp.node_name,
                legend_group=sp.legend_group,
                legend_boxed=sp.legend_boxed,
                in_axis=sp.in_axis,
            ))
            last_end = sp.end
    if not dedup:
        return None

    tmpl_parts: list[str] = []
    tag_parts: list[str] = []
    cursor = 0
    for sp in dedup:
        tmpl_parts.append(body[cursor : sp.start])
        tmpl_parts.append(f"\x00LTXSLOT:{sp.slot_id}\x00")
        tag_parts.append(body[cursor : sp.start])
        tag_parts.append(f"\\ltxslot{{{sp.slot_id}}}{{{sp.content}}}")
        cursor = sp.end
    tmpl_parts.append(body[cursor:])
    tag_parts.append(body[cursor:])
    return SlotPlan(
        template_body="".join(tmpl_parts),
        tagged_body="".join(tag_parts),
        slots=tuple(dedup),
    )


def slot_preamble() -> str:
    return _SLOT_PREAMBLE


def _template_cache_key(
    template_body: str,
    preamble: str,
    fg: str,
    border: float,
    theme: dict[str, str],
    adapt_dark: bool,
    map_white: bool,
    page_bg: str | None,
    base_packages: str,
) -> str:
    payload = (
        f"layer-v{TIKZ_CACHE_VERSION}-r{RICH_VERSION}|{fg}|{border:.2f}|"
        f"{theme.get('BG','')}|{theme.get('ACCENT','')}|{theme.get('FG_DARK','')}|{theme.get('BG_SELECTED','')}|"
        f"{adapt_dark}|{map_white}|{page_bg or ''}|{base_packages}|{preamble}\x00{template_body}"
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def _mat_mul(m1: tuple[float, ...], m2: tuple[float, ...]) -> tuple[float, ...]:
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def _rgb_to_hex(r: float, g: float, b: float) -> str:
    ri = max(0, min(255, round(r * 255)))
    gi = max(0, min(255, round(g * 255)))
    bi = max(0, min(255, round(b * 255)))
    return f"#{ri:02x}{gi:02x}{bi:02x}"


def _extract_pdf_layout(pdf_bytes: bytes, default_fg: str) -> dict[str, Any] | None:
    mb = _MEDIABOX_RE.search(pdf_bytes)
    if not mb:
        return None
    mediabox = [float(mb.group(i)) for i in range(1, 5)]
    sm = _STREAM_RE.search(pdf_bytes)
    if not sm:
        return None
    stream_len = int(sm.group(2))
    stream_start = sm.end()
    stream_end = stream_start + stream_len
    if stream_end > len(pdf_bytes):
        return None
    stream_str = pdf_bytes[stream_start:stream_end].decode("latin1")

    ctm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    fg = default_fg
    stack: list[tuple[tuple[float, ...], str]] = []
    seen_counts: dict[int, int] = {}
    slots_meta: dict[str, dict[str, Any]] = {}

    for m in _TOKEN_RE.finditer(stream_str):
        if m.group(1) is not None:
            sid = int(m.group(1))
            seen_counts[sid] = seen_counts.get(sid, 0) + 1
            if seen_counts[sid] > 1:
                slots_meta.pop(str(sid), None)
                continue
            chunk = m.group(0)
            tfm = _TF_RE.search(chunk)
            tf_pt = float(tfm.group(1)) if tfm else _NORMALSZ_PT
            # Verify the slot's local shift stays trivial; baseline-left is ctm origin
            slots_meta[str(sid)] = {
                "w_pt": float(m.group(2)),
                "h_pt": float(m.group(3)),
                "d_pt": float(m.group(4)),
                "ctm": list(ctm),
                "fg": fg,
                "tf_pt": tf_pt,
                "start": m.start(),
                "end": m.end(),
            }
        elif m.group(5) is not None:
            op = tuple(float(m.group(i)) for i in range(5, 11))
            ctm = _mat_mul(ctm, op)
        elif m.group(11) is not None:
            fg = _rgb_to_hex(float(m.group(11)), float(m.group(12)), float(m.group(13)))
        elif m.group(14) is not None:
            gv = float(m.group(14))
            fg = _rgb_to_hex(gv, gv, gv)
        elif m.group(15) is not None:
            stack.append((ctm, fg))
        elif m.group(16) is not None:
            if stack:
                ctm, fg = stack.pop()

    if not slots_meta:
        return None
    return {
        "mediabox": mediabox,
        "stream_start": stream_start,
        "stream_end": stream_end,
        "length_start": sm.start(2),
        "length_end": sm.end(2),
        "slots": slots_meta,
    }


def _strip_pdf_slots(pdf_bytes: bytes, meta: dict[str, Any], strip_ids: list[str]) -> bytes:
    stream_start = int(meta["stream_start"])
    stream_end = int(meta["stream_end"])
    s_bytes = pdf_bytes[stream_start:stream_end]
    ranges = sorted(
        ((int(meta["slots"][sid]["start"]), int(meta["slots"][sid]["end"])) for sid in strip_ids),
        reverse=True,
    )
    out = s_bytes
    for st, en in ranges:
        out = out[:st] + out[en:]
    head = pdf_bytes[:stream_start]
    tail = pdf_bytes[stream_end:]
    old_len = stream_end - stream_start
    delta = len(out) - old_len
    ls = meta.get("length_start")
    le = meta.get("length_end")
    if isinstance(ls, int) and isinstance(le, int) and 0 <= ls <= le <= len(head):
        new_len_tok = str(len(out)).encode("ascii")
        head = head[:ls] + new_len_tok + head[le:]
        delta += len(new_len_tok) - (le - ls)
    rebuilt = head + out + tail
    # Shift xref offsets >= stream_end by delta so strict PDF readers stay clean
    sx = re.search(rb"startxref\r?\n(\d+)\r?\n%%EOF", rebuilt)
    if sx:
        old_xref = int(sx.group(1))
        if old_xref >= stream_end:
            new_xref = old_xref + delta
            if 0 <= new_xref < len(rebuilt):
                xref_end = sx.start()
                xref_blk = rebuilt[new_xref:xref_end].decode("latin1")
                lines = xref_blk.splitlines(keepends=True)
                fixed: list[str] = []
                for ln in lines:
                    xm = re.match(r"^(\d{10}) (\d{5}) ([nf])(\r?\n)$", ln)
                    if xm and xm.group(3) == "n":
                        off = int(xm.group(1))
                        if off >= stream_end:
                            off += delta
                        fixed.append(f"{off:010d} {xm.group(2)} n{xm.group(4)}")
                    else:
                        fixed.append(ln)
                rebuilt = (
                    rebuilt[:new_xref]
                    + "".join(fixed).encode("latin1")
                    + f"startxref\n{new_xref}\n%%EOF\n".encode("ascii")
                )
    return rebuilt


def save_layer_template(
    plan: SlotPlan,
    pdf_path: Path,
    preamble: str,
    fg: str,
    border: float,
    theme: dict[str, str],
    adapt_dark: bool,
    map_white: bool,
    page_bg: str | None,
    base_packages: str,
) -> None:
    """Persist a tagged template PDF + extracted slot layout for future incremental patches."""
    try:
        pdf_bytes = pdf_path.read_bytes()
        layout = _extract_pdf_layout(pdf_bytes, fg)
        if layout is None:
            return
        tkey = _template_cache_key(
            plan.template_body, preamble, fg, border, theme, adapt_dark, map_white, page_bg, base_packages,
        )
        orig_contents = {str(sp.slot_id): sp.content for sp in plan.slots}
        meta = {
            "version": TIKZ_CACHE_VERSION,
            "orig_contents": orig_contents,
            "layout": layout,
        }
        LAYER_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        with _layer_lock:
            dst_pdf = LAYER_CACHE_DIR / f"{tkey}.pdf"
            dst_meta = LAYER_CACHE_DIR / f"{tkey}.json"
            tmp_pdf = atomic_tmp(LAYER_CACHE_DIR, tkey, "pdf")
            tmp_meta = atomic_tmp(LAYER_CACHE_DIR, tkey, "json")
            tmp_pdf.write_bytes(pdf_bytes)
            tmp_meta.write_text(json.dumps(meta, separators=(",", ":")), encoding="utf-8")
            os.replace(tmp_pdf, dst_pdf)
            os.replace(tmp_meta, dst_meta)
            _prune_dir(LAYER_CACHE_DIR, _MAX_LAYER_FILES)
    except OSError:
        pass


def _extract_fast_preamble(preamble: str) -> str:
    kept: list[str] = []
    for ln in preamble.splitlines():
        st = ln.strip()
        if not st or _SKIP_FAST_PRE_RE.match(st):
            continue
        kept.append(ln)
    return "\n".join(kept).strip()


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


def _pick_size_cmd(tf_pt: float) -> tuple[str, float]:
    """Return (latex_size_cmd, dpi_scale) matching the PDF Tf font size."""
    best_pt, best_cmd = min(_SIZE_CMDS_12PT, key=lambda x: abs(x[0] - tf_pt))
    if abs(best_pt - tf_pt) <= 0.35:
        return best_cmd, 1.0
    return "", max(0.25, tf_pt / _NORMALSZ_PT)


def _slot_glyph_key(text: str, dpi: int, fg: str, pre_hash: str, size_cmd: str) -> str:
    payload = f"slot-v{TIKZ_CACHE_VERSION}|{dpi}|{fg}|{pre_hash}|{size_cmd}|{text}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


@dataclass(frozen=True)
class _SlotGlyph:
    glyph: RenderedGlyph
    w_pt: float
    h_pt: float
    d_pt: float


def _slot_metrics_path(key: str) -> Path:
    return IMG_CACHE_DIR / f"{key}.slot.json"


def _load_slot_glyph(key: str) -> _SlotGlyph | None:
    glyph = load_cache_entry(key)
    mpath = _slot_metrics_path(key)
    if glyph is None or not mpath.is_file():
        return None
    try:
        m = json.loads(mpath.read_text(encoding="utf-8"))
        return _SlotGlyph(glyph=glyph, w_pt=float(m["w_pt"]), h_pt=float(m["h_pt"]), d_pt=float(m["d_pt"]))
    except (OSError, ValueError, KeyError):
        return None


def _save_slot_metrics(key: str, w_pt: float, h_pt: float, d_pt: float) -> None:
    mpath = _slot_metrics_path(key)
    tmp = atomic_tmp(IMG_CACHE_DIR, key, "slot.json")
    tmp.write_text(json.dumps({"w_pt": w_pt, "h_pt": h_pt, "d_pt": d_pt}, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, mpath)


def _compile_slot_glyphs(
    reqs: list[tuple[str, int, str, str]],  # (text, dpi, fg, size_cmd)
    fast_preamble: str,
    base_packages: str,
) -> dict[tuple[str, int, str, str], _SlotGlyph] | None:
    if not reqs or not shutil.which("latex") or not shutil.which("dvipng"):
        return None
    pre_hash, fmt_path = _get_fast_fmt(fast_preamble, base_packages)
    out: dict[tuple[str, int, str, str], _SlotGlyph] = {}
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
                    out[req] = _SlotGlyph(glyph=glyph, w_pt=w_pt, h_pt=h_pt, d_pt=d_pt)
    return out


def _axis_aligned_rotation(a: float, b: float, c: float, d: float) -> tuple[int, float] | None:
    """Return (ccw_degrees, uniform_scale) if 2x2 matrix is axis-aligned, else None."""
    tol = 1e-3
    if abs(b) < tol and abs(c) < tol and abs(a - d) < tol and a > tol:
        return 0, a
    if abs(a) < tol and abs(d) < tol and abs(b + c) < tol and b > tol:
        return 90, b
    if abs(b) < tol and abs(c) < tol and abs(a - d) < tol and a < -tol:
        return 180, -a
    if abs(a) < tol and abs(d) < tol and abs(b + c) < tol and b < -tol:
        return 270, -b
    return None


def _rasterize_base_pdf(pdf_bytes: bytes, base_png_path: Path, dpi: int) -> Any | None:
    img_mod, _ = get_pil()
    if base_png_path.is_file():
        try:
            with img_mod.open(base_png_path) as raw:
                return raw.convert("RGBA")
        except OSError:
            pass
    with tempfile.TemporaryDirectory(prefix="ltx-base-") as td:
        tp = Path(td)
        p = tp / "base.pdf"
        png = tp / "base.png"
        p.write_bytes(pdf_bytes)
        if rasterize_pdf(p, png, dpi, td) is not None:
            return None
        try:
            with img_mod.open(png) as raw:
                im = raw.convert("RGBA")
            tmp = atomic_tmp(LAYER_CACHE_DIR, base_png_path.stem, "png")
            im.save(tmp, format="PNG", compress_level=1, optimize=False)
            os.replace(tmp, base_png_path)
            _prune_dir(LAYER_CACHE_DIR, _MAX_LAYER_FILES)
            return im
        except OSError:
            return None


def _aligned_origin_local(
    w_old: float, h_old: float, d_old: float,
    w_new: float, h_new: float, d_new: float,
    halign: str, valign: str,
) -> tuple[float, float]:
    if halign == "left":
        dx = 0.0
    elif halign == "right":
        dx = w_old - w_new
    else:
        dx = (w_old - w_new) / 2.0
    if valign == "bottom":
        dy = d_new - d_old
    elif valign == "top":
        dy = h_old - h_new
    elif valign == "base":
        dy = 0.0
    else:
        dy = ((h_old - d_old) - (h_new - d_new)) / 2.0
    return dx, dy


def _composite_slots(
    base_im: Any,
    mediabox: list[float],
    dpi: int,
    placements: list[tuple[SlotSpec, dict[str, Any], _SlotGlyph, int, float]],
    page_bg: str | None,
) -> Any | None:
    img_mod, _ = get_pil()
    x0, _y0, _x1, y1 = mediabox
    px_per_pt = dpi / 72.0

    ops: list[tuple[Any, int, int]] = []
    min_x, min_y = 0, 0
    max_x, max_y = base_im.width, base_im.height

    for sp, sinfo, sg, rot_deg, scale in placements:
        glyph = sg.glyph
        with img_mod.open(glyph.png_path) as raw_g:
            gim = raw_g.convert("RGBA")
        # Align using exact TeX box metrics (wd/ht/dp) rather than dvipng integer-pixel margins
        dx, dy = _aligned_origin_local(
            float(sinfo["w_pt"]), float(sinfo["h_pt"]), float(sinfo["d_pt"]),
            sg.w_pt, sg.h_pt, sg.d_pt,
            sp.halign, sp.valign,
        )
        # Map the cropped dvipng image around the exact new baseline-left (dx, dy)
        pt_per_px = 72.0 / (dpi * scale)
        img_h_pt = (gim.height - glyph.depth) * pt_per_px
        img_d_pt = glyph.depth * pt_per_px
        img_w_pt = gim.width * pt_per_px
        # Center image horizontally within the exact TeX width, pin baseline to dy
        lx_pad = (sg.w_pt - img_w_pt) / 2.0
        local_x0, local_x1 = dx + lx_pad, dx + lx_pad + img_w_pt
        local_y0, local_y1 = dy - img_d_pt, dy + img_h_pt
        a, b, c, d, tx, ty = (float(v) for v in sinfo["ctm"])
        corners_pdf = [
            (a * lx + c * ly + tx, b * lx + d * ly + ty)
            for lx in (local_x0, local_x1)
            for ly in (local_y0, local_y1)
        ]
        left_px = round((min(px for px, _ in corners_pdf) - x0) * px_per_pt)
        top_px = round((y1 - max(py for _, py in corners_pdf)) * px_per_pt)
        if rot_deg != 0:
            gim = gim.rotate(rot_deg, expand=True)
        ops.append((gim, left_px, top_px))
        min_x = min(min_x, left_px)
        min_y = min(min_y, top_px)
        max_x = max(max_x, left_px + gim.width)
        max_y = max(max_y, top_px + gim.height)

    cw = max_x - min_x
    ch = max_y - min_y
    if cw <= 0 or ch <= 0:
        return None
    if page_bg is not None:
        r, g, b = hex_to_rgb(page_bg)
        canvas = img_mod.new("RGBA", (cw, ch), (r, g, b, 255))
    else:
        canvas = img_mod.new("RGBA", (cw, ch), (0, 0, 0, 0))
    canvas.alpha_composite(base_im, (-min_x, -min_y))
    for gim, lx, ly in ops:
        canvas.alpha_composite(gim, (lx - min_x, ly - min_y))
    if page_bg is None:
        bbox = canvas.getbbox()
        if not bbox:
            return None
        canvas = canvas.crop(bbox)
    return canvas


def try_patch_from_layer_cache(
    plan: SlotPlan,
    out_key: str,
    preamble: str,
    dpi: int,
    fg: str,
    border: float,
    theme: dict[str, str],
    adapt_dark: bool,
    map_white: bool,
    page_bg: str | None,
    base_packages: str,
) -> RenderedGlyph | None:
    """Attempt fast incremental PNG render by reusing cached base layers and patching changed slots."""
    tkey = _template_cache_key(
        plan.template_body, preamble, fg, border, theme, adapt_dark, map_white, page_bg, base_packages,
    )
    meta_path = LAYER_CACHE_DIR / f"{tkey}.json"
    pdf_path = LAYER_CACHE_DIR / f"{tkey}.pdf"
    if not (meta_path.is_file() and pdf_path.is_file()):
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if meta.get("version") != TIKZ_CACHE_VERSION:
            return None
        orig_contents: dict[str, str] = meta["orig_contents"]
        layout: dict[str, Any] = meta["layout"]
        slots_meta: dict[str, dict[str, Any]] = layout["slots"]
    except (OSError, ValueError, KeyError):
        return None

    changed: list[SlotSpec] = []
    for sp in plan.slots:
        sid = str(sp.slot_id)
        if orig_contents.get(sid) != sp.content:
            if sid not in slots_meta:
                return None
            changed.append(sp)
    if not changed:
        return None

    # Validate geometry/rotation invariants before launching any subprocess
    slot_reqs: list[tuple[str, int, str, str]] = []
    slot_geom: list[tuple[SlotSpec, dict[str, Any], int, float, tuple[str, int, str, str]]] = []
    for sp in changed:
        sinfo = slots_meta[str(sp.slot_id)]
        ctm = sinfo["ctm"]
        rot = _axis_aligned_rotation(float(ctm[0]), float(ctm[1]), float(ctm[2]), float(ctm[3]))
        if rot is None:
            return None
        rot_deg, ctm_scale = rot
        size_cmd, tf_scale = _pick_size_cmd(float(sinfo.get("tf_pt", _NORMALSZ_PT)))
        eff_dpi = max(36, round(dpi * ctm_scale * tf_scale))
        req = (sp.content, eff_dpi, str(sinfo.get("fg", fg)), size_cmd)
        slot_reqs.append(req)
        slot_geom.append((sp, sinfo, rot_deg, ctm_scale * tf_scale, req))

    strip_ids = [str(sp.slot_id) for sp in changed]
    strip_sig = hashlib.sha256(",".join(sorted(strip_ids)).encode("ascii")).hexdigest()[:12]
    base_png_path = LAYER_CACHE_DIR / f"{tkey}-b{strip_sig}-{dpi}.png"
    fast_pre = _extract_fast_preamble(preamble)

    if base_png_path.is_file():
        glyphs = _compile_slot_glyphs(slot_reqs, fast_pre, base_packages)
        if glyphs is None:
            return None
        base_im = _rasterize_base_pdf(b"", base_png_path, dpi)
        if base_im is None:
            return None
    else:
        try:
            pdf_bytes = pdf_path.read_bytes()
        except OSError:
            return None
        stripped_pdf = _strip_pdf_slots(pdf_bytes, layout, strip_ids)
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_base = pool.submit(_rasterize_base_pdf, stripped_pdf, base_png_path, dpi)
            f_slots = pool.submit(_compile_slot_glyphs, slot_reqs, fast_pre, base_packages)
            base_im = f_base.result()
            glyphs = f_slots.result()
        if base_im is None or glyphs is None:
            return None

    # Guard against resized legend borders and referenced fixed-size node overflow
    legend_max_w: dict[int, float] = {}
    for sp in plan.slots:
        if sp.kind == "legend":
            si = slots_meta.get(str(sp.slot_id))
            if si is not None:
                legend_max_w[sp.legend_group] = max(legend_max_w.get(sp.legend_group, 0.0), float(si["w_pt"]))

    placements: list[tuple[SlotSpec, dict[str, Any], _SlotGlyph, int, float]] = []
    for sp, sinfo, rot_deg, scale, req in slot_geom:
        sg = glyphs[req]
        if sp.kind == "legend" and sp.legend_boxed:
            if (
                sg.w_pt > legend_max_w.get(sp.legend_group, 0.0) + 0.5
                or sg.h_pt > float(sinfo["h_pt"]) + 0.3
                or sg.d_pt > float(sinfo["d_pt"]) + 0.3
            ):
                return None
        if sp.kind == "node" and sp.has_min_box:
            if sg.w_pt > float(sinfo["w_pt"]) + 1.0 or sg.h_pt > float(sinfo["h_pt"]) + 1.0:
                return None
        placements.append((sp, sinfo, sg, rot_deg, scale))

    composed = _composite_slots(base_im, layout["mediabox"], dpi, placements, page_bg)
    if composed is None:
        return None
    return save_cache_entry(out_key, composed, depth=0, height=composed.height, has_baseline=False)


def _normalize_plot_math_opts(opts: str) -> str:
    kept: list[str] = []
    for s, e in _split_top_level_csv(opts):
        part = " ".join(opts[s:e].split())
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


def prepare_pgfplots_cache(body: str, preamble: str, td: Path) -> PlotPlan | None:
    """Substitute cached PGFPlots coordinate tables and instrument cache misses for capture."""
    envs = _find_env_spans(body)
    axis_envs = [e for e in envs if e[0] in PGFPLOTS_ENVS]
    if not axis_envs:
        return None
    if "\\foreach" in strip_tex_comments(body):
        return None

    outside_chunks: list[str] = []
    prev_end = 0
    for _, b_start, _, _, e_end in axis_envs:
        outside_chunks.append(strip_tex_comments(body[prev_end:b_start]))
        prev_end = e_end
    outside_chunks.append(strip_tex_comments(body[prev_end:]))
    pre_hash = hashlib.sha256((preamble + "\x00" + "\n".join(outside_chunks)).encode("utf-8")).hexdigest()[:16]
    edits: list[tuple[int, int, str]] = []
    captures: list[_PlotItem] = []
    hits = 0
    plot_idx = 0
    need_capture_axes: set[int] = set()

    for ax_idx, (env, b_start, b_end, e_start, e_end) in enumerate(axis_envs):
        pos = skip_ws_and_comments(body, b_end)
        axis_kv: dict[str, str] = {}
        if pos < e_start and body[pos] == "[":
            ag = read_delimited(body, pos, "[", "]")
            if ag is not None and ag[1] <= e_start:
                axis_kv = _parse_axis_kv(ag[0])
                if _SKIP_PLOT_OPTS_RE.search(ag[0]):
                    continue
        if axis_kv.get("xmode", "").lower() == "log" or axis_kv.get("ymode", "").lower() == "log":
            continue

        cur = b_end
        while True:
            m = _ADDPLOT_RE.search(body, cur, e_start)
            if not m:
                break
            if _is_in_tex_comment(body, m.start()):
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
            # Check trailing ';' directly (skip plots with node attachments/cycle modifiers before ';')
            tail_p = skip_ws_and_comments(body, eg[1])
            if tail_p >= e_start or body[tail_p] != ";":
                continue
            if _SKIP_PLOT_OPTS_RE.search(opts_str):
                continue
            expr = eg[0]
            if not expr.strip():
                continue

            pkey = _plot_cache_key(expr, env, axis_kv, opts_str, pre_hash)
            cache_path = PLOT_CACHE_DIR / f"{pkey}.dat"
            if cache_path.is_file() and cache_path.stat().st_size > 0:
                local_name = f"ltx_p{plot_idx}.dat"
                try:
                    shutil.copy2(cache_path, td / local_name)
                except OSError:
                    continue
                edits.append((p, eg[1], f"table[header=false] {{{local_name}}}"))
                hits += 1
            else:
                if has_opts:
                    ins = f", ltx cap={plot_idx}" if opts_str.strip() else f"ltx cap={plot_idx}"
                    edits.append((opts_end, opts_end, ins))
                else:
                    edits.append((m.end(), m.end(), f"[ltx cap={plot_idx}]"))
                captures.append(_PlotItem(
                    plot_idx=plot_idx,
                    key=pkey,
                    expr_start=p,
                    expr_end=eg[1],
                    opts_end=opts_end,
                    has_opts=has_opts,
                    axis_idx=ax_idx,
                    cache_path=cache_path,
                ))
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
        hits=hits,
    )


def save_pgfplots_captures(plan: PlotPlan, td: Path) -> None:
    """Persist captured TeX-evaluated plot coordinates to PLOT_CACHE_DIR."""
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
            tmp = atomic_tmp(PLOT_CACHE_DIR, cap.key, "dat")
            tmp.write_text("\n".join(rows) + "\n", encoding="utf-8")
            os.replace(tmp, cap.cache_path)
        _prune_dir(PLOT_CACHE_DIR, _MAX_PLOT_FILES)
    except OSError:
        pass
