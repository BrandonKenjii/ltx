"""Incremental TikZ/PGFPlots slot planner and public incremental-caching facade."""

from __future__ import annotations

import re
from dataclasses import dataclass

from ltx_tikz.constants import PGFPLOTS_ENVS
from ltx_tikz.lexer import (
    find_env_spans,
    is_in_tex_comment,
    parse_kv_options,
    read_delimited,
    skip_ws_and_comments,
    split_top_level_csv,
    strip_tex_comments,
)
from ltx_tikz.pdf_patch import save_layer_template, try_patch_from_layer_cache
from ltx_tikz.plot_cache import PlotPlan, prepare_pgfplots_cache, save_pgfplots_captures
from ltx_tikz.util import is_escaped

__all__ = [
    "PlotPlan",
    "SLOT_PREAMBLE",
    "SlotPlan",
    "SlotSpec",
    "plan_slots",
    "prepare_pgfplots_cache",
    "save_layer_template",
    "save_pgfplots_captures",
    "try_patch_from_layer_cache",
]

SLOT_PREAMBLE = (
    "\\newbox\\ltxslotbox\n"
    "\\newcommand{\\ltxslot}[2]{%\n"
    "  \\setbox\\ltxslotbox=\\hbox{#2}%\n"
    "  \\pdfliteral{q /LTX <</s (#1) /w (\\the\\wd\\ltxslotbox) /h (\\the\\ht\\ltxslotbox) /d (\\the\\dp\\ltxslotbox)>> BDC}%\n"
    "  \\box\\ltxslotbox\n"
    "  \\pdfliteral{EMC Q}%\n"
    "}\n"
)

_NODE_CMD_RE = re.compile(r"\\node(?![A-Za-z])|\bnode(?![A-Za-z])")
_FOREACH_RE = re.compile(r"\\foreach(?![A-Za-z])")
_MATRIX_CMD_RE = re.compile(r"\\matrix(?![A-Za-z])|\bmatrix(?![A-Za-z])")
_ANCHOR_RE = re.compile(r"\banchor\s*=\s*([a-z]+(?:\s+[a-z]+)?)\b")
_LEGEND_DRAW_NONE_RE = re.compile(r"\bdraw\s*=\s*none\b")
_STYLE_MIN_W_RE = re.compile(r"\bminimum\s+(?:width|size)\b")
_STYLE_MIN_H_RE = re.compile(r"\bminimum\s+(?:height|size)\b")
_STYLE_SKIP_RE = re.compile(
    r"\b(?:align|text\s+width)\s*="
    r"|\\(?:bfseries|itshape|sffamily|ttfamily|scshape|slshape|mdseries)\b"
)
_BOX_SHAPE_RE = re.compile(r"\b(?:draw|fill|circle|ellipse|diamond|rectangle|shape)\b")
_REF_PARENS_RE = re.compile(r"\(([A-Za-z0-9_:-]+)(?:\.[A-Za-z0-9_ .-]+)?\)")
_REF_OF_RE = re.compile(r"\bof\s+([A-Za-z0-9_:-]+)(?:\.[A-Za-z0-9_.-]+)?")
_SKIP_NODE_TEXT_RE = re.compile(
    r"\\\\|\\(?:par|begin|end|tikz|foreach|nodepart|color|textcolor|colorbox|fcolorbox|"
    r"pagecolor|definecolor|colorlet|node|draw|fill|path|coord|ref|pgf|includegraphics)\b"
)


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
    legend_group: int = -1
    legend_boxed: bool = False


@dataclass(frozen=True)
class SlotPlan:
    template_body: str
    tagged_body: str
    slots: tuple[SlotSpec, ...]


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
    kv = parse_kv_options(opts_str)
    if "anchor" in kv:
        res = _anchor_to_align(kv["anchor"])
        if res is not None:
            return res
    halign = "center"
    valign = "center"
    saw_dir = False
    for raw_key in kv:
        tok = " ".join(raw_key.strip().lower().split())
        res = _anchor_to_align(tok)
        if tok in ("above", "below", "left", "right", "above left", "above right", "below left", "below right") and res:
            halign, valign = res
            saw_dir = True
    if saw_dir:
        return halign, valign
    return ("center", "center")


def _axis_label_align(key: str, axis_kv: dict[str, str]) -> tuple[str, str] | None:
    style = axis_kv.get(f"{key} style", "") + "," + axis_kv.get(f"every axis {key[0]} label", "")
    am = _ANCHOR_RE.search(style)
    if am:
        return _anchor_to_align(am.group(1))
    if key in ("title", "subtitle"):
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
    return True


