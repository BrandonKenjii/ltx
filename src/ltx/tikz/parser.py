"""Parse bare TikZ snippets, .tikz files, and full .tex documents into TikzJobs."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from ltx.constants import (
    ALL_DIAGRAM_ENVS,
    DEFAULT_TIKZ_LIBS,
    ENV_BEGIN_RE,
    PGFPLOTS_ENVS,
    PKG_OPTS_RE,
    PRELOADED_RICH_PACKAGES,
    SAFE_TIKZ_PACKAGES,
)
from ltx.render.pdf import autodetect_tikz_packages
from ltx.scanner import is_escaped
from ltx.tikz.lexer import (
    parse_lib_list,
    read_braced_args,
    read_delimited,
    skip_ws_and_comments,
    strip_tex_comments,
)
from ltx.util import check_unsafe

_LIB_DIRECTIVES = frozenset({
    "usetikzlibrary", "usepgflibrary", "usepgfplotslibrary", "useforestlibrary",
})
_SINGLE_ARG_DIRECTIVES = frozenset({
    "tikzset", "pgfplotsset", "ctikzset", "forestset",
    "pgfdeclarelayer", "pgfsetlayers",
})
_SKIP_SINGLE_DIRECTIVES = frozenset({
    "pagestyle", "thispagestyle", "title", "author", "date", "geometry",
})
_MACRO_DEF_DIRECTIVES = frozenset({
    "newcommand", "renewcommand", "providecommand",
})
_PGFMATH_DIRECTIVES = frozenset({
    "pgfmathsetmacro", "pgfmathsetlengthmacro", "pgfmathsetcount", "tdplotsetmaincoords",
})
_CMD_NAME_RE = re.compile(r"\\([A-Za-z@]+)")
_BORDER_OPT_RE = re.compile(r"\bborder\s*=\s*([0-9]+(?:\.[0-9]+)?)\s*pt\b")
_OUTSIDE_WRAP_RE = re.compile(r"\\(?:centering|(?:begin|end)\{(?:figure\*?|center)\}(?:\[[^\]]*\])?)")
_STANDALONE_CMD_RE = re.compile(r"^\\(?:begin\{|tikz(?![a-zA-Z])|chemfig\b|Tree\b)")

_PRUNABLE_HEAVY_PKGS = frozenset({
    "pgfplots", "circuitikz", "forest", "tikz-3dplot", "tkz-euclide", "chemfig", "tikz-qtree",
})
_PKG_STYLE_OWNER = {
    "pgfplotsset": "pgfplots",
    "ctikzset": "circuitikz",
    "forestset": "forest",
}
_PKG_LIB_OWNER = {
    "usepgfplotslibrary": "pgfplots",
    "useforestlibrary": "forest",
}


@dataclass
class _ParsedDirectives:
    packages: list[tuple[str, str]]
    lib_cmds: list[tuple[str, str]]
    lines: list[str]
    border: float | None
    rest_pos: int = 0


@dataclass(frozen=True)
class TikzJob:
    preamble: str
    diagrams: tuple[str, ...]
    border: float
    diagram_preambles: tuple[str, ...] = ()

    def preamble_for(self, idx: int) -> str:
        if 0 <= idx < len(self.diagram_preambles):
            return self.diagram_preambles[idx]
        return self.preamble


def _append_safe_chunk(text: str, start: int, end_pos: int, out: _ParsedDirectives) -> tuple[int, str | None]:
    chunk = text[start:end_pos]
    unsafe = check_unsafe(chunk)
    if unsafe:
        return -1, unsafe
    out.lines.append(chunk)
    return end_pos, None


def _parse_border_opt(raw_opts: str, out: _ParsedDirectives) -> None:
    bm = _BORDER_OPT_RE.search(raw_opts)
    if bm and out.border is None:
        out.border = float(bm.group(1))


def _parse_documentclass(text: str, _start: int, pos: int, _cmd: str, out: _ParsedDirectives) -> tuple[int, str | None]:
    pos = skip_ws_and_comments(text, pos)
    opt = read_delimited(text, pos, "[", "]")
    if opt is not None:
        pos = skip_ws_and_comments(text, opt[1])
        _parse_border_opt(opt[0], out)
    grp = read_delimited(text, pos, "{", "}")
    if grp is None:
        return -1, "malformed \\documentclass directive"
    return grp[1], None


def _parse_usepackage(text: str, _start: int, pos: int, _cmd: str, out: _ParsedDirectives) -> tuple[int, str | None]:
    pos = skip_ws_and_comments(text, pos)
    opts = ""
    opt = read_delimited(text, pos, "[", "]")
    if opt is not None:
        opts = strip_tex_comments(opt[0]).strip()
        pos = skip_ws_and_comments(text, opt[1])
    grp = read_delimited(text, pos, "{", "}")
    if grp is None:
        return -1, "malformed \\usepackage directive"
    for item in strip_tex_comments(grp[0]).split(","):
        pkg = item.strip()
        if not pkg:
            continue
        if pkg not in SAFE_TIKZ_PACKAGES:
            return -1, f"blocked or unsupported package: {pkg}"
        if pkg in PRELOADED_RICH_PACKAGES:
            continue
        if opts and not PKG_OPTS_RE.match(opts):
            return -1, f"invalid package options for {pkg}"
        out.packages.append((opts, pkg))
    return grp[1], None


def _parse_lib_directive(text: str, _start: int, pos: int, cmd: str, out: _ParsedDirectives) -> tuple[int, str | None]:
    grp = read_delimited(text, skip_ws_and_comments(text, pos), "{", "}")
    if grp is None:
        return -1, f"malformed \\{cmd} directive"
    libs, err = parse_lib_list(grp[0])
    if err:
        return -1, err
    out.lib_cmds.extend((cmd, lib) for lib in libs)
    return grp[1], None


def _parse_standaloneconfig(text: str, _start: int, pos: int, _cmd: str, out: _ParsedDirectives) -> tuple[int, str | None]:
    grp = read_delimited(text, skip_ws_and_comments(text, pos), "{", "}")
    if grp is None:
        return -1, "malformed \\standaloneconfig directive"
    _parse_border_opt(grp[0], out)
    return grp[1], None


def _parse_single_arg(text: str, start: int, pos: int, cmd: str, out: _ParsedDirectives) -> tuple[int, str | None]:
    grp = read_delimited(text, skip_ws_and_comments(text, pos), "{", "}")
    if grp is None:
        return -1, f"malformed \\{cmd} directive"
    return _append_safe_chunk(text, start, grp[1], out)


def _parse_tikzstyle(text: str, start: int, pos: int, _cmd: str, out: _ParsedDirectives) -> tuple[int, str | None]:
    n = len(text)
    grp = read_delimited(text, skip_ws_and_comments(text, pos), "{", "}")
    if grp is None:
        return -1, "malformed \\tikzstyle directive"
    pos = skip_ws_and_comments(text, grp[1])
    if pos >= n or text[pos] != "=":
        return -1, "malformed \\tikzstyle directive"
    br = read_delimited(text, skip_ws_and_comments(text, pos + 1), "[", "]")
    if br is None:
        return -1, "malformed \\tikzstyle directive"
    end_pos = br[1] + (1 if br[1] < n and text[br[1]] == ";" else 0)
    return _append_safe_chunk(text, start, end_pos, out)


def _parse_color_def(text: str, start: int, pos: int, cmd: str, out: _ParsedDirectives) -> tuple[int, str | None]:
    pos = skip_ws_and_comments(text, pos)
    opt = read_delimited(text, pos, "[", "]")
    if opt is not None:
        pos = opt[1]
    res = read_braced_args(text, pos, 3 if cmd == "definecolor" else 2)
    if res is None:
        return -1, f"malformed \\{cmd} directive"
    return _append_safe_chunk(text, start, res[1], out)


def _parse_macro_def(text: str, start: int, pos: int, cmd: str, out: _ParsedDirectives) -> tuple[int, str | None]:
    n = len(text)
    if pos < n and text[pos] == "*":
        pos += 1
    pos = skip_ws_and_comments(text, pos)
    if pos < n and text[pos] == "{":
        nm = read_delimited(text, pos, "{", "}")
        if nm is None:
            return -1, f"malformed \\{cmd} directive"
        pos = nm[1]
    elif pos < n and text[pos] == "\\":
        cm = _CMD_NAME_RE.match(text, pos)
        pos = cm.end() if cm else pos + 2
    else:
        return -1, f"malformed \\{cmd} directive"
    for _ in range(2):
        opt = read_delimited(text, skip_ws_and_comments(text, pos), "[", "]")
        if opt is None:
            break
        pos = opt[1]
    body_grp = read_delimited(text, skip_ws_and_comments(text, pos), "{", "}")
    if body_grp is None:
        return -1, f"malformed \\{cmd} directive"
    return _append_safe_chunk(text, start, body_grp[1], out)


def _parse_math_operator(text: str, start: int, pos: int, _cmd: str, out: _ParsedDirectives) -> tuple[int, str | None]:
    if pos < len(text) and text[pos] == "*":
        pos += 1
    res = read_braced_args(text, pos, 2)
    if res is None:
        return -1, "malformed \\DeclareMathOperator directive"
    return _append_safe_chunk(text, start, res[1], out)


def _parse_paired_delimiter(text: str, start: int, pos: int, cmd: str, out: _ParsedDirectives) -> tuple[int, str | None]:
    res = read_braced_args(text, pos, 1)
    if res is None:
        return -1, f"malformed \\{cmd} directive"
    pos = skip_ws_and_comments(text, res[1])
    opt = read_delimited(text, pos, "[", "]")
    if opt is not None:
        pos = opt[1]
    tail = read_braced_args(text, pos, 3 if cmd.endswith("X") else 2)
    if tail is None:
        return -1, f"malformed \\{cmd} directive"
    return _append_safe_chunk(text, start, tail[1], out)


def _parse_pgfmath_macro(text: str, start: int, pos: int, cmd: str, out: _ParsedDirectives) -> tuple[int, str | None]:
    pos = skip_ws_and_comments(text, pos)
    if cmd != "tdplotsetmaincoords" and pos < len(text) and text[pos] == "\\":
        cm = _CMD_NAME_RE.match(text, pos)
        pos = cm.end() if cm else pos + 2
        res = read_braced_args(text, pos, 1)
    else:
        res = read_braced_args(text, pos, 2)
    if res is None:
        return -1, f"malformed \\{cmd} directive"
    return _append_safe_chunk(text, start, res[1], out)


def _dispatch_directive(text: str, start: int, pos: int, cmd: str, out: _ParsedDirectives) -> tuple[int, str | None] | None:
    if cmd == "documentclass":
        return _parse_documentclass(text, start, pos, cmd, out)
    if cmd == "usepackage":
        return _parse_usepackage(text, start, pos, cmd, out)
    if cmd in _LIB_DIRECTIVES:
        return _parse_lib_directive(text, start, pos, cmd, out)
    if cmd == "standaloneconfig":
        return _parse_standaloneconfig(text, start, pos, cmd, out)
    if cmd in _SINGLE_ARG_DIRECTIVES:
        return _parse_single_arg(text, start, pos, cmd, out)
    if cmd == "tikzstyle":
        return _parse_tikzstyle(text, start, pos, cmd, out)
    if cmd in ("definecolor", "colorlet"):
        return _parse_color_def(text, start, pos, cmd, out)
    if cmd in _MACRO_DEF_DIRECTIVES:
        return _parse_macro_def(text, start, pos, cmd, out)
    if cmd == "DeclareMathOperator":
        return _parse_math_operator(text, start, pos, cmd, out)
    if cmd in ("DeclarePairedDelimiter", "DeclarePairedDelimiterX"):
        return _parse_paired_delimiter(text, start, pos, cmd, out)
    if cmd in _PGFMATH_DIRECTIVES:
        return _parse_pgfmath_macro(text, start, pos, cmd, out)
    return None


def _parse_tikz_directives(text: str, stop_at_unknown: bool) -> tuple[_ParsedDirectives | None, str | None]:
    out = _ParsedDirectives([], [], [], None)
    n = len(text)
    i = 0
    while i < n:
        i = skip_ws_and_comments(text, i)
        if i >= n:
            break
        start = i
        m = _CMD_NAME_RE.match(text, i)
        if not m:
            if stop_at_unknown:
                break
            nl = text.find("\n", i)
            i = n if nl == -1 else nl + 1
            continue
        cmd, pos = m.group(1), m.end()
        handled = _dispatch_directive(text, start, pos, cmd, out)
        if handled is not None:
            next_i, err = handled
            if err is not None:
                return None, err
            i = next_i
            continue
        if cmd in _SKIP_SINGLE_DIRECTIVES and not stop_at_unknown:
            grp = read_delimited(text, skip_ws_and_comments(text, pos), "{", "}")
            i = grp[1] if grp is not None else pos
            continue
        if stop_at_unknown:
            break
        nl = text.find("\n", start)
        end_ln = n if nl == -1 else nl + 1
        unsafe = check_unsafe(strip_tex_comments(text[start:end_ln]))
        if unsafe:
            return None, unsafe
        i = end_ln

    out.rest_pos = i
    return out, None


def _find_top_level_diagram_envs(text: str) -> list[tuple[int, int, str, str]]:
    """Find top-level TikZ/PGFPlots environments in text, ignoring comments and nested matches."""
    found: list[tuple[int, int, str, str]] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n and text[i + 1] == "\\":
            i += 2
            continue
        if ch == "%":
            nl = text.find("\n", i + 1)
            i = n if nl == -1 else nl + 1
            continue
        if ch == "\\" and text.startswith("\\begin{", i) and not is_escaped(text, i):
            em = ENV_BEGIN_RE.match(text, i)
            if em and em.group(1) in ALL_DIAGRAM_ENVS:
                env = em.group(1)
                begin_tok, end_tok = f"\\begin{{{env}}}", f"\\end{{{env}}}"
                depth = 1
                j = em.end()
                while j < n and depth > 0:
                    if text[j] == "%":
                        nl = text.find("\n", j + 1)
                        j = n if nl == -1 else nl + 1
                    elif text.startswith(begin_tok, j) and not is_escaped(text, j):
                        depth += 1
                        j += len(begin_tok)
                    elif text.startswith(end_tok, j) and not is_escaped(text, j):
                        depth -= 1
                        j += len(end_tok)
                    else:
                        j += 1
                if depth == 0:
                    found.append((i, j, env, text[i:j].strip()))
                    i = j
                    continue
        i += 1
    return found


def _split_document(raw: str) -> tuple[bool, str, str]:
    if "\\begin{document}" not in strip_tex_comments(raw):
        return False, "", raw
    pos = 0
    doc_start = -1
    while pos < len(raw):
        pos = skip_ws_and_comments(raw, pos)
        if raw.startswith("\\begin{document}", pos):
            doc_start = pos
            break
        pos += 1
    if doc_start == -1:
        return False, "", raw
    head = raw[:doc_start]
    body = raw[doc_start + len("\\begin{document}") :]
    epos = 0
    while epos < len(body):
        epos = skip_ws_and_comments(body, epos)
        if body.startswith("\\end{document}", epos):
            body = body[:epos]
            break
        epos += 1
    return True, head, body


def _wrap_env(env: str, chunk: str) -> str:
    if env in PGFPLOTS_ENVS:
        return f"\\begin{{tikzpicture}}\n{chunk}\n\\end{{tikzpicture}}"
    return chunk


def _extract_diagrams(rest: str, has_document: bool) -> list[str]:
    envs = _find_top_level_diagram_envs(rest)
    if (has_document and envs) or len(envs) > 1:
        return [_wrap_env(env, chunk) for _, _, env, chunk in envs]
    if len(envs) == 1:
        s, e, env, chunk = envs[0]
        outside = _OUTSIDE_WRAP_RE.sub("", strip_tex_comments(rest[:s] + rest[e:])).strip()
        return [_wrap_env(env, chunk) if not outside else rest]
    stripped = strip_tex_comments(rest).lstrip()
    if _STANDALONE_CMD_RE.match(stripped):
        return [rest]
    return [f"\\begin{{tikzpicture}}\n{rest}\n\\end{{tikzpicture}}"]


def _line_owner(line: str) -> str | None:
    m = _CMD_NAME_RE.match(line.lstrip())
    return _PKG_STYLE_OWNER.get(m.group(1)) if m else None


def _assemble_preamble(
    scope_bodies: str,
    packages: list[tuple[str, str]],
    all_libs: list[tuple[str, str]],
    extra_lines: list[str],
    shared_scope: str,
    base_pre_stripped: str,
    *,
    prune: bool,
) -> str:
    needed_heavy = set(autodetect_tikz_packages(scope_bodies + "\n" + shared_scope, set())) if prune else None
    pre_parts: list[str] = []
    seen_pkgs: set[str] = set()
    for opts, pkg in packages:
        if pkg in seen_pkgs:
            continue
        if needed_heavy is not None and not opts and pkg in _PRUNABLE_HEAVY_PKGS and pkg not in needed_heavy:
            continue
        seen_pkgs.add(pkg)
        pre_parts.append(f"\\usepackage[{opts}]{{{pkg}}}" if opts else f"\\usepackage{{{pkg}}}")

    active_extra = [
        ln
        for ln in extra_lines
        if (owner := _line_owner(ln)) is None or not prune or owner in seen_pkgs or (needed_heavy is not None and owner in needed_heavy)
    ]
    detect_src = scope_bodies + "\n" + "\n".join(active_extra)
    if not prune:
        detect_src += "\n" + " ".join(f"\\{c}" for c, _ in all_libs)
    for pkg in autodetect_tikz_packages(detect_src, seen_pkgs):
        seen_pkgs.add(pkg)
        pre_parts.append(f"\\usepackage{{{pkg}}}")

    if "pgfplots" in seen_pkgs and "compat=" not in base_pre_stripped and "compat=" not in "\n".join(active_extra):
        pre_parts.append("\\pgfplotsset{compat=newest}")

    grouped_libs: dict[str, list[str]] = {}
    seen_libs: set[tuple[str, str]] = {("usetikzlibrary", lib) for lib in DEFAULT_TIKZ_LIBS}
    for cmd, lib in all_libs:
        owner = _PKG_LIB_OWNER.get(cmd)
        if prune and owner is not None and owner not in seen_pkgs:
            continue
        if (cmd, lib) not in seen_libs:
            seen_libs.add((cmd, lib))
            grouped_libs.setdefault(cmd, []).append(lib)
    for cmd, libs in grouped_libs.items():
        pre_parts.append(f"\\{cmd}{{{','.join(libs)}}}")

    if base_pre_stripped:
        pre_parts.append(base_pre_stripped)
    pre_parts.extend(active_extra)
    return "\n".join(pre_parts)


def parse_tikz_source(
    raw: str,
    cli_libs: Sequence[str] = (),
    base_preamble: str = "",
    border_override: float | None = None,
) -> tuple[TikzJob | None, str | None]:
    """Parse a bare TikZ snippet, .tikz file, or full .tex document into a TikzJob."""
    packages: list[tuple[str, str]] = []
    lib_cmds: list[tuple[str, str]] = []
    extra_lines: list[str] = []
    doc_border: float | None = None

    has_document, head, body = _split_document(raw)
    if has_document:
        pd, err = _parse_tikz_directives(head, stop_at_unknown=False)
        if err or pd is None:
            return None, err or "failed to parse preamble"
        packages.extend(pd.packages)
        lib_cmds.extend(pd.lib_cmds)
        extra_lines.extend(pd.lines)
        doc_border = pd.border

    pd_body, err = _parse_tikz_directives(body, stop_at_unknown=True)
    if err or pd_body is None:
        return None, err or "failed to parse TikZ directives"
    packages.extend(pd_body.packages)
    lib_cmds.extend(pd_body.lib_cmds)
    extra_lines.extend(pd_body.lines)
    if doc_border is None and pd_body.border is not None:
        doc_border = pd_body.border
    rest = body[pd_body.rest_pos :].strip()

    stripped_rest = strip_tex_comments(rest)
    if not stripped_rest.strip():
        return None, "empty TikZ source"
    unsafe = check_unsafe(stripped_rest)
    if unsafe:
        return None, unsafe

    diagrams = _extract_diagrams(rest, has_document)
    all_libs = list(lib_cmds)
    for raw_lib in cli_libs:
        parsed, lerr = parse_lib_list(raw_lib)
        if lerr:
            return None, lerr
        all_libs.extend(("usetikzlibrary", lib) for lib in parsed)

    shared_extra = [ln for ln in extra_lines if _line_owner(ln) is None]
    shared_libs = [c for c, _ in all_libs if c not in _PKG_LIB_OWNER]
    shared_scope = "\n".join(shared_extra) + "\n" + " ".join(f"\\{c}" for c in shared_libs)
    base_pre_stripped = base_preamble.strip()

    full_preamble = _assemble_preamble("\n".join(diagrams), packages, all_libs, extra_lines, shared_scope, base_pre_stripped, prune=False)
    diag_preambles = tuple(
        _assemble_preamble(d, packages, all_libs, extra_lines, shared_scope, base_pre_stripped, prune=True)
        for d in diagrams
    )
    border = border_override if border_override is not None else (doc_border if doc_border is not None else 4.0)
    return TikzJob(preamble=full_preamble, diagrams=tuple(diagrams), border=border, diagram_preambles=diag_preambles), None


def is_tikz_block_incomplete(text: str) -> bool:
    """Return True if a TikZ REPL buffer has unclosed \\begin{...} or {...} blocks."""
    env_depth = 0
    brace_depth = 0
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch == "%":
            nl = text.find("\n", i + 1)
            i = n if nl == -1 else nl + 1
            continue
        if ch == "\\" and i + 1 < n:
            if text.startswith("\\begin{", i):
                grp = read_delimited(text, i + 6, "{", "}")
                if grp is not None:
                    env_depth += 1
                    i = grp[1]
                    continue
            elif text.startswith("\\end{", i):
                grp = read_delimited(text, i + 4, "{", "}")
                if grp is not None:
                    env_depth = max(0, env_depth - 1)
                    i = grp[1]
                    continue
            i += 2
            continue
        if ch == "{":
            brace_depth += 1
        elif ch == "}":
            brace_depth = max(0, brace_depth - 1)
        i += 1
    return env_depth > 0 or brace_depth > 0
