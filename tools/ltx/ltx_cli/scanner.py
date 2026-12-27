"""Math scanner safe against code blocks, inline code, escaped \\$, and $5 currency."""

from __future__ import annotations

import re
from dataclasses import dataclass

from ltx_cli.constants import ALL_DIAGRAM_ENVS, ENV_BEGIN_RE, MATH_ENVS, MAX_INLINE_MATH_LEN
from ltx_cli.terminal import strip_ansi_with_map

_CURRENCY_RE = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?(?:[\s,.;:!?)}\]]|$)")
_CURRENCY_NUM_ONLY_RE = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?$")
_CURRENCY_PREFIX_RE = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")
_MATH_AFTER_NUM_RE = re.compile(
    r"(?:\s*[+\-*/=<>\\^_~|&]|[,:;]\s*(?:\d|\\|\.\.\.|[a-zA-Z](?:\s*[,;:=<>+\-*/^_$]|$)))"
)
_BLANK_LINE_RE = re.compile(r"\n[ \t]*\n")
_BQ_LINE_PREFIX_RE = re.compile(r"^[ \t]*(?:>[ \t]*)+")
_MACRO_LINE_RE = re.compile(
    r"^\\(?:newcommand|renewcommand|providecommand|DeclareMathOperator|DeclarePairedDelimiter)\b"
)


@dataclass(frozen=True)
class MathSpan:
    start: int       # start index in plain text
    end: int         # end index in plain text
    expr: str        # inner LaTeX expression (or full \begin{env}...\end{env})
    display: bool
    is_env: bool = False
    is_whole_line: bool = False


@dataclass(frozen=True)
class FencedDiagramSpan:
    start: int       # start index of opening fence in plain text
    end: int         # end index of closing fence in plain text (before trailing \n)
    code: str        # full TikZ source preserving preambles/libraries/styles
    lang: str        # lowercase fence language tag
    replace: bool = True  # True to replace fence with rendered diagram; False to append preview below


def preceding_backslashes(text: str, pos: int) -> int:
    n = 0
    i = pos - 1
    while i >= 0 and text[i] == "\\":
        n += 1
        i -= 1
    return n


def is_escaped(text: str, pos: int) -> bool:
    return (preceding_backslashes(text, pos) % 2) == 1


def is_diagram_expr(expr: str, is_env: bool) -> bool:
    if not is_env:
        return False
    em = ENV_BEGIN_RE.match(expr.strip())
    return bool(em and em.group(1) in ALL_DIAGRAM_ENVS)


def _find_fence_open(text: str, line_start: int) -> tuple[str, int, int] | None:
    """If line starting at line_start opens a markdown code fence, return (char, count, line_end)."""
    n = len(text)
    i = line_start
    while i < n and text[i] in " \t":
        if i - line_start >= 4 and text[i] == " ":
            return None
        i += 1
    if i >= n or text[i] not in ("`", "~"):
        return None
    fc = text[i]
    j = i
    while j < n and text[j] == fc:
        j += 1
    count = j - i
    if count < 3:
        return None
    nl = text.find("\n", j)
    line_end = n if nl == -1 else nl + 1
    if fc == "`" and "`" in text[j:line_end]:
        return None
    return fc, count, line_end


def _find_fence_close(text: str, start: int, fc: str, count: int) -> int:
    n = len(text)
    pos = start
    while pos < n:
        nl = text.find("\n", pos)
        line_end = n if nl == -1 else nl + 1
        line = text[pos:line_end].rstrip("\r\n")
        stripped = line.lstrip(" ")
        if len(line) - len(stripped) <= 3 and stripped.startswith(fc * count):
            if stripped.lstrip(fc).strip(" \t") == "":
                return line_end
        pos = line_end
    return n


def _skip_inline_code(text: str, start: int, *, stop_at_blank: bool) -> int:
    """Return index right after a backtick code span (or past the opening run if unclosed)."""
    n = len(text)
    j = start
    while j < n and text[j] == "`":
        j += 1
    tick_len = j - start
    limit = n
    if stop_at_blank:
        blank = text.find("\n\n", j)
        if blank != -1:
            limit = blank
    k = j
    while k < limit:
        if text[k] == "`":
            m = k
            while m < limit and text[m] == "`":
                m += 1
            if m - k == tick_len:
                return m
            k = m
        else:
            k += 1
    return j


