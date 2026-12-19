"""MCP server instructions and JSON Schema tool definitions."""

from __future__ import annotations

from ltx.constants import MATH_FONT_NAMES

MCP_INSTRUCTIONS = (
    "Render LaTeX math equations and TikZ diagrams (including tikz-cd, pgfplots, "
    "circuitikz, and forest) into theme-synced rounded card PNG images (plus optional "
    "SVG or PDF output for TikZ). Use render_latex for equations or multi-line math "
    "environments and render_tikz for diagrams or plots you want to show visually in "
    "chat. Both tools return an inline image/png content block along with the saved "
    "file path and a Markdown image reference under ~/.cache/ltx/renders/."
)

_FONT_ENUM = ["auto", *MATH_FONT_NAMES]

MCP_TOOLS: list[dict[str, object]] = [
    {
        "name": "render_latex",
        "description": (
            "Render a LaTeX math expression or math environment (such as align*, "
            "pmatrix, tikzcd, or \\cancel) to a PNG image (default: rounded "
            "theme-colored card). Returns an inline PNG image block, the saved file "
            "path, and a Markdown image reference."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "latex": {
                    "type": "string",
                    "description": "LaTeX math expression or environment. Outer $...$, $$...$$, \\(...\\), or \\[...\\] delimiters are stripped automatically.",
                },
                "display": {
                    "type": "boolean",
                    "default": True,
                    "description": "Render in display style (true) or inline style (false).",
                },
                "card": {
                    "type": "boolean",
                    "default": True,
                    "description": "Render on a rounded theme-colored card for readability on any chat background. Set false for a transparent (or solid bg) PNG.",
                },
                "light": {
                    "type": "boolean",
                    "default": False,
                    "description": "Use a white background with dark foreground (unless fg/bg override it).",
                },
                "dpi": {
                    "type": "integer",
                    "default": 300,
                    "minimum": 72,
                    "maximum": 600,
                    "description": "Output resolution in DPI (72–600).",
                },
                "fg": {
                    "type": "string",
                    "description": "Foreground hex color (e.g. #e3dcc8). Defaults to the active theme foreground.",
                },
                "bg": {
                    "type": "string",
                    "description": "Background/card hex color (e.g. #1a1e1c). Defaults to the active theme background when card is true.",
                },
                "title": {
                    "type": "string",
                    "description": "Short alt-text label used in the returned Markdown image reference.",
                },
                "font": {
                    "type": "string",
                    "enum": _FONT_ENUM,
                    "description": "Math font preset (default: auto, matched to the detected terminal font).",
                },
                "weight": {
                    "type": "number",
                    "minimum": 0.7,
                    "maximum": 2.0,
                    "description": "Optical stroke-weight compensation (0.7–2.0; default: auto from terminal font).",
                },
                "optical": {
                    "type": "boolean",
                    "default": True,
                    "description": "Enable optical font/size/weight matching and measured baseline alignment.",
                },
                "scale": {
                    "type": "number",
                    "minimum": 0.3,
                    "maximum": 4.0,
                    "description": "Size multiplier applied when computing DPI from cell_height.",
                },
                "cell_width": {
                    "type": "number",
                    "minimum": 2,
                    "maximum": 256,
                    "description": "Terminal cell width in pixels (enables 1:1 sub-cell baseline canvas for inline math).",
                },
                "cell_height": {
                    "type": "number",
                    "minimum": 8,
                    "maximum": 256,
                    "description": "Terminal cell height in pixels (computes optical DPI when dpi is omitted, and aligns inline math baseline).",
                },
            },
            "required": ["latex"],
            "additionalProperties": False,
        },
        "annotations": {
            "title": "Render LaTeX",
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "render_tikz",
        "description": (
            "Render a TikZ diagram (or tikz-cd, pgfplots/axis, circuitikz, forest, "
            "tikz-3dplot, or standalone .tex snippet) to a PNG image (default: rounded "
            "theme-colored card), optionally also saving SVG or PDF. arrows.meta, "
            "positioning, and calc are preloaded; black/white are adapted for dark "
            "themes unless light or raw_colors is true."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "code": {
                    "type": "string",
                    "description": "Bare TikZ commands, a diagram environment, or a standalone .tex snippet.",
                },
                "libraries": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Extra TikZ libraries to load (e.g. [\"shapes.geometric\", \"decorations.pathreplacing\"]).",
                },
                "card": {
                    "type": "boolean",
                    "default": True,
                    "description": "Render the PNG on a rounded theme-colored card.",
                },
                "light": {
                    "type": "boolean",
                    "default": False,
                    "description": "Render on a white background with dark foreground (disables dark-theme color adaptation).",
                },
                "raw_colors": {
                    "type": "boolean",
                    "default": False,
                    "description": "Keep explicit black/white colors unchanged on dark themes.",
                },
                "dpi": {
                    "type": "integer",
                    "default": 220,
                    "minimum": 72,
                    "maximum": 600,
                    "description": "PNG raster resolution in DPI (72–600).",
                },
                "border": {
                    "type": "number",
                    "default": 4,
                    "minimum": 0,
                    "maximum": 72,
                    "description": "Standalone border padding in pt (0–72).",
                },
                "fg": {
                    "type": "string",
                    "description": "Foreground hex color.",
                },
                "font": {
                    "type": "string",
                    "enum": _FONT_ENUM,
                    "description": "Optional math font preset for labels inside the diagram.",
                },
                "weight": {
                    "type": "number",
                    "minimum": 0.7,
                    "maximum": 2.0,
                    "description": "Optional explicit stroke-weight compensation (0.7–2.0). Not auto-applied to diagrams so semi-transparent fills stay unchanged.",
                },
                "optical": {
                    "type": "boolean",
                    "default": True,
                    "description": "Enable optical font matching for diagrams when font is auto.",
                },
                "bg": {
                    "type": "string",
                    "description": "Background/card hex color.",
                },
                "format": {
                    "type": "string",
                    "enum": ["png", "svg", "pdf"],
                    "default": "png",
                    "description": "Primary saved file format. When svg or pdf, a PNG preview image block is still returned for inline display.",
                },
                "title": {
                    "type": "string",
                    "description": "Short alt-text label used in the returned Markdown image reference.",
                },
            },
            "required": ["code"],
            "additionalProperties": False,
        },
        "annotations": {
            "title": "Render TikZ",
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
]
