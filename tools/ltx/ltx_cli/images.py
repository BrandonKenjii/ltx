"""Local PNG/image reference scanning and path resolution for terminal rendering."""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

from ltx_cli.layout import get_pil
from ltx_cli.render_client import RenderedGlyph
from ltx_cli.scanner import _find_fence_close, _find_fence_open, is_escaped

_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp"})
_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")
_MD_LINK_RE = re.compile(r"(!?)\[([^\]]*)\]\(([^)\n]+)\)")
_BARE_TOK_RE = re.compile(r"[^\s\[\]()<>\"'`]+")
_TRAILING_PUNCT = ".,;:!?)}\"'`"


@dataclass(frozen=True)
class ImageSpan:
    start: int       # start index in plain text
    end: int         # end index in plain text
    path: Path       # resolved existing image file path
    alt: str = ""
    replace: bool = False  # True for ![alt](path) (replace in place); False to append after line


def _has_valid_image_magic(path: Path) -> bool:
    """Fast magic-byte check so non-image or empty files never invoke Pillow."""
    try:
        with path.open("rb") as fh:
            head = fh.read(12)
    except OSError:
        return False
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return True
    if head.startswith(b"\xff\xd8\xff"):
        return True
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return True
    return False


def _strip_md_title(target: str) -> str:
    """Strip optional Markdown link title (`path "title"` or `<path with spaces> "title"`)."""
    s = target.strip()
    if s.startswith("<"):
        close = s.find(">")
        if close != -1:
            return s[1:close].strip()
    # Strip trailing quoted title: `path/to/img.png "caption"` or `'caption'`
    for q in ('"', "'"):
        m = re.match(rf'^(.+?)\s+{q}[^{q}]*{q}$', s)
        if m:
            return m.group(1).strip()
    return s


def resolve_image_path(raw: str, base_dir: Path | None = None) -> Path | None:
    """Resolve a local PNG/image reference to an existing readable image file, or None."""
    target = _strip_md_title(raw)
    if not target:
        return None

    is_file_uri = False
    if target.lower().startswith("file://"):
        is_file_uri = True
        rest = target[7:]
        if rest.lower().startswith("localhost/"):
            rest = rest[9:]
        # Strip optional URL fragment (#...) or query (?...)
        for sep in ("#", "?"):
            idx = rest.find(sep)
            if idx != -1:
                rest = rest[:idx]
        target = unquote(rest)
    elif _SCHEME_RE.match(target):
        return None

    # Try verbatim first, then URL-decoded (handles Markdown %20 paths)
    candidates_str = [target]
    if not is_file_uri and "%" in target:
        decoded = unquote(target)
        if decoded != target:
            candidates_str.append(decoded)

    for cand in candidates_str:
        # Strip optional fragment/query only in the basename segment (never truncate dirs like `C#/fig.png?v=1`).
        clean = cand
        if Path(clean).suffix.lower() not in _IMAGE_EXTS:
            last_sep = max(clean.rfind("/"), clean.rfind("\\"))
            head = clean[: last_sep + 1]
            tail = clean[last_sep + 1 :]
            for sep in ("#", "?"):
                if sep in tail:
                    tail = tail.split(sep, 1)[0]
            clean = head + tail
        if Path(clean).suffix.lower() not in _IMAGE_EXTS:
            continue
        p = Path(clean).expanduser()
        search_paths: list[Path] = []
        if p.is_absolute():
            search_paths.append(p)
        else:
            if base_dir is not None:
                search_paths.append(base_dir / p)
            search_paths.append(Path.cwd() / p)

        for sp in search_paths:
            try:
                resolved = sp.resolve()
            except OSError:
                continue
            if resolved.is_file() and os.access(resolved, os.R_OK) and _has_valid_image_magic(resolved):
                return resolved
    return None


def _overlaps(start: int, end: int, ranges: Sequence[tuple[int, int]]) -> bool:
    for rs, re_ in ranges:
        if start < re_ and end > rs:
            return True
    return False


