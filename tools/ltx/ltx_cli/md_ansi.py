"""Theme-synced built-in ANSI Markdown renderer (fallback when `glow` is unavailable)."""

from __future__ import annotations

import re
import textwrap

from ltx_cli.theme import ansi_fg, hex_to_rgb, is_dark_hex, load_theme

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)(?:\s+#+\s*)?$")
_HR_RE = re.compile(r"^[ \t]{0,3}(?:(\*[ \t]*){3,}|(-[ \t]*){3,}|(_[ \t]*){3,})$")
_FENCE_RE = re.compile(r"^([ \t]{0,3})(`{3,}|~{3,})(.*)$")
_UL_RE = re.compile(r"^([ \t]*)([-*+])\s+(.*)$")
_OL_RE = re.compile(r"^([ \t]*)(\d+[.)])\s+(.*)$")
_BQ_RE = re.compile(r"^[ \t]{0,3}>\s?(.*)$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{3,}:?(?:\s*\|\s*:?-{3,}:?)*\s*\|?\s*$")

_CODE_SPAN_RE = re.compile(r"(`+)([^`\n]+?)\1")
_LINK_RE = re.compile(r"(?<!!)\[([^\]]+)\]\(([^)\s]+)(?:\s+[\"'][^\"']*[\"'])?\)")
_BOLD_ITALIC_RE = re.compile(r"\*\*\*(.+?)\*\*\*|___(.+?)___")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*|(?<!\w)__(.+?)__(?!\w)")
_ITALIC_RE = re.compile(r"(?<!\*)\*(?!\s)(.+?)(?<!\s)\*(?!\*)|(?<!\w)_(?!\s)(.+?)(?<!\s)_(?!\w)")
_STRIKE_RE = re.compile(r"~~(.+?)~~")
_ANSI_STRIP_RE = re.compile(r"\x1b\[[0-9;:]*m|\x1b\]8;[^\x07]*\x07")


def _ansi_bg(h: str) -> str:
    r, g, b = hex_to_rgb(h)
    return f"\x1b[48;2;{r};{g};{b}m"


def _visible_len(s: str) -> int:
    return len(_ANSI_STRIP_RE.sub("", s))


def _style_inline(
    text: str,
    *,
    acc: str,
    dim: str,
    code_sgr: str,
    rst: str,
) -> str:
    """Render inline Markdown emphasis, code spans, strikethrough, and links to ANSI."""
    placeholders: dict[str, str] = {}

    def _stash(styled: str) -> str:
        key = f"\x00MD{len(placeholders)}\x00"
        placeholders[key] = styled
        return key

    # Protect inline code spans first so *, _, ~ inside code are untouched.
    def _rep_code(m: re.Match[str]) -> str:
        inner = m.group(2)
        return _stash(f"{code_sgr} {inner} {rst}")

    out = _CODE_SPAN_RE.sub(_rep_code, text)

    # Links: render underlined accent label + dim URL (unless label == URL)
    def _rep_link(m: re.Match[str]) -> str:
        label, url = m.group(1), m.group(2)
        if label.strip() == url.strip():
            return _stash(f"\x1b[4m{acc}{url}{rst}")
        return _stash(f"\x1b[4m{acc}{label}{rst} {dim}({url}){rst}")

    out = _LINK_RE.sub(_rep_link, out)
    out = _BOLD_ITALIC_RE.sub(lambda m: f"\x1b[1;3m{m.group(1) or m.group(2)}\x1b[22;23m", out)
    out = _BOLD_RE.sub(lambda m: f"\x1b[1m{m.group(1) or m.group(2)}\x1b[22m", out)
    out = _ITALIC_RE.sub(lambda m: f"\x1b[3m{m.group(1) or m.group(2)}\x1b[23m", out)
    out = _STRIKE_RE.sub(lambda m: f"\x1b[9m{m.group(1)}\x1b[29m", out)

    for key, val in placeholders.items():
        out = out.replace(key, val)
    return out


def _split_table_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [cell.strip() for cell in s.split("|")]


def _render_table(
    header_line: str,
    body_lines: list[str],
    *,
    acc: str,
    dim: str,
    code_sgr: str,
    rst: str,
) -> list[str]:
    raw_rows = [_split_table_row(header_line), *[_split_table_row(ln) for ln in body_lines]]
    ncols = max((len(r) for r in raw_rows), default=0)
    if ncols == 0:
        return []
    norm_rows = [r + [""] * (ncols - len(r)) for r in raw_rows]
    styled_rows = [
        [_style_inline(cell, acc=acc, dim=dim, code_sgr=code_sgr, rst=rst) for cell in row]
        for row in norm_rows
    ]
    widths = [max(1, max(_visible_len(row[c]) for row in styled_rows)) for c in range(ncols)]

    out: list[str] = []
    # Header row
    hdr_cells = [
        f"\x1b[1m{styled_rows[0][c]}{rst}" + " " * (widths[c] - _visible_len(styled_rows[0][c]))
        for c in range(ncols)
    ]
    out.append("  " + f" {dim}│{rst} ".join(hdr_cells))
    # Separator
    out.append("  " + f"{dim}" + "─┼─".join("─" * w for w in widths) + rst)
    # Body rows
    for row in styled_rows[1:]:
        cells = [
            row[c] + " " * (widths[c] - _visible_len(row[c]))
            for c in range(ncols)
        ]
        out.append("  " + f" {dim}│{rst} ".join(cells))
    return out


def _wrap_preserving_prefix(
    text: str,
    width: int,
    first_prefix: str,
    sub_prefix: str,
    *,
    acc: str,
    dim: str,
    code_sgr: str,
    rst: str,
) -> list[str]:
    avail = max(20, width - max(_visible_len(first_prefix), _visible_len(sub_prefix)))
    wrapped = textwrap.wrap(
        text,
        width=avail,
        break_long_words=False,
        break_on_hyphens=False,
    ) or [""]
    lines: list[str] = []
    for idx, chunk in enumerate(wrapped):
        pfx = first_prefix if idx == 0 else sub_prefix
        lines.append(pfx + _style_inline(chunk, acc=acc, dim=dim, code_sgr=code_sgr, rst=rst))
    return lines


def render_markdown_ansi(
    text: str,
    *,
    width: int = 100,
    theme: dict[str, str] | None = None,
    is_light: bool = False,
) -> str:
    """Render Markdown to clean ANSI-styled terminal text without external tools."""
    pal = theme or load_theme()
    acc_hex = pal.get("ACCENT", "#8ec07c")
    dim_hex = pal.get("FG_DARK", "#7d8b82")
    bg_sel_hex = pal.get("BG_SELECTED", "#3d5343")

    acc = ansi_fg(acc_hex)
    dim = ansi_fg(dim_hex)
    code_fg = ansi_fg("#b31d28" if is_light else "#e69875")
    code_bg = _ansi_bg("#eef0f4" if is_light else bg_sel_hex)
    code_sgr = f"{code_fg}{code_bg}"
    h1_fg = ansi_fg("#1a1a1a" if not is_light and not is_dark_hex(acc_hex) else ("#ffffff" if is_light else pal.get("BG", "#1a1e1c")))
    h1_bg = _ansi_bg(acc_hex)
    rst = "\x1b[0m"

    w = max(40, width)
    src_lines = text.replace("\r\n", "\n").replace("\r", "\n").splitlines()
    out: list[str] = []
    i = 0
    n = len(src_lines)

    while i < n:
        line = src_lines[i]
        stripped = line.strip()

        if not stripped:
            if out and out[-1] != "":
                out.append("")
            i += 1
            continue

        # Fenced code block
        fm = _FENCE_RE.match(line)
        if fm:
            fc_char = fm.group(2)[0]
            fc_len = len(fm.group(2))
            lang = fm.group(3).strip().split()[0] if fm.group(3).strip() else ""
            i += 1
            if lang:
                out.append(f"  {dim}╭─ {lang}{rst}")
            else:
                out.append(f"  {dim}╭──{rst}")
            while i < n:
                cur = src_lines[i]
                cur_s = cur.lstrip(" ")
                if len(cur) - len(cur_s) <= 3 and cur_s.startswith(fc_char * fc_len) and cur_s.lstrip(fc_char).strip(" \t") == "":
                    i += 1
                    break
                out.append(f"  {dim}│{rst} {cur}")
                i += 1
            out.append(f"  {dim}╰──{rst}")
            continue

        # ATX Headings
        hm = _HEADING_RE.match(line)
        if hm:
            lvl = len(hm.group(1))
            title = _style_inline(hm.group(2).strip(), acc=acc, dim=dim, code_sgr=code_sgr, rst=rst)
            if out and out[-1] != "":
                out.append("")
            if lvl == 1:
                out.append(f"  \x1b[1m{h1_fg}{h1_bg} {title} {rst}")
            elif lvl == 2:
                out.append(f"  \x1b[1m{acc}{title}{rst}")
                out.append(f"  {dim}{'─' * min(w - 4, max(4, _visible_len(title)))}{rst}")
            else:
                out.append(f"  \x1b[1m{acc}{title}{rst}")
            i += 1
            continue

        # Horizontal rule
        if _HR_RE.match(line):
            out.append(f"  {dim}{'─' * min(w - 4, 60)}{rst}")
            i += 1
            continue

        # Markdown table (header + separator row)
        if "|" in line and i + 1 < n and _TABLE_SEP_RE.match(src_lines[i + 1]):
            header = line
            i += 2
            body: list[str] = []
            while i < n and src_lines[i].strip() and "|" in src_lines[i]:
                body.append(src_lines[i])
                i += 1
            out.extend(_render_table(header, body, acc=acc, dim=dim, code_sgr=code_sgr, rst=rst))
            continue

        # Blockquote
        bm = _BQ_RE.match(line)
        if bm:
            qtext = bm.group(1).strip()
            if not qtext:
                out.append(f"  {dim}│{rst}")
            else:
                out.extend(_wrap_preserving_prefix(
                    qtext, w, f"  {dim}│{rst} \x1b[3m", f"  {dim}│{rst} \x1b[3m",
                    acc=acc, dim=dim, code_sgr=code_sgr, rst=rst,
                ))
                if out:
                    out[-1] += rst
            i += 1
            continue

        # Unordered list
        ulm = _UL_RE.match(line)
        if ulm:
            lead = " " * (len(ulm.group(1).expandtabs(2)))
            body_txt = ulm.group(3).strip()
            out.extend(_wrap_preserving_prefix(
                body_txt, w, f"  {lead}{acc}•{rst} ", f"  {lead}  ",
                acc=acc, dim=dim, code_sgr=code_sgr, rst=rst,
            ))
            i += 1
            continue

        # Ordered list
        olm = _OL_RE.match(line)
        if olm:
            lead = " " * (len(olm.group(1).expandtabs(2)))
            num = olm.group(2)
            body_txt = olm.group(3).strip()
            out.extend(_wrap_preserving_prefix(
                body_txt, w, f"  {lead}{acc}{num}{rst} ", f"  {lead}{' ' * (len(num) + 1)}",
                acc=acc, dim=dim, code_sgr=code_sgr, rst=rst,
            ))
            i += 1
            continue

        # Regular paragraph line (preserve single-line standalone placeholder tokens verbatim)
        out.extend(_wrap_preserving_prefix(
            stripped, w, "  ", "  ", acc=acc, dim=dim, code_sgr=code_sgr, rst=rst,
        ))
        i += 1

    while out and out[-1] == "":
        out.pop()
    return "\n".join(out) + ("\n" if out else "")
