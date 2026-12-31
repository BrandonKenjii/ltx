"""Note-taking helpers: frontmatter, callouts, wikilinks, task lists, and equation labels/refs."""

from __future__ import annotations

import re

from ltx_cli.scanner import _find_fence_close, _find_fence_open, _skip_inline_code, is_escaped, scan_math

_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)", re.S)
_YAML_KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*)[ \t]*:(.*)$")
_YAML_LIST_ITEM_RE = re.compile(r"^[ \t]*-[ \t]+(.*)$")
_CALLOUT_RE = re.compile(r"^([ \t]*>[ \t]*)\[!([A-Za-z]+)\][+-]?[ \t]*(.*)$")
_TASK_OPEN_RE = re.compile(r"^([ \t]*[-*+][ \t]+)\[ \]([ \t]+)")
_TASK_DONE_RE = re.compile(r"^([ \t]*[-*+][ \t]+)\[[xX]\]([ \t]+)")
_WIKILINK_RE = re.compile(r"(?<!\!)\[\[([^\]|#]+)(?:#([^\]|]+))?(?:\|([^\]]+))?\]\]")

_CALLOUT_ICONS: dict[str, tuple[str, str]] = {
    "NOTE": ("✎", "Note"),
    "INFO": ("ℹ", "Info"),
    "TIP": ("💡", "Tip"),
    "HINT": ("💡", "Hint"),
    "IMPORTANT": ("❗", "Important"),
    "WARNING": ("⚠", "Warning"),
    "CAUTION": ("⚠", "Caution"),
    "DANGER": ("⛔", "Danger"),
    "DEFINITION": ("◆", "Definition"),
    "THEOREM": ("★", "Theorem"),
    "LEMMA": ("◇", "Lemma"),
    "PROPOSITION": ("◇", "Proposition"),
    "COROLLARY": ("▹", "Corollary"),
    "PROOF": ("∎", "Proof"),
    "EXAMPLE": ("▸", "Example"),
    "QUESTION": ("?", "Question"),
    "SUMMARY": ("≡", "Summary"),
    "ABSTRACT": ("≡", "Abstract"),
    "TODO": ("☐", "Todo"),
}

_LABEL_RE = re.compile(r"\\label\{([A-Za-z0-9_.:-]+)\}")
_EQREF_RE = re.compile(r"\\eqref\{([A-Za-z0-9_.:-]+)\}")
_REF_RE = re.compile(r"\\ref\{([A-Za-z0-9_.:-]+)\}")


def _is_valid_yaml_frontmatter(raw_yaml: str) -> bool:
    """Return True only if every non-empty line looks like YAML metadata (not prose)."""
    has_key = False
    for ln in raw_yaml.splitlines():
        st = ln.strip()
        if not st or st.startswith("#"):
            continue
        if _YAML_KEY_RE.match(ln):
            has_key = True
            continue
        if _YAML_LIST_ITEM_RE.match(ln) or ln[:1] in (" ", "\t"):
            continue
        return False
    return has_key


def _format_frontmatter(raw_yaml: str) -> str:
    """Turn YAML frontmatter (including multiline lists) into a compact Markdown header."""
    fields: list[str] = []
    title = ""
    lines = raw_yaml.splitlines()
    i = 0
    n = len(lines)
    while i < n:
        ln = lines[i]
        m = _YAML_KEY_RE.match(ln)
        if not m:
            i += 1
            continue
        key = m.group(1).strip().lower()
        val = m.group(2).strip().strip('"').strip("'")
        if not val:
            items: list[str] = []
            j = i + 1
            while j < n:
                nxt = lines[j]
                if not nxt.strip() or nxt.strip().startswith("#"):
                    j += 1
                    continue
                lm = _YAML_LIST_ITEM_RE.match(nxt)
                if lm:
                    item_val = lm.group(1).strip().strip('"').strip("'")
                    if item_val:
                        items.append(item_val)
                    j += 1
                    continue
                break
            if items:
                val = ", ".join(items)
                i = j - 1
        i += 1
        if not val:
            continue
        if key == "title":
            title = val
        elif key in ("course", "subject", "date", "author", "topic", "tags"):
            fields.append(f"**{key.capitalize()}:** {val}")
    parts: list[str] = []
    if title:
        parts.append(f"# {title}")
    if fields:
        parts.append(" · ".join(fields))
    return ("\n\n".join(parts) + "\n\n---\n\n") if parts else ""


def _transform_outside_inline_code(line: str, fn: object) -> str:
    """Apply `fn(segment)` only to non-backtick-code segments of a single line."""
    out: list[str] = []
    n = len(line)
    pos = 0
    i = 0
    while i < n:
        if line[i] == "`" and not is_escaped(line, i):
            end = _skip_inline_code(line, i, stop_at_blank=True)
            if end > i and line[end - 1] == "`":
                if i > pos:
                    out.append(fn(line[pos:i]))  # type: ignore[operator]
                out.append(line[i:end])
                pos = end
                i = end
                continue
            i = end
            continue
        i += 1
    if pos < n:
        out.append(fn(line[pos:]))  # type: ignore[operator]
    return "".join(out)