def _scan_line_images(
    line: str,
    line_offset: int,
    base_dir: Path | None,
    exclude_ranges: Sequence[tuple[int, int]],
) -> list[ImageSpan]:
    """Scan a single non-fenced line for Markdown images, links, backtick paths, and bare paths."""
    found: list[ImageSpan] = []
    claimed: list[tuple[int, int]] = []
    n = len(line)
    i = 0

    while i < n:
        ch = line[i]

        # Inline backtick span: only match if the entire span is a single valid image path
        if ch == "`" and not is_escaped(line, i):
            j = i
            while j < n and line[j] == "`":
                j += 1
            tlen = j - i
            close = -1
            k = j
            while k < n:
                if line[k] == "`":
                    m = k
                    while m < n and line[m] == "`":
                        m += 1
                    if m - k == tlen:
                        close = k
                        break
                    k = m
                else:
                    k += 1
            if close != -1:
                span_end = close + tlen
                abs_s, abs_e = line_offset + i, line_offset + span_end
                if not _overlaps(abs_s, abs_e, exclude_ranges):
                    inner = line[j:close].strip()
                    if inner and "\n" not in inner:
                        img_path = resolve_image_path(inner, base_dir)
                        if img_path is not None:
                            found.append(ImageSpan(abs_s, abs_e, img_path, alt="", replace=False))
                claimed.append((i, span_end))
                i = span_end
                continue
            i = j
            continue

        # Markdown image `![alt](target)` or link `[label](target)`
        if (ch == "!" and i + 1 < n and line[i + 1] == "[") or ch == "[":
            if not is_escaped(line, i):
                ml = _MD_LINK_RE.match(line, i)
                if ml:
                    abs_s, abs_e = line_offset + ml.start(), line_offset + ml.end()
                    if not _overlaps(abs_s, abs_e, exclude_ranges):
                        img_path = resolve_image_path(ml.group(3), base_dir)
                        if img_path is not None:
                            is_img = ml.group(1) == "!"
                            found.append(ImageSpan(abs_s, abs_e, img_path, alt=ml.group(2).strip(), replace=is_img))
                            claimed.append((ml.start(), ml.end()))
                            i = ml.end()
                            continue
        i += 1

    # Scan remaining unclaimed regions for bare file:// URIs or local image paths
    for bm in _BARE_TOK_RE.finditer(line):
        bs, be = bm.span()
        if _overlaps(bs, be, claimed):
            continue
        abs_s, abs_e = line_offset + bs, line_offset + be
        if _overlaps(abs_s, abs_e, exclude_ranges):
            continue
        raw_tok = bm.group(0)
        tok = raw_tok.rstrip(_TRAILING_PUNCT)
        tok_start = abs_s
        img_path = resolve_image_path(tok, base_dir) if tok else None
        if img_path is None:
            lead = 0
            while lead < len(raw_tok) and raw_tok[lead] in "*_~":
                lead += 1
            stripped_tok = raw_tok[lead:].rstrip(_TRAILING_PUNCT + "*_~")
            if stripped_tok and stripped_tok != tok:
                img_path = resolve_image_path(stripped_tok, base_dir)
                if img_path is not None:
                    tok = stripped_tok
                    tok_start = abs_s + lead
        if img_path is not None:
            found.append(ImageSpan(tok_start, tok_start + len(tok), img_path, alt="", replace=False))

    found.sort(key=lambda sp: sp.start)

    # Deduplicate non-replacing spans referencing the same file on the same line
    replaced_paths = {sp.path for sp in found if sp.replace}
    seen_appended: set[Path] = set()
    deduped: list[ImageSpan] = []
    for sp in found:
        if sp.replace:
            deduped.append(sp)
        elif sp.path not in replaced_paths and sp.path not in seen_appended:
            seen_appended.add(sp.path)
            deduped.append(sp)
    return deduped


def scan_images(
    plain: str,
    base_dir: Path | None = None,
    *,
    exclude_ranges: Sequence[tuple[int, int]] = (),
) -> list[ImageSpan]:
    """Scan plain text (outside fenced code blocks) for local PNG/image references."""
    spans: list[ImageSpan] = []
    n = len(plain)
    pos = 0

    while pos < n:
        fence = _find_fence_open(plain, pos)
        if fence is not None:
            fc, count, body_start = fence
            pos = _find_fence_close(plain, body_start, fc, count)
            continue

        nl = plain.find("\n", pos)
        line_end = n if nl == -1 else nl
        line = plain[pos:line_end]
        if any(ext in line.lower() for ext in _IMAGE_EXTS):
            spans.extend(_scan_line_images(line, pos, base_dir, exclude_ranges))
        pos = n if nl == -1 else nl + 1

    return spans


def load_image_glyph(path: Path) -> RenderedGlyph | None:
    """Load dimensions of a local image file as a RenderedGlyph for Kitty/composite layout."""
    try:
        img_mod, _ = get_pil()
        with img_mod.open(path) as im:
            w, h = im.size
    except Exception:
        return None
    if w <= 0 or h <= 0:
        return None
    return RenderedGlyph(png_path=path, w=w, h=h, depth=0, height=h, has_baseline=False)