def _find_unescaped(text: str, token: str, start: int, step: int) -> int:
    k = text.find(token, start)
    while k != -1 and is_escaped(text, k):
        k = text.find(token, k + step)
    return k


def _find_closing_double_dollar(text: str, start: int) -> int:
    n = len(text)
    k = text.find("$$", start)
    while k != -1 and (is_escaped(text, k) or (k + 2 < n and text[k + 2] == "$")):
        k = text.find("$$", k + 2)
    return k


def _find_matching_env_end(plain: str, env_name: str, search_start: int) -> int:
    """Return index of matching `\\end{env_name}` handling nested same-name environments."""
    begin_tok = f"\\begin{{{env_name}}}"
    end_tok = f"\\end{{{env_name}}}"
    depth = 1
    pos = search_start
    n = len(plain)
    while pos < n and depth > 0:
        next_end = _find_unescaped(plain, end_tok, pos, 1)
        if next_end == -1:
            return -1
        next_begin = _find_unescaped(plain, begin_tok, pos, 1)
        if next_begin != -1 and next_begin < next_end:
            depth += 1
            pos = next_begin + len(begin_tok)
        else:
            depth -= 1
            if depth == 0:
                return next_end
            pos = next_end + len(end_tok)
    return -1


def _clean_multiline_math(plain: str, open_pos: int, inner: str) -> str:
    """Strip Markdown blockquote `>` prefixes on continuation lines when a multi-line span is inside a blockquote."""
    if "\n" not in inner:
        return inner.strip()
    ls = plain.rfind("\n", 0, open_pos) + 1
    if not _BQ_LINE_PREFIX_RE.match(plain[ls:open_pos]):
        return inner.strip()
    cleaned = [_BQ_LINE_PREFIX_RE.sub("", ln) for ln in inner.splitlines()]
    return "\n".join(cleaned).strip()


def _scan_backslash_math(plain: str, i: int) -> tuple[MathSpan | None, int]:
    nxt = plain[i + 1]
    if nxt in ("[", "("):
        close_tok = r"\]" if nxt == "[" else r"\)"
        found = _find_unescaped(plain, close_tok, i + 2, 2)
        if found != -1:
            inner = _clean_multiline_math(plain, i, plain[i + 2 : found])
            if inner:
                return MathSpan(i, found + 2, inner, display=(nxt == "[")), found + 2
        return None, i + 1

    if plain.startswith("\\begin{", i):
        em = ENV_BEGIN_RE.match(plain, i)
        if em and em.group(1) in MATH_ENVS:
            end_tok = f"\\end{{{em.group(1)}}}"
            k = _find_matching_env_end(plain, em.group(1), em.end())
            if k != -1:
                end_pos = k + len(end_tok)
                inner = _clean_multiline_math(plain, i, plain[i:end_pos])
                return MathSpan(i, end_pos, inner, display=True, is_env=True), end_pos
    return None, i + 1


def _scan_dollar_math(plain: str, i: int) -> tuple[MathSpan | None, int]:
    n = len(plain)
    j = i
    while j < n and plain[j] == "$":
        j += 1
    dlen = j - i

    if dlen == 2:
        found = _find_closing_double_dollar(plain, j)
        if found != -1:
            inner = _clean_multiline_math(plain, i, plain[j:found])
            if inner:
                return MathSpan(i, found + 2, inner, display=True), found + 2
        return None, j

    if dlen != 1 or j >= n or plain[j].isspace():
        return None, j

    is_currency_like = bool(_CURRENCY_RE.match(plain, j))

    limit = min(n, j + MAX_INLINE_MATH_LEN)
    blank = _BLANK_LINE_RE.search(plain, j, limit)
    if blank:
        limit = blank.start()

    k = j
    found = -1
    while k < limit:
        if plain[k] == "`":
            break
        if plain[k] == "$" and not is_escaped(plain, k):
            if plain[k - 1].isspace() or (k + 1 < n and (plain[k + 1] == "$" or plain[k + 1].isdigit())):
                break
            found = k
            break
        k += 1

    if found != -1:
        inner = plain[j:found].strip()
        if inner and not inner.isdigit() and not _CURRENCY_NUM_ONLY_RE.fullmatch(inner):
            if is_currency_like:
                pm = _CURRENCY_PREFIX_RE.match(plain, j)
                if not pm or not _MATH_AFTER_NUM_RE.match(plain, pm.end()):
                    return None, j
            return MathSpan(i, found + 1, inner, display=False), found + 1
    return None, j


