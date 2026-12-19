"""Argument coercion and response formatting helpers for MCP tool calls."""

from __future__ import annotations

import math
import os
import re

from ltx.theme import normalize_hex

_WS_RE = re.compile(r"[\r\n\t]+")


def alt_text(title: object, fallback: str) -> str:
    if not isinstance(title, str) or not title.strip():
        return fallback
    cleaned = _WS_RE.sub(" ", title).strip().replace("[", "(").replace("]", ")")
    return cleaned[:160] or fallback


def mcp_bool(args: dict[str, object], name: str, default: bool) -> bool:
    if name not in args or args[name] is None:
        return default
    val = args[name]
    if not isinstance(val, bool):
        raise ValueError(f"{name} must be a boolean")
    return val


def mcp_int(args: dict[str, object], name: str, default: int, lo: int, hi: int) -> int:
    if name not in args or args[name] is None:
        return default
    val = args[name]
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"{name} must be an integer")
    if val < lo or val > hi:
        raise ValueError(f"{name} must be between {lo} and {hi}")
    return val


def mcp_float(args: dict[str, object], name: str, lo: float, hi: float) -> float | None:
    if name not in args or args[name] is None:
        return None
    val = args[name]
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{name} must be a number")
    fval = float(val)
    if not math.isfinite(fval) or fval < lo or fval > hi:
        raise ValueError(f"{name} must be between {lo:g} and {hi:g}")
    return fval


def mcp_hex(args: dict[str, object], name: str) -> str | None:
    if name not in args or args[name] is None:
        return None
    val = args[name]
    if not isinstance(val, str):
        raise ValueError(f"{name} must be a hex color string")
    return normalize_hex(val)


def tool_error(message: str) -> dict[str, object]:
    return {"content": [{"type": "text", "text": message}], "isError": True}


def include_inline_image() -> bool:
    return os.environ.get("LTX_MCP_NO_INLINE_IMAGE") != "1"
