"""Lightweight theme-synced ANSI styling for Typst (`.typ`) note files."""

from __future__ import annotations

import re

from ltx_cli.theme import ansi_fg, hex_to_rgb, is_dark_hex, load_theme

_HEADING_RE = re.compile(r"^(=+)[ \t]+(.+)$")
_UL_RE = re.compile(r"^([ \t]*)-[ \t]+(.*)$")
_OL_RE = re.compile(r"^([ \t]*)\+[ \t]+(.*)$")
_CODE_SPAN_RE = re.compile(r"`([^`\n]+)`")
_BOLD_RE = re.compile(r"(?<!\*)\*(?!\s)([^*\n]+?)(?<!\s)\*(?!\*)")
_ITALIC_RE = re.compile(r"(?<!\w)_(?!\s)([^_\n]+?)(?<!\s)_(?!\w)")


def _ansi_bg(h: str) -> str:
    r, g, b = hex_to_rgb(h)
    return f"\x1b[48;2;{r};{g};{b}m"


def _style_typst_inline(line: str, *, acc: str, dim: str, code_sgr: str, rst: str) -> str:
    stashed: dict[str, str] = {}

    def _stash(val: str) -> str:
        k = f"\x00TY{len(stashed)}\x00"
        stashed[k] = val
        return k

    # Protect inline code spans and PUA math tokens.
    out = _CODE_SPAN_RE.sub(lambda m: _stash(f"{code_sgr} {m.group(1)} {rst}"), line)
    out = _BOLD_RE.sub(lambda m: f"\x1b[1m{m.group(1)}\x1b[22m", out)
    out = _ITALIC_RE.sub(lambda m: f"\x1b[3m{m.group(1)}\x1b[23m", out)
    for k, v in stashed.items():
        out = out.replace(k, v)
    return out


def render_typst_ansi(
    text: str,
    *,
    width: int = 100,
    theme: dict[str, str] | None = None,
    is_light: bool = False,
) -> str:
    """Style Typst headings, lists, emphasis, code spans, and comments to ANSI."""
    pal = theme or load_theme()
    acc_hex = pal.get("ACCENT", "#8ec07c")
    dim_hex = pal.get("FG_DARK", "#7d8b82")
    bg_sel_hex = pal.get("BG_SELECTED", "#3d5343")

    acc = ansi_fg(acc_hex)
    dim = ansi_fg(dim_hex)
    code_fg = ansi_fg("#b31d28" if is_light else "#e69875")
    code_bg = _ansi_bg("#eef0f4" if is_light else bg_sel_hex)
    code_sgr = f"{code_fg}{code_bg}"
    h1_fg = ansi_fg(
        "#1a1a1a" if not is_light and not is_dark_hex(acc_hex)
        else ("#ffffff" if is_light else pal.get("BG", "#1a1e1c"))
    )
    h1_bg = _ansi_bg(acc_hex)
    rst = "\x1b[0m"
    w = max(40, width)

    out: list[str] = []
    in_block_comment = False
    ol_idx = 0

    for raw in text.replace("\r\n", "\n").replace("\r", "\n").splitlines():
        st = raw.strip()
        if in_block_comment:
            out.append(f"  {dim}{raw}{rst}")
            if "*/" in st:
                in_block_comment = False
            continue
        if st.startswith("/*"):
            out.append(f"  {dim}{raw}{rst}")
            if "*/" not in st[2:]:
                in_block_comment = True
            continue
        if st.startswith("//"):
            out.append(f"  {dim}{raw}{rst}")
            continue
        if not st:
            ol_idx = 0
            if out and out[-1] != "":
                out.append("")
            continue
        if st.startswith(("#let ", "#import ", "#show ", "#set ")):
            out.append(f"  {dim}{raw}{rst}")
            continue

        hm = _HEADING_RE.match(raw)
        if hm:
            ol_idx = 0
            lvl = len(hm.group(1))
            title = _style_typst_inline(hm.group(2).strip(), acc=acc, dim=dim, code_sgr=code_sgr, rst=rst)
            if out and out[-1] != "":
                out.append("")
            if lvl == 1:
                out.append(f"  \x1b[1m{h1_fg}{h1_bg} {title} {rst}")
            elif lvl == 2:
                out.append(f"  \x1b[1m{acc}{title}{rst}")
                out.append(f"  {dim}{'─' * min(w - 4, max(4, len(hm.group(2).strip())))}{rst}")
            else:
                out.append(f"  \x1b[1m{acc}{title}{rst}")
            continue

        um = _UL_RE.match(raw)
        if um:
            ol_idx = 0
            indent = um.group(1)
            body = _style_typst_inline(um.group(2), acc=acc, dim=dim, code_sgr=code_sgr, rst=rst)
            out.append(f"  {indent}{acc}•{rst} {body}")
            continue

        om = _OL_RE.match(raw)
        if om:
            ol_idx += 1
            indent = om.group(1)
            body = _style_typst_inline(om.group(2), acc=acc, dim=dim, code_sgr=code_sgr, rst=rst)
            out.append(f"  {indent}{acc}{ol_idx}.{rst} {body}")
            continue

        ol_idx = 0
        out.append("  " + _style_typst_inline(raw, acc=acc, dim=dim, code_sgr=code_sgr, rst=rst))

    return "\n".join(out) + "\n"