def _replace_wikilinks_outside_code(line: str) -> str:
    return _transform_outside_inline_code(
        line,
        lambda seg: _WIKILINK_RE.sub(
            lambda m: f"**{m.group(3) or (m.group(1) + (' #' + m.group(2) if m.group(2) else ''))}**",
            seg,
        ),
    )


def preprocess_markdown_notes(text: str) -> str:
    """Enhance Obsidian/Markdown notes (frontmatter, callouts, checkboxes, wikilinks) before rendering."""
    src = text.replace("\r\n", "\n").replace("\r", "\n")
    prefix = ""
    fm = _FRONTMATTER_RE.match(src)
    if fm:
        raw_yaml = fm.group(1)
        if _is_valid_yaml_frontmatter(raw_yaml):
            prefix = _format_frontmatter(raw_yaml)
            src = src[fm.end() :]

    lines = src.splitlines(keepends=True)
    out: list[str] = []
    idx = 0
    n = len(lines)
    joined = src
    pos = 0
    while idx < n:
        ln = lines[idx]
        fence = _find_fence_open(joined, pos)
        if fence is not None:
            fc, count, body_start = fence
            close_end = _find_fence_close(joined, body_start, fc, count)
            out.append(joined[pos:close_end])
            # Advance idx and pos in lockstep
            consumed = joined[pos:close_end].count("\n")
            if not joined[pos:close_end].endswith("\n"):
                idx = n
            else:
                idx += consumed
            pos = close_end
            continue

        body = ln.rstrip("\n")
        nl = "\n" if ln.endswith("\n") else ""

        cm = _CALLOUT_RE.match(body)
        if cm:
            lead, kind_raw, title = cm.group(1), cm.group(2).upper(), cm.group(3).strip()
            icon, default_label = _CALLOUT_ICONS.get(kind_raw, ("▸", kind_raw.title()))
            label = title if title else default_label
            body = f"{lead}**{icon} {label}**"
        else:
            body = _TASK_OPEN_RE.sub(r"\1☐\2", body)
            body = _TASK_DONE_RE.sub(r"\1☑\2", body)
            body = _replace_wikilinks_outside_code(body)

        out.append(body + nl)
        pos += len(ln)
        idx += 1

    return prefix + "".join(out)


def resolve_latex_eq_refs(text: str) -> str:
    """Resolve `\\label{...}` inside math spans -> `\\quad\\text{(N)}` and `\\eqref{...}`/`\\ref{...}` -> `(N)`/`N`.

    Isolated display math compiles one expression at a time, so pre-resolving labels lets
    multi-equation derivations in lecture notes show clean equation numbers and references
    without triggering amsmath's `\\tag not allowed here` error in inline/displaystyle wrappers.
    """
    if "\\label{" not in text:
        return text

    labels: dict[str, int] = {}
    counter = 0

    def _tag_label(m: re.Match[str]) -> str:
        nonlocal counter
        name = m.group(1)
        if name not in labels:
            counter += 1
            labels[name] = counter
        return f"\\quad\\text{{({labels[name]})}}"

    # Pass 1: tag \label{...} only inside actual math spans (leaves prose/section labels & code untouched).
    spans = scan_math(text, include_fenced_math=True)
    if not spans:
        return text
    out_parts: list[str] = []
    cursor = 0
    for sp in spans:
        if sp.start > cursor:
            out_parts.append(text[cursor : sp.start])
        seg = text[sp.start : sp.end]
        out_parts.append(_LABEL_RE.sub(_tag_label, seg))
        cursor = sp.end
    if cursor < len(text):
        out_parts.append(text[cursor:])

    tagged = "".join(out_parts)
    if not labels:
        return text

    def _replace_refs(seg: str) -> str:
        seg = _EQREF_RE.sub(lambda m: f"({labels[m.group(1)]})" if m.group(1) in labels else m.group(0), seg)
        return _REF_RE.sub(lambda m: f"{labels[m.group(1)]}" if m.group(1) in labels else m.group(0), seg)

    # Pass 2: replace \eqref{...} and \ref{...} outside fenced code blocks and inline code spans.
    final_parts: list[str] = []
    pos = 0
    n = len(tagged)
    while pos < n:
        fence = _find_fence_open(tagged, pos)
        if fence is not None:
            fc, count, body_start = fence
            close_end = _find_fence_close(tagged, body_start, fc, count)
            final_parts.append(tagged[pos:close_end])
            pos = close_end
            continue
        nl = tagged.find("\n", pos)
        end = n if nl == -1 else nl + 1
        final_parts.append(_transform_outside_inline_code(tagged[pos:end], _replace_refs))
        pos = end
    return "".join(final_parts)