def _annotate_whole_lines(plain: str, spans: list[MathSpan]) -> list[MathSpan]:
    n = len(plain)
    out: list[MathSpan] = []
    for sp in spans:
        if sp.display:
            ls = plain.rfind("\n", 0, sp.start) + 1
            le = plain.find("\n", sp.end)
            if le == -1:
                le = n
            whole = plain[ls : sp.start].strip() == "" and plain[sp.end : le].strip() == ""
            out.append(MathSpan(sp.start, sp.end, sp.expr, sp.display, sp.is_env, whole))
        else:
            out.append(sp)
    return out


_FENCED_MATH_LANGS = frozenset({"math"})
_DEDICATED_DIAGRAM_LANGS = frozenset({"tikz", "tikzcd", "tikz-cd", "pgfplots", "circuitikz", "forest"})
_FENCED_DIAGRAM_LANGS = _DEDICATED_DIAGRAM_LANGS | frozenset({"latex", "tex"})
_TIKZ_CMD_RE = re.compile(
    r"\\(?:draw|fill|filldraw|path|node|coordinate|shade|shadedraw|clip|foreach|addplot|"
    r"usetikzlibrary|tikzset|tikzstyle|pgfplotsset|pgfmathsetmacro|pic|matrix|graph|tikz|"
    r"arrow|ar|ctikzset|forestset|tdplot|tkz|chemfig)\b"
)
_STANDALONE_DOC_WRAP_RE = re.compile(
    r"\\(?:centering|(?:begin|end)\{(?:document|figure\*?|center)\}(?:\[[^\]]*\])?)"
)
_DIRECTIVE_HEAD_RE = re.compile(
    r"^(?:%.*|\\(?:documentclass|usepackage|usetikzlibrary|usepgflibrary|usepgfplotslibrary|"
    r"useforestlibrary|standaloneconfig|tikzset|tikzstyle|pgfplotsset|ctikzset|forestset|"
    r"pgfdeclarelayer|pgfsetlayers|definecolor|colorlet|newcommand|renewcommand|providecommand|"
    r"DeclareMathOperator|DeclarePairedDelimiter|pgfmathsetmacro|pgfmathsetlengthmacro|"
    r"pgfmathsetcount|tdplotsetmaincoords)\b.*)$"
)


def _fence_lang(plain: str, line_start: int, body_start: int, fc: str) -> str:
    header = plain[line_start:body_start].strip().lstrip(fc).strip()
    if not header:
        return ""
    return header.split()[0].lower()


def _fence_body(plain: str, body_start: int, close_end: int, fc: str, count: int) -> str:
    chunk = plain[body_start:close_end]
    lines = chunk.splitlines()
    if lines:
        last_stripped = lines[-1].lstrip(" ")
        if len(lines[-1]) - len(last_stripped) <= 3 and last_stripped.startswith(fc * count):
            if last_stripped.lstrip(fc).strip(" \t") == "":
                lines.pop()
    return "\n".join(lines).strip()


def scan_math(plain: str, *, include_fenced_math: bool = False) -> list[MathSpan]:
    """Scan plain text for inline and display LaTeX spans."""
    spans: list[MathSpan] = []
    n = len(plain)
    i = 0
    at_line_start = True

    while i < n:
        ch = plain[i]
        if ch == "\n":
            at_line_start = True
            i += 1
            continue

        if at_line_start:
            fence = _find_fence_open(plain, i)
            if fence is not None:
                fc, count, body_start = fence
                close_end = _find_fence_close(plain, body_start, fc, count)
                if include_fenced_math and _fence_lang(plain, i, body_start, fc) in _FENCED_MATH_LANGS:
                    body = _fence_body(plain, body_start, close_end, fc, count)
                    if body:
                        em = ENV_BEGIN_RE.match(body)
                        is_env = bool(em and em.group(1) in MATH_ENVS and body.endswith(f"\\end{{{em.group(1)}}}"))
                        span_end = close_end - 1 if close_end > i and plain[close_end - 1] == "\n" else close_end
                        spans.append(MathSpan(i, span_end, body, display=True, is_env=is_env))
                i = close_end
                at_line_start = True
                continue
        if ch not in (" ", "\t"):
            at_line_start = False

        if ch == "`" and not is_escaped(plain, i):
            i = _skip_inline_code(plain, i, stop_at_blank=True)
            continue

        if ch == "\\" and not is_escaped(plain, i) and i + 1 < n:
            span, i = _scan_backslash_math(plain, i)
            if span is not None:
                spans.append(span)
            continue

        if ch == "$" and not is_escaped(plain, i):
            span, i = _scan_dollar_math(plain, i)
            if span is not None:
                spans.append(span)
            continue

        i += 1

    return _annotate_whole_lines(plain, spans)


