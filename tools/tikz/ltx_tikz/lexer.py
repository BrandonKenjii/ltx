"""Small TeX lexing primitives shared by the TikZ parser and REPL."""

from __future__ import annotations

from ltx_tikz.constants import TIKZ_LIB_RE


def skip_ws_and_comments(text: str, i: int) -> int:
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in " \t\r\n":
            i += 1
        elif ch == "%":
            nl = text.find("\n", i + 1)
            i = n if nl == -1 else nl + 1
        else:
            break
    return i


def read_delimited(text: str, i: int, open_ch: str, close_ch: str) -> tuple[str, int] | None:
    """Read a balanced {...} or [...] group starting at i, respecting escapes and % comments."""
    n = len(text)
    if i >= n or text[i] != open_ch:
        return None
    depth = 0
    j = i
    while j < n:
        ch = text[j]
        if ch == "\\" and j + 1 < n:
            j += 2
            continue
        if ch == "%":
            nl = text.find("\n", j + 1)
            j = n if nl == -1 else nl + 1
            continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return text[i + 1 : j], j + 1
        j += 1
    return None


def strip_tex_comments(text: str) -> str:
    out: list[str] = []
    for ln in text.splitlines(keepends=True):
        i = 0
        n = len(ln)
        cut = n
        while i < n:
            if ln[i] == "\\" and i + 1 < n:
                i += 2
                continue
            if ln[i] == "%":
                cut = i
                break
            i += 1
        if cut < n and ln.endswith("\n"):
            out.append(ln[:cut] + "\n")
        else:
            out.append(ln[:cut])
    return "".join(out)


def parse_lib_list(raw: str) -> tuple[list[str], str | None]:
    cleaned = strip_tex_comments(raw)
    libs: list[str] = []
    for item in cleaned.split(","):
        tok = item.strip()
        if not tok:
            continue
        if not TIKZ_LIB_RE.match(tok):
            return [], f"invalid library name: {tok!r}"
        libs.append(tok)
    return libs, None


def read_braced_args(text: str, i: int, count: int) -> tuple[list[str], int] | None:
    args: list[str] = []
    pos = i
    for _ in range(count):
        pos = skip_ws_and_comments(text, pos)
        grp = read_delimited(text, pos, "{", "}")
        if grp is None:
            return None
        args.append(grp[0])
        pos = grp[1]
    return args, pos
