"""Lightweight theme-synced ANSI styling for Typst (`.typ`) note files."""

from __future__ import annotations

import re

from ltx_cli.terminal import char_display_width, strip_ansi_with_map
from ltx_cli.theme import build_ansi_palette

_HEADING_RE = re.compile(r"^(=+)[ \t]+(.+)$")
_UL_RE = re.compile(r"^([ \t]*)-[ \t]+(.*)$")
_OL_RE = re.compile(r"^([ \t]*)\+[ \t]+(.*)$")
_FENCE_RE = re.compile(r"^([ \t]{0,3})(`{3,})(.*)$")
_CODE_SPAN_RE = re.compile(r"`([^`\n]+)`")
_BOLD_RE = re.compile(r"(?<!\*)\*(?!\s)([^*\n]+?)(?<!\s)\*(?!\*)")
_ITALIC_RE = re.compile(r"(?<!\w)_(?!\s)([^_\n]+?)(?<!\s)_(?!\w)")


def _visible_len(s: str) -> int:
    plain, _ = strip_ansi_with_map(s)
    return sum(char_display_width(ch) for ch in plain)


def _style_typst_inline(line: str, *, code_sgr: str, rst: str, restore_sgr: str = "") -> str:
    end_tok = f"{rst}{restore_sgr}"
    stashed: dict[str, str] = {}

    def _stash(val: str) -> str:
        k = f"\x00TY{len(stashed)}\x00"
        stashed[k] = val
        return k

    # Protect inline code spans and PUA math tokens.
    out = _CODE_SPAN_RE.sub(lambda m: _stash(f"{code_sgr} {m.group(1)} {end_tok}"), line)
    out = _BOLD_RE.sub(lambda m: f"\x1b[1m{m.group(1)}\x1b[22m{restore_sgr}", out)
    out = _ITALIC_RE.sub(lambda m: f"\x1b[3m{m.group(1)}\x1b[23m{restore_sgr}", out)
    for k, v in stashed.items():
        out = out.replace(k, v)
    return out


def _update_comment_depth(line: str, depth: int) -> int:
    i = 0
    n = len(line)
    while i + 1 < n:
        if line[i] == "/" and line[i + 1] == "*":
            depth += 1
            i += 2
        elif line[i] == "*" and line[i + 1] == "/" and depth > 0:
            depth -= 1
            i += 2
        else:
            i += 1
    return depth


def render_typst_ansi(
    text: str,
    *,
    width: int = 100,
    theme: dict[str, str] | None = None,
    is_light: bool = False,
) -> str:
    """Style Typst headings, lists, emphasis, code spans, raw blocks, and comments to ANSI."""
    p = build_ansi_palette(theme, is_light=is_light)
    acc = p["acc"]
    dim = p["dim"]
    code_sgr = p["code_sgr"]
    h1_fg = p["h1_fg"]
    h1_bg = p["h1_bg"]
    rst = p["rst"]
    w = max(40, width)

    src_lines = text.replace("\r\n", "\n").replace("\r", "\n").splitlines()
    out: list[str] = []
    comment_depth = 0
    ol_idx = 0
    i = 0
    n = len(src_lines)

    while i < n:
        raw = src_lines[i]
        st = raw.strip()
        if comment_depth > 0:
            out.append(f"  {dim}{raw}{rst}")
            comment_depth = _update_comment_depth(raw, comment_depth)
            i += 1
            continue
        if st.startswith("/*"):
            out.append(f"  {dim}{raw}{rst}")
            comment_depth = _update_comment_depth(raw, 0)
            i += 1
            continue
        if st.startswith("//"):
            out.append(f"  {dim}{raw}{rst}")
            i += 1
            continue

        # Raw fenced code block (```lang ... ```)
        fm = _FENCE_RE.match(raw)
        if fm and "`" not in fm.group(3):
            ol_idx = 0
            fc_len = len(fm.group(2))
            lang = fm.group(3).strip().split()[0] if fm.group(3).strip() else ""
            out.append(f"  {dim}╭─ {lang}{rst}" if lang else f"  {dim}╭──{rst}")
            i += 1
            while i < n:
                cur = src_lines[i]
                cur_s = cur.lstrip(" ")
                if len(cur) - len(cur_s) <= 3 and cur_s.startswith("`" * fc_len) and cur_s.lstrip("`").strip(" \t") == "":
                    i += 1
                    break
                out.append(f"  {dim}│{rst} {cur}")
                i += 1
            out.append(f"  {dim}╰──{rst}")
            continue

        if not st:
            ol_idx = 0
            if out and out[-1] != "":
                out.append("")
            i += 1
            continue
        if st.startswith(("#let ", "#import ", "#show ", "#set ")):
            out.append(f"  {dim}{raw}{rst}")
            i += 1
            continue

        hm = _HEADING_RE.match(raw)
        if hm:
            ol_idx = 0
            lvl = len(hm.group(1))
            if out and out[-1] != "":
                out.append("")
            if lvl == 1:
                h1_sgr = f"\x1b[1m{h1_fg}{h1_bg}"
                title = _style_typst_inline(hm.group(2).strip(), code_sgr=code_sgr, rst=rst, restore_sgr=h1_sgr)
                out.append(f"  {h1_sgr} {title} {rst}")
            else:
                h_sgr = f"\x1b[1m{acc}"
                title = _style_typst_inline(hm.group(2).strip(), code_sgr=code_sgr, rst=rst, restore_sgr=h_sgr)
                out.append(f"  {h_sgr}{title}{rst}")
                if lvl == 2:
                    out.append(f"  {dim}{'─' * min(w - 4, max(4, _visible_len(title)))}{rst}")
            i += 1
            continue

        um = _UL_RE.match(raw)
        if um:
            ol_idx = 0
            indent = um.group(1)
            body = _style_typst_inline(um.group(2), code_sgr=code_sgr, rst=rst)
            out.append(f"  {indent}{acc}•{rst} {body}")
            i += 1
            continue

        om = _OL_RE.match(raw)
        if om:
            ol_idx += 1
            indent = om.group(1)
            body = _style_typst_inline(om.group(2), code_sgr=code_sgr, rst=rst)
            out.append(f"  {indent}{acc}{ol_idx}.{rst} {body}")
            i += 1
            continue

        ol_idx = 0
        out.append("  " + _style_typst_inline(raw, code_sgr=code_sgr, rst=rst))
        i += 1

    while out and out[-1] == "":
        out.pop()
    return "\n".join(out) + ("\n" if out else "")
