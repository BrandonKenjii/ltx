"""Ask AI rendering and one-shot CLI mode (`ltx --ai`)."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path

from ltx_cli.ai import (
    LTX_AI_SYSTEM_INSTRUCTIONS,
    LTX_TYPST_AI_SYSTEM_INSTRUCTIONS,
    AiReply,
    AiSession,
    parse_ai_tool,
)
from ltx_cli.composite import DocumentScene, export_scene
from ltx_cli.modes.markdown import render_markdown
from ltx_cli.render_client import RemoteRenderer
from ltx_cli.terminal import TermMetrics
from ltx_cli.theme import ansi_fg, load_theme


def render_ai_response(
    text: str,
    renderer: RemoteRenderer,
    tm: TermMetrics,
    inline_dpi: int,
    display_dpi: int,
    bg_hex: str | None = None,
    indent: int = 2,
    center: bool = True,
    width: int | None = None,
    *,
    collect_scene: bool = False,
    base_dir: Path | None = None,
    theme: dict[str, str] | None = None,
) -> tuple[str, DocumentScene | None]:
    """Render an AI Markdown response with inline/display LaTeX, internal TikZ diagrams, and images."""
    scene = DocumentScene() if collect_scene else None
    rendered = render_markdown(
        text,
        renderer,
        tm,
        inline_dpi,
        display_dpi,
        bg_hex,
        indent,
        center,
        width,
        collector=scene.items if scene is not None else None,
        base_dir=base_dir or Path.cwd(),
        render_images=True,
        render_fenced_math=True,
        always_render_md=True,
        theme=theme,
        report_diagram_errors=True,
    )
    return rendered, scene


def run_ai_oneshot(
    prog: str,
    inputs: Sequence[str],
    renderer: RemoteRenderer,
    tm: TermMetrics,
    theme: dict[str, str],
    inline_dpi: int,
    display_dpi: int,
    bg_hex: str | None,
    indent: int,
    center: bool = True,
    width: int | None = None,
    *,
    ai_cmd: str | None = None,
    ai_continue: bool = False,
    ai_resume: str | None = None,
    copy: bool = False,
    card: bool = False,
    out_path: Path | None = None,
) -> int:
    """Send a single prompt to the configured CLI AI agent and render its output in Kitty."""
    parts: list[str] = []
    arg_prompt = " ".join(inputs).strip()
    if arg_prompt:
        parts.append(arg_prompt)
    if not sys.stdin.isatty():
        piped = sys.stdin.read().strip()
        if piped:
            parts.append(piped)
    prompt = "\n\n".join(parts).strip()
    if not prompt:
        return 0

    spec, err = parse_ai_tool(ai_cmd)
    if err or spec is None:
        sys.stderr.write(f"{prog}: {err}\n")
        return 2

    sys_instr = LTX_TYPST_AI_SYSTEM_INSTRUCTIONS if renderer.typst_mode else LTX_AI_SYSTEM_INSTRUCTIONS
    session = AiSession(spec, system_instructions=sys_instr)
    if ai_resume:
        session.set_session_id(ai_resume)
    elif ai_continue:
        session.set_continue()

    try:
        reply: AiReply = session.ask(prompt, persistent=False, theme=theme)
    finally:
        session.close()

    if reply.canceled:
        dim = ansi_fg(theme["FG_DARK"])
        sys.stderr.write(f"{dim}canceled\x1b[0m\n")
        return 130

    if reply.error:
        sys.stderr.write(f"{prog}: {reply.error}\n")
        if not reply.text.strip():
            return 1

    if not reply.text.strip():
        return 0

    need_scene = bool(copy or out_path)
    rendered, scene = render_ai_response(
        reply.text,
        renderer,
        tm,
        inline_dpi,
        display_dpi,
        bg_hex,
        indent,
        center,
        width,
        collect_scene=need_scene,
        theme=theme,
    )

    had_err = bool(reply.error)
    pal = theme if theme is not None else load_theme()
    if need_scene and scene is not None:
        if export_scene(
            prog, scene, tm, pal, fg=renderer.fg, bg_hex=bg_hex, card=card,
            renderer=renderer, out_path=out_path, copy=copy,
        ):
            had_err = True
        if out_path is not None:
            return 1 if had_err else 0

    sys.stdout.write(rendered)
    if rendered and not rendered.endswith("\n"):
        sys.stdout.write("\n")
    sys.stdout.flush()
    return 1 if had_err else 0
