"""Note-taking helpers: frontmatter, callouts, wikilinks, task lists, and equation labels/refs."""

from __future__ import annotations

import re

from ltx_cli.scanner import _find_fence_close, _find_fence_open

_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)", re.S)
_CALLOUT_RE = re.compile(r"^([ \t]*>[ \t]*)\[!([A-Za-z]+)\][+-]?[ \t]*(.*)$")
_TASK_OPEN_RE = re.compile(r"^([ \t]*[-*+][ \t]+)\[ \]([ \t]+)")
_TASK_DONE_RE = re.compile(r"^([ \t]*[-*+][ \t]+)\[[xX]\]([ \t]+)")
_WIKILINK_RE = re.compile(r"(?<!\!)\[\[([^\]|#]+)(?:#([^\]|]+))?(?:\|([^\]]+))?\]\]")
_CODE_SPAN_RE = re.compile(r"(`+)([^`\n]+?)\1")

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


def _format_frontmatter(raw_yaml: str) -> str:
    """Turn YAML frontmatter into a compact, readable Markdown header line."""
    fields: list[str] = []
    title = ""
    for ln in raw_yaml.splitlines():
        st = ln.strip()
        if not st or st.startswith("#") or ":" not in st:
            continue
        k, v = st.split(":", 1)
        key = k.strip().lower()
        val = v.strip().strip('"').strip("'")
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


def _replace_wikilinks_outside_code(line: str) -> str:
    out: list[str] = []
    pos = 0
    for cm in _CODE_SPAN_RE.finditer(line):
        seg = line[pos : cm.start()]
        out.append(_WIKILINK_RE.sub(lambda m: f"**{m.group(3) or (m.group(1) + (' #' + m.group(2) if m.group(2) else ''))}**", seg))
        out.append(cm.group(0))
        pos = cm.end()
    tail = line[pos:]
    out.append(_WIKILINK_RE.sub(lambda m: f"**{m.group(3) or (m.group(1) + (' #' + m.group(2) if m.group(2) else ''))}**", tail))
    return "".join(out)


def preprocess_markdown_notes(text: str) -> str:
    """Enhance Obsidian/Markdown notes (frontmatter, callouts, checkboxes, wikilinks) before rendering."""
    src = text.replace("\r\n", "\n").replace("\r", "\n")
    prefix = ""
    fm = _FRONTMATTER_RE.match(src)
    if fm:
        raw_yaml = fm.group(1)
        # Only treat leading `--- ... ---` as YAML frontmatter if it contains key:value pairs.
        if any(":" in ln and not ln.strip().startswith("#") for ln in raw_yaml.splitlines()):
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
    """Resolve `\\label{...}` -> `\\quad\\text{(N)}` and `\\eqref{...}`/`\\ref{...}` -> `(N)`/`N` outside code fences.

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

    # Pass 1: tag labels outside fenced code blocks
    out_parts: list[str] = []
    n = len(text)
    pos = 0
    while pos < n:
        fence = _find_fence_open(text, pos)
        if fence is not None:
            fc, count, body_start = fence
            close_end = _find_fence_close(text, body_start, fc, count)
            out_parts.append(text[pos:close_end])
            pos = close_end
            continue
        nl = text.find("\n", pos)
        end = n if nl == -1 else nl + 1
        seg = text[pos:end]
        out_parts.append(_LABEL_RE.sub(_tag_label, seg))
        pos = end

    tagged = "".join(out_parts)
    if not labels:
        return text

    # Pass 2: replace \eqref{...} and \ref{...} outside fenced code blocks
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
        seg = tagged[pos:end]
        seg = _EQREF_RE.sub(lambda m: f"({labels[m.group(1)]})" if m.group(1) in labels else m.group(0), seg)
        seg = _REF_RE.sub(lambda m: f"{labels[m.group(1)]}" if m.group(1) in labels else m.group(0), seg)
        final_parts.append(seg)
        pos = end
    return "".join(final_parts)