def _collect_foreach_ranges(text: str) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    n = len(text)
    pos = 0
    while pos < n:
        m = _FOREACH_RE.search(text, pos)
        if not m:
            break
        if is_in_tex_comment(text, m.start()) or is_escaped(text, m.start()):
            pos = m.end()
            continue
        i = m.end()
        saw_in = False
        found_end = False
        while i < n:
            i = skip_ws_and_comments(text, i)
            if i >= n:
                break
            prev_ok = i == 0 or (not text[i - 1].isalpha() and text[i - 1] != "\\")
            if prev_ok and text.startswith("in", i) and (i + 2 >= n or not text[i + 2].isalpha()):
                saw_in = True
                i = skip_ws_and_comments(text, i + 2)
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
                else:
                    pos = i + 1
                found_end = True
                break
            if text[i] == ";":
                ranges.append((m.start(), i + 1))
                pos = i + 1
                found_end = True
                break
            i += 1
        if not found_end:
            return ranges
    return ranges


def _collect_matrix_ranges(text: str) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    n = len(text)
    pos = 0
    while pos < n:
        m = _MATRIX_CMD_RE.search(text, pos)
        if not m:
            break
        if is_in_tex_comment(text, m.start()) or is_escaped(text, m.start()):
            pos = m.end()
            continue
        p = m.end()
        while p < n:
            p = skip_ws_and_comments(text, p)
            if p >= n:
                break
            if text[p] == "[":
                og = read_delimited(text, p, "[", "]")
                if not og:
                    break
                p = og[1]
            elif text[p] == "(":
                ng = read_delimited(text, p, "(", ")")
                if not ng:
                    break
                p = ng[1]
            elif text[p] == "{":
                bg = read_delimited(text, p, "{", "}")
                if bg:
                    ranges.append((m.start(), bg[1]))
                    pos = bg[1]
                else:
                    pos = m.end()
                break
            else:
                pos = m.end()
                break
        else:
            break
        if pos <= m.start():
            pos = m.end()
    return ranges


def _in_ranges(pos: int, ranges: list[tuple[int, int]]) -> bool:
    return any(s <= pos < e for s, e in ranges)


def _node_ref_counts(text: str) -> dict[str, int]:
    cleaned = strip_tex_comments(text)
    counts: dict[str, int] = {}
    for m in _REF_PARENS_RE.finditer(cleaned):
        nm = m.group(1)
        counts[nm] = counts.get(nm, 0) + 1
    for m in _REF_OF_RE.finditer(cleaned):
        nm = m.group(1)
        counts[nm] = counts.get(nm, 0) + 1
    return counts


def _scan_axis_slots(
    body: str,
    axis_body_start: int,
    axis_end_start: int,
    legend_group: int,
    slots: list[SlotSpec],
) -> None:
    pos = skip_ws_and_comments(body, axis_body_start)
    axis_kv: dict[str, str] = {}
    if pos < axis_end_start and body[pos] == "[":
        grp = read_delimited(body, pos, "[", "]")
        if grp is not None and grp[1] <= axis_end_start:
            opt_str = grp[0]
            opt_start = pos + 1
            axis_kv = parse_kv_options(opt_str)
            for s, e in split_top_level_csv(opt_str):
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
                        ))

    leg_style = axis_kv.get("legend style", "")
    legend_boxed = not bool(_LEGEND_DRAW_NONE_RE.search(leg_style))
    leg_pat = re.compile(r"\\addlegendentry(?![A-Za-z*])")
    cur = axis_body_start
    while True:
        m = leg_pat.search(body, cur, axis_end_start)
        if not m:
            break
        if is_in_tex_comment(body, m.start()) or is_escaped(body, m.start()):
            cur = m.end()
            continue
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
        if _in_ranges(start, skip_ranges) or is_escaped(body, start) or is_in_tex_comment(body, start):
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
        clean_opts = strip_tex_comments(opts_str)
        if _STYLE_SKIP_RE.search(clean_opts):
            continue
        opts_kv = parse_kv_options(opts_str)
        if not node_name and "name" in opts_kv:
            node_name = opts_kv["name"].strip()
        has_min_box = bool(_STYLE_MIN_W_RE.search(clean_opts) and _STYLE_MIN_H_RE.search(clean_opts))
        if _BOX_SHAPE_RE.search(clean_opts) and not has_min_box:
            continue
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
        ))


def plan_slots(body: str) -> SlotPlan | None:
    """Identify independently patchable text/label slots inside a TikZ/PGFPlots diagram."""
    envs = find_env_spans(body)
    if any(env in ("tikzcd", "forest") for env, *_ in envs):
        return None

    slots: list[SlotSpec] = []
    skip_ranges = _collect_foreach_ranges(body) + _collect_matrix_ranges(body)
    axis_ranges: list[tuple[int, int]] = []
    leg_group = 0
    for env, b_start, b_end, e_start, e_end in envs:
        if env in PGFPLOTS_ENVS:
            axis_ranges.append((b_start, e_end))
            _scan_axis_slots(body, b_end, e_start, leg_group, slots)
            leg_group += 1

    node_skip = skip_ranges + axis_ranges
    refs = _node_ref_counts(body)
    _scan_node_slots(body, node_skip, refs, slots)
    if not slots:
        return None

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
                legend_group=sp.legend_group,
                legend_boxed=sp.legend_boxed,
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