def scan_fenced_diagrams(plain: str) -> list[FencedDiagramSpan]:
    """Find TikZ/diagram code inside fenced ```tikz/```tikzcd/```pgfplots/```latex blocks.

    Preserves the full TikZ source (including `\\usetikzlibrary`, `\\tikzset`, `\\usepackage`,
    `\\definecolor`, `\\documentclass{standalone}`, etc.) so the internal `tikz` renderer
    can compile it cleanly.
    """
    found: list[FencedDiagramSpan] = []
    n = len(plain)
    pos = 0
    while pos < n:
        fence = _find_fence_open(plain, pos)
        if fence is not None:
            fc, count, body_start = fence
            close_end = _find_fence_close(plain, body_start, fc, count)
            lang = _fence_lang(plain, pos, body_start, fc)
            if lang in _FENCED_DIAGRAM_LANGS:
                body = _fence_body(plain, body_start, close_end, fc, count)
                if body:
                    prepared = _prepare_fenced_diagram(body, lang)
                    if prepared is not None:
                        code, replace = prepared
                        span_end = close_end - 1 if close_end > pos and plain[close_end - 1] == "\n" else close_end
                        found.append(FencedDiagramSpan(pos, span_end, code, lang, replace=replace))
            pos = close_end
            continue
        nl = plain.find("\n", pos)
        pos = n if nl == -1 else nl + 1
    return found


def _has_diagram_env(body: str) -> bool:
    for em in ENV_BEGIN_RE.finditer(body):
        env_name = em.group(1)
        if env_name in ALL_DIAGRAM_ENVS:
            if _find_matching_env_end(body, env_name, em.end()) != -1:
                return True
    return False


def _strip_diagram_envs(body: str) -> str:
    """Remove all top-level diagram environments from `body` to inspect surrounding text."""
    out: list[str] = []
    n = len(body)
    i = 0
    while i < n:
        if body[i] == "\\" and body.startswith("\\begin{", i) and not is_escaped(body, i):
            em = ENV_BEGIN_RE.match(body, i)
            if em and em.group(1) in ALL_DIAGRAM_ENVS:
                end_tok = f"\\end{{{em.group(1)}}}"
                k = _find_matching_env_end(body, em.group(1), em.end())
                if k != -1:
                    i = k + len(end_tok)
                    continue
        out.append(body[i])
        i += 1
    return "".join(out)


def _is_pure_diagram_latex(body: str) -> bool:
    """Return True if a ```latex/```tex block consists solely of preamble directives + diagram env(s)."""
    doc_m = re.search(r"\\begin\{document\}", body)
    check_body = body[doc_m.end() :] if doc_m else body
    if doc_m:
        end_m = re.search(r"\\end\{document\}", check_body)
        if end_m:
            check_body = check_body[: end_m.start()]
    rem = _strip_diagram_envs(check_body)
    rem = _STANDALONE_DOC_WRAP_RE.sub("", rem)
    brace_depth = 0
    for ln in rem.splitlines():
        st = ln.strip()
        if not st or st.startswith("%"):
            continue
        if brace_depth > 0:
            brace_depth = max(0, brace_depth + st.count("{") - st.count("}"))
            continue
        if _DIRECTIVE_HEAD_RE.match(st):
            brace_depth = max(0, st.count("{") - st.count("}"))
            continue
        return False
    return True


