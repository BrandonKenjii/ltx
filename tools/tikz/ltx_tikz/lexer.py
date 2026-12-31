"""Shared TeX lexing primitives for the TikZ parser, incremental planner, plot cache, and REPL."""

from __future__ import annotations

import re

from ltx_tikz.constants import TIKZ_LIB_RE

_ENV_TAG_RE = re.compile(r"\\(begin|end)\{([A-Za-z*]+)\}")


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


def is_in_tex_comment(text: str, pos: int) -> bool:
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


def read_delimited(text: str, i: int, open_ch: str, close_ch: str) -> tuple[str, int] | None:
    """Read a balanced {...}, [...], or (...) group starting at i, respecting escapes, % comments, and nested braces."""
    n = len(text)
    if i >= n or text[i] != open_ch:
        return None
    depth = 0
    brace_depth = 0
    track_braces = open_ch != "{"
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
        if track_braces:
            if ch == "{":
                brace_depth += 1
                j += 1
                continue
            if ch == "}":
                brace_depth = max(0, brace_depth - 1)
                j += 1
                continue
            if brace_depth > 0:
                j += 1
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


def split_top_level_csv(text: str) -> list[tuple[int, int]]:
    """Split TeX option CSV on top-level commas, tracking `{}` and `[]` separately and skipping escapes/comments."""
    items: list[tuple[int, int]] = []
    n = len(text)
    brace_depth = 0
    bracket_depth = 0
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
        if ch == "{":
            brace_depth += 1
        elif ch == "}":
            brace_depth = max(0, brace_depth - 1)
        elif brace_depth == 0:
            if ch == "[":
                bracket_depth += 1
            elif ch == "]":
                bracket_depth = max(0, bracket_depth - 1)
            elif ch == "," and bracket_depth == 0:
                items.append((start, i))
                start = i + 1
        i += 1
    if start < n:
        items.append((start, n))
    return items


def parse_kv_options(opts: str) -> dict[str, str]:
    """Parse TikZ/PGFPlots `[k=v, flag, ...]` option lists respecting escapes, comments, and nested braces."""
    out: dict[str, str] = {}
    for s, e in split_top_level_csv(opts):
        part = strip_tex_comments(opts[s:e]).strip()
        if not part:
            continue
        eq = -1
        brace_depth = 0
        bracket_depth = 0
        i = 0
        pn = len(part)
        while i < pn:
            ch = part[i]
            if ch == "\\" and i + 1 < pn:
                i += 2
                continue
            if ch == "{":
                brace_depth += 1
            elif ch == "}":
                brace_depth = max(0, brace_depth - 1)
            elif brace_depth == 0:
                if ch == "[":
                    bracket_depth += 1
                elif ch == "]":
                    bracket_depth = max(0, bracket_depth - 1)
                elif ch == "=" and bracket_depth == 0:
                    eq = i
                    break
            i += 1
        if eq == -1:
            out[part] = ""
        else:
            k = part[:eq].strip()
            v = part[eq + 1 :].strip()
            if v.startswith("{") and v.endswith("}"):
                grp = read_delimited(v, 0, "{", "}")
                if grp and grp[1] == len(v):
                    v = grp[0]
            out[k] = v
    return out


def find_env_spans(text: str) -> list[tuple[str, int, int, int, int]]:
    """Return `(env, begin_start, begin_end, end_start, end_end)` spans sorted by `begin_start`."""
    stack: list[tuple[str, int, int]] = []
    out: list[tuple[str, int, int, int, int]] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            if text.startswith("\\begin{", i) or text.startswith("\\end{", i):
                em = _ENV_TAG_RE.match(text, i)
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
    out.sort(key=lambda item: item[1])
    return out