def _prepare_fenced_diagram(body: str, lang: str) -> tuple[str, bool] | None:
    """Return `(tikz_source, replace_fence)` if `body` is a renderable diagram block, else None."""
    has_env = _has_diagram_env(body)
    if has_env:
        if lang in _DEDICATED_DIAGRAM_LANGS:
            return body, True
        return body, _is_pure_diagram_latex(body)

    if lang == "tikz" and _TIKZ_CMD_RE.search(body):
        return body, True
    if lang in ("tikzcd", "tikz-cd") and ("\\arrow" in body or "\\ar" in body or "&" in body):
        return f"\\begin{{tikzcd}}\n{body}\n\\end{{tikzcd}}", True
    if lang == "circuitikz" and _TIKZ_CMD_RE.search(body):
        return f"\\begin{{circuitikz}}\n{body}\n\\end{{circuitikz}}", True
    if lang == "forest" and "[" in body and "]" in body:
        return f"\\begin{{forest}}\n{body}\n\\end{{forest}}", True
    if lang == "pgfplots" and ("\\addplot" in body or "\\pgfplotsset" in body):
        return body, True
    return None


def has_unclosed_block(text: str) -> bool:
    """Return True if streaming buffer ends inside an open fence or display math block."""
    plain, _ = strip_ansi_with_map(text)
    n = len(plain)
    i = 0
    at_line_start = True
    while i < n:
        ch = plain[i]
        if ch == "\n":
            at_line_start = True
            i += 1
            continue
        if at_line_start:
            fence = _find_fence_open(plain, i)
            if fence is not None:
                fc, count, body_start = fence
                end = _find_fence_close(plain, body_start, fc, count)
                if end == n and not plain[body_start:].rstrip().endswith(fc * count):
                    return True
                i = end
                at_line_start = True
                continue
        if ch not in (" ", "\t"):
            at_line_start = False

        if ch == "`" and not is_escaped(plain, i):
            i = _skip_inline_code(plain, i, stop_at_blank=False)
            continue

        if ch == "\\" and not is_escaped(plain, i):
            if plain.startswith(r"\[", i):
                k = _find_unescaped(plain, r"\]", i + 2, 2)
                if k == -1:
                    return True
                i = k + 2
                continue
            if plain.startswith("\\begin{", i):
                em = ENV_BEGIN_RE.match(plain, i)
                if em and em.group(1) in MATH_ENVS:
                    end_tok = f"\\end{{{em.group(1)}}}"
                    k = _find_unescaped(plain, end_tok, em.end(), 1)
                    if k == -1:
                        return True
                    i = k + len(end_tok)
                    continue

        if ch == "$" and not is_escaped(plain, i) and plain.startswith("$$", i) and not plain.startswith("$$$", i):
            k = _find_closing_double_dollar(plain, i + 2)
            if k == -1:
                return True
            i = k + 2
            continue

        i += 1
    return False


def extract_tex_preamble(text: str) -> tuple[str, str]:
    """For .tex files with \\begin{document}, extract macro definitions and body."""
    m_begin = re.search(r"\\begin\{document\}", text)
    if not m_begin:
        return "", text
    head = text[: m_begin.start()]
    body = text[m_begin.end() :]
    m_end = re.search(r"\\end\{document\}", body)
    if m_end:
        body = body[: m_end.start()]
    macros = [st for line in head.splitlines() if _MACRO_LINE_RE.match(st := line.strip())]
    return "\n".join(macros), body


def strip_outer_delims(expr: str) -> tuple[str, bool | None, bool]:
    """If expr is a single wrapped LaTeX span, return (inner, forced_display, is_env)."""
    s = expr.strip()
    if s.startswith("$$") and s.endswith("$$") and len(s) > 4:
        return s[2:-2].strip(), True, False
    if s.startswith(r"\[") and s.endswith(r"\]") and len(s) > 4:
        return s[2:-2].strip(), True, False
    if s.startswith(r"\(") and s.endswith(r"\)") and len(s) > 4:
        return s[2:-2].strip(), False, False
    if s.startswith("$") and s.endswith("$") and len(s) > 2 and not s.startswith("$$"):
        if "$" not in s[1:-1].replace(r"\$", ""):
            return s[1:-1].strip(), False, False
    em = ENV_BEGIN_RE.match(s)
    if em and em.group(1) in MATH_ENVS and s.endswith(f"\\end{{{em.group(1)}}}"):
        return s, True, True
    return s, None, False
