"""Interactive LaTeX & Ask AI REPL mode (`ltx` on a TTY or `ltx -r`)."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

from ltx_cli.ai import KNOWN_AI_TOOLS, AiSession, detect_available_tools, parse_ai_tool
from ltx_cli.composite import DisplayRow, DocumentScene, copy_scene_to_clipboard, render_scene_png
from ltx_cli.constants import EXPORT_DPI, HISTORY_FILE
from ltx_cli.images import load_image_glyph, resolve_image_path, scan_images
from ltx_cli.layout import layout_display_glyph, layout_inline_glyph
from ltx_cli.modes.ai import render_ai_response
from ltx_cli.modes.filter import _term_font_args, render_text_chunk
from ltx_cli.render_client import RemoteRenderer, RenderSpec, spec_key
from ltx_cli.scanner import is_diagram_expr, scan_math, strip_outer_delims
from ltx_cli.terminal import copy_png_to_clipboard, get_term_metrics, kitty_image_seq, readline_history
from ltx_cli.theme import ansi_fg, normalize_hex

_AI_BADGE_HEX = "#7fbbb3"


@dataclass
class _ReplState:
    scale: float
    display_mode: bool = True
    last_spec: RenderSpec | None = None
    last_scene: DocumentScene | None = None
    last_ai_raw: str | None = None
    auto_copy: bool = False
    card: bool = False
    ai_mode: bool = False
    ai_session: AiSession | None = None
    ai_cmd: str | None = None
    ai_continue: bool = False
    ai_resume: str | None = None


def _ensure_ai_session(st: _ReplState) -> tuple[AiSession | None, str | None]:
    if st.ai_session is not None:
        return st.ai_session, None
    spec, err = parse_ai_tool(st.ai_cmd)
    if err or spec is None:
        return None, err or "failed to configure AI CLI tool"
    session = AiSession(spec)
    if st.ai_resume:
        session.set_session_id(st.ai_resume)
    elif st.ai_continue:
        session.set_continue()
    st.ai_session = session
    return session, None


def _export_last(
    line: str,
    st: _ReplState,
    renderer: RemoteRenderer,
    theme: dict[str, str],
    bg_hex: str | None,
    force_kitty: bool,
    dim: str,
    red: str,
    grn: str,
    rst: str,
) -> None:
    is_card = line == ":card"
    if st.last_scene is not None:
        tm = get_term_metrics(force_kitty)
        font_path, cell_pct = _term_font_args(renderer)
        if line.startswith(":save "):
            try:
                png = render_scene_png(
                    st.last_scene, tm, theme, fg=renderer.fg, bg_hex=bg_hex, card=st.card,
                    baseline_ratio=renderer.baseline_ratio,
                    term_font_path=font_path, cell_height_pct=cell_pct,
                    renderer=renderer,
                )
            except ValueError as exc:
                print(f"{red}{exc}{rst}")
                return
            if png is None:
                print(f"{dim}nothing rendered yet{rst}")
                return
            dest = Path(line.split(None, 1)[1]).expanduser()
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(png)
            print(f"{grn}saved {dest}{rst}")
            return
        ok, msg = copy_scene_to_clipboard(
            st.last_scene, tm, theme, fg=renderer.fg, bg_hex=bg_hex, card=is_card or st.card,
            baseline_ratio=renderer.baseline_ratio,
            term_font_path=font_path, cell_height_pct=cell_pct,
            renderer=renderer,
        )
        print(f"{grn if ok else red}{msg.lower()}{rst}")
        return

    if st.last_spec is None:
        print(f"{dim}nothing rendered yet{rst}")
        return
    eff_w = 1.0 if (is_diagram_expr(st.last_spec.expr, st.last_spec.is_env) and renderer.weight_arg is None) else renderer.weight
    exp_path, err = renderer.render_export(
        st.last_spec.expr,
        display=st.last_spec.display,
        is_env=st.last_spec.is_env,
        dpi=EXPORT_DPI,
        fg=st.last_spec.fg,
        bg=bg_hex,
        card=is_card,
        weight=eff_w,
    )
    if exp_path is None:
        print(f"{red}{err or 'export failed'}{rst}")
        return
    png = exp_path.read_bytes()
    if line.startswith(":save "):
        dest = Path(line.split(None, 1)[1]).expanduser()
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(png)
        print(f"{grn}saved {dest}{rst}")
        return
    if copy_png_to_clipboard(png):
        print(f"{grn}copied PNG to clipboard{rst}")
    else:
        print(f"{red}copy failed{rst}")


def _handle_ai_command(
    arg: str,
    st: _ReplState,
    colors: tuple[str, str, str, str],
) -> None:
    dim, red, grn, rst = colors
    if not arg:
        if st.ai_mode:
            st.ai_mode = False
            print(f"{dim}ai: off (LaTeX mode){rst}")
        else:
            session, err = _ensure_ai_session(st)
            if err or session is None:
                print(f"{red}{err}{rst}")
                return
            st.ai_mode = True
            print(
                f"{grn}ai: on{rst} {dim}({session.spec.raw_command}) · "
                f":ai off · :ai tool CMD · :ai new · :ai continue · :ai raw · :ai help{rst}"
            )
        return

    parts = arg.split(None, 1)
    sub = parts[0].lower()
    rest = parts[1].strip() if len(parts) > 1 else ""

    if sub == "on":
        session, err = _ensure_ai_session(st)
        if err or session is None:
            print(f"{red}{err}{rst}")
            return
        st.ai_mode = True
        print(f"{grn}ai: on{rst} {dim}({session.spec.raw_command}){rst}")
    elif sub == "off":
        st.ai_mode = False
        print(f"{dim}ai: off (LaTeX mode){rst}")
    elif sub in ("new", "reset"):
        if st.ai_session is not None:
            st.ai_session.reset()
        st.ai_continue = False
        st.ai_resume = None
        print(f"{dim}ai: started new conversation{rst}")
    elif sub in ("continue", "-c"):
        session, err = _ensure_ai_session(st)
        if err or session is None:
            print(f"{red}{err}{rst}")
            return
        session.set_continue()
        st.ai_continue = True
        st.ai_resume = None
        print(f"{dim}ai: next prompt will continue most recent {session.spec.display_name} conversation{rst}")
    elif sub == "resume":
        if not rest:
            print(f"{red}usage: :ai resume <conversation_id>{rst}")
            return
        session, err = _ensure_ai_session(st)
        if err or session is None:
            print(f"{red}{err}{rst}")
            return
        session.set_session_id(rest)
        st.ai_resume = rest
        st.ai_continue = False
        print(f"{dim}ai: next prompt will resume {rest}{rst}")
    elif sub == "tools":
        avail = detect_available_tools()
        active = st.ai_session.spec.display_name if st.ai_session else None
        if not avail:
            print(f"{dim}no known CLI agents on PATH ({', '.join(KNOWN_AI_TOOLS)}); set custom via :ai tool CMD{rst}")
            return
        labels = [f"{name}*" if name == active else name for name in avail]
        print(f"{dim}available AI tools: {', '.join(labels)} (override with :ai tool CMD){rst}")
    elif sub in ("tool", "use", "set"):
        if not rest:
            session, err = _ensure_ai_session(st)
            if err or session is None:
                print(f"{red}{err}{rst}")
                return
            avail = detect_available_tools()
            extra = f" · available: {', '.join(avail)}" if avail else ""
            print(f"{dim}ai tool: {session.spec.raw_command}{extra}{rst}")
            return
        spec, err = parse_ai_tool(rest)
        if err or spec is None:
            print(f"{red}{err}{rst}")
            return
        st.ai_cmd = rest
        st.ai_continue = False
        st.ai_resume = None
        if st.ai_session is None:
            st.ai_session = AiSession(spec)
        else:
            st.ai_session.set_tool(spec)
        print(f"{dim}ai tool: {spec.raw_command} (new conversation){rst}")
    elif sub == "status":
        state_lbl = "on" if st.ai_mode else "off"
        if st.ai_session is None:
            spec, err = parse_ai_tool(st.ai_cmd)
            tool_lbl = spec.raw_command if spec else f"unavailable ({err})"
            print(f"{dim}ai: {state_lbl} · tool: {tool_lbl} · session: not started{rst}")
        else:
            sess = st.ai_session
            sid = sess.session_id or ("continue" if sess.continue_last else "new")
            print(f"{dim}ai: {state_lbl} · tool: {sess.spec.raw_command} · session: {sid} · turns: {sess.turns}{rst}")
    elif sub == "raw":
        if st.last_ai_raw:
            print(st.last_ai_raw.rstrip("\n"))
        else:
            print(f"{dim}no AI response yet{rst}")
    elif sub == "help":
        print(
            f"{dim}:ai (toggle) | :ai on/off | :ai tool CMD | :ai tools | :ai new | "
            f":ai continue | :ai resume ID | :ai status | :ai raw | :ask QUESTION{rst}"
        )
    elif sub in KNOWN_AI_TOOLS and not rest:
        spec, err = parse_ai_tool(sub)
        if err or spec is None:
            print(f"{red}{err}{rst}")
            return
        st.ai_cmd = sub
        st.ai_continue = False
        st.ai_resume = None
        if st.ai_session is None:
            st.ai_session = AiSession(spec)
        else:
            st.ai_session.set_tool(spec)
        st.ai_mode = True
        print(f"{grn}ai: on{rst} {dim}({spec.raw_command}){rst}")
    else:
        print(
            f"{red}unknown :ai command {arg!r}{rst}\n"
            f"{dim}usage: :ai [on|off|tool CMD|tools|new|continue|resume ID|status|raw|help] (or :ask QUESTION){rst}"
        )


def _handle_command(
    line: str,
    st: _ReplState,
    renderer: RemoteRenderer,
    theme: dict[str, str],
    bg_hex: str | None,
    force_kitty: bool,
    colors: tuple[str, str, str, str],
) -> tuple[str, str] | None:
    """Handle REPL `:` commands. Returns ('quit'|'handled'|'ask', payload), or None."""
    dim, red, grn, rst = colors
    if line in (":q", ":quit", ":exit"):
        return ("quit", "")
    if line == ":clear":
        sys.stdout.write("\x1b[2J\x1b[H")
        sys.stdout.flush()
    elif line == ":d":
        st.display_mode = True
        print(f"{dim}mode: display{rst}")
    elif line == ":i":
        st.display_mode = False
        print(f"{dim}mode: inline{rst}")
    elif line == ":ai" or line.startswith(":ai "):
        _handle_ai_command(line[3:].strip(), st, colors)
    elif line == ":ask":
        print(f"{red}usage: :ask <question>{rst}")
    elif line.startswith(":ask "):
        q = line[5:].strip()
        if not q:
            print(f"{red}usage: :ask <question>{rst}")
        else:
            return ("ask", q)
    elif line.startswith(":scale "):
        try:
            st.scale = max(0.3, min(4.0, float(line.split(None, 1)[1])))
            print(f"{dim}scale: {st.scale}{rst}")
        except ValueError:
            print(f"{red}invalid scale{rst}")
    elif line.startswith(":fg "):
        try:
            renderer.fg = normalize_hex(line.split(None, 1)[1])
            print(f"{dim}fg: {renderer.fg}{rst}")
        except ValueError as exc:
            print(f"{red}{exc}{rst}")
    elif line in (":copy", ":card") or line.startswith(":save "):
        _export_last(line, st, renderer, theme, bg_hex, force_kitty, dim, red, grn, rst)
    elif line.startswith(":save-note ") or line.startswith(":append "):
        is_append = line.startswith(":append ")
        target_str = line.split(None, 1)[1].strip()
        if not st.last_ai_raw:
            print(f"{red}no AI response to save yet{rst}")
        elif not target_str:
            print(f"{red}usage: {':append' if is_append else ':save-note'} FILE{rst}")
        else:
            out_p = Path(target_str).expanduser()
            try:
                out_p.parent.mkdir(parents=True, exist_ok=True)
                content = st.last_ai_raw.rstrip("\n") + "\n"
                if is_append and out_p.is_file() and out_p.stat().st_size > 0:
                    with out_p.open("a", encoding="utf-8") as fh:
                        fh.write("\n---\n\n" + content)
                    print(f"{grn}appended note to {out_p}{rst}")
                else:
                    out_p.write_text(content, encoding="utf-8")
                    print(f"{grn}saved note to {out_p}{rst}")
            except OSError as exc:
                print(f"{red}failed to write {out_p}: {exc}{rst}")
    elif line == ":quiz" or line.startswith(":quiz ") or line == ":cards" or line.startswith(":cards "):
        parts = line.split(None, 1)
        is_cards = parts[0] == ":cards"
        src_arg = parts[1].strip() if len(parts) > 1 else ""
        note_body = ""
        if src_arg:
            np = Path(src_arg).expanduser()
            if not np.is_file():
                print(f"{red}file not found: {np}{rst}")
                return ("handled", "")
            note_body = np.read_text(encoding="utf-8", errors="replace")
        elif st.last_ai_raw:
            note_body = st.last_ai_raw
        else:
            print(f"{red}usage: {parts[0]} FILE (or ask an AI question first){rst}")
            return ("handled", "")
        fmt_hint = "Typst ($...$ / $ ... $)" if renderer.typst_mode else "LaTeX ($...$ / $$...$$)"
        if is_cards:
            prompt_q = (
                f"Extract 5–8 concise study flashcards from the notes below using {fmt_hint} math.\n"
                f"Format each as `### Card N` with **Q:** and **A:** lines.\n\n{note_body}"
            )
        else:
            prompt_q = (
                f"Create a 5-question self-quiz (with short answers at the end) from the notes below using {fmt_hint} math.\n\n{note_body}"
            )
        return ("ask", prompt_q)
    elif line == ":autocopy":
        st.auto_copy = not st.auto_copy
        print(f"{dim}auto-copy: {'on' if st.auto_copy else 'off'}{rst}")
    elif line == ":help":
        print(
            f"{dim}:ai toggle AI | :ask Q | :quiz [FILE] | :cards [FILE] | :save-note FILE | "
            f":append FILE | :d display | :i inline | :autocopy | :scale N | :fg #hex | :copy | :card | :save FILE | :clear | :q{rst}"
        )
    else:
        return None
    return ("handled", "")


def _run_ai_turn(
    question: str,
    st: _ReplState,
    renderer: RemoteRenderer,
    theme: dict[str, str],
    bg_hex: str | None,
    indent: int,
    center: bool,
    width: int | None,
    force_kitty: bool,
    colors: tuple[str, str, str, str],
) -> None:
    dim, red, grn, rst = colors
    session, err = _ensure_ai_session(st)
    if err or session is None:
        print(f"{red}{err}{rst}")
        return
    if renderer.typst_mode:
        from ltx_cli.ai import LTX_TYPST_AI_SYSTEM_INSTRUCTIONS

        session.system_instructions = LTX_TYPST_AI_SYSTEM_INSTRUCTIONS

    reply = session.ask(question, persistent=True, theme=theme)
    if reply.canceled:
        print(f"{dim}canceled{rst}")
        return
    if reply.error:
        print(f"{red}{reply.error}{rst}")
        if not reply.text.strip():
            return
    if not reply.text.strip():
        print(f"{dim}(empty response){rst}")
        return

    st.last_ai_raw = reply.text
    tm = get_term_metrics(force_kitty)
    inline_dpi = max(72, min(600, round(renderer.inline_dpi_factor * tm.ch * st.scale)))
    display_dpi = max(96, min(600, round(renderer.display_dpi_factor * tm.ch * st.scale)))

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
        collect_scene=True,
        theme=theme,
    )
    st.last_spec = None
    st.last_scene = scene

    sys.stdout.write(rendered)
    if rendered and not rendered.endswith("\n"):
        sys.stdout.write("\n")
    sys.stdout.flush()

    if st.auto_copy and scene is not None:
        font_path, cell_pct = _term_font_args(renderer)
        ok, msg = copy_scene_to_clipboard(
            scene, tm, theme, fg=renderer.fg, bg_hex=bg_hex, card=st.card,
            baseline_ratio=renderer.baseline_ratio,
            term_font_path=font_path, cell_height_pct=cell_pct,
            renderer=renderer,
        )
        print(f"{grn if ok else red}{msg.lower()}{rst}")


def _build_prompt(st: _ReplState, acc: str, ai_col: str, dim: str, rst: str) -> str:
    if st.ai_mode:
        tool_label = st.ai_session.spec.display_name if st.ai_session else "ai"
        return f"\x01{acc}\x02ltx\x01{rst}\x02 \x01{ai_col}\x02[ai:{tool_label}]\x01{rst}\x02 \x01{dim}\x02❯\x01{rst}\x02 "
    return f"\x01{acc}\x02ltx\x01{rst}\x02 \x01{dim}\x02❯\x01{rst}\x02 "


def run_repl(
    renderer: RemoteRenderer,
    theme: dict[str, str],
    scale: float,
    bg_hex: str | None,
    indent: int,
    center: bool,
    force_kitty: bool,
    *,
    auto_copy: bool = False,
    card: bool = False,
    width: int | None = None,
    ai_mode: bool = False,
    ai_cmd: str | None = None,
    ai_continue: bool = False,
    ai_resume: str | None = None,
) -> int:
    acc = ansi_fg(theme["ACCENT"])
    ai_col = ansi_fg(_AI_BADGE_HEX)
    dim = ansi_fg(theme["FG_DARK"])
    red = ansi_fg("#e68183")
    grn = ansi_fg("#8ec07c")
    rst = "\x1b[0m"
    colors = (dim, red, grn, rst)

    st = _ReplState(
        scale=scale,
        auto_copy=auto_copy,
        card=card,
        ai_mode=ai_mode,
        ai_cmd=ai_cmd,
        ai_continue=ai_continue,
        ai_resume=ai_resume,
    )

    if st.ai_mode:
        session, err = _ensure_ai_session(st)
        if err or session is None:
            sys.stderr.write(f"ltx: {err}\n")
            return 2
        print(
            f"{acc}ltx{rst} {ai_col}[ai:{session.spec.display_name}]{rst} "
            f"{dim}Ask AI · :ai off · :ai tool CMD · :ai new · :ai raw · :copy · :clear · :q{rst}"
        )
    else:
        print(
            f"{acc}ltx{rst} {dim}interactive LaTeX · :ai ask AI · :d display · :i inline · "
            f":autocopy · :copy · :scale N · :fg #hex · :clear · :q{rst}"
        )

    try:
        with readline_history(HISTORY_FILE):
            while True:
                prompt = _build_prompt(st, acc, ai_col, dim, rst)
                try:
                    line = input(prompt).strip()
                except EOFError:
                    print()
                    break
                except KeyboardInterrupt:
                    print()
                    continue
                if not line:
                    continue

                cmd_res = _handle_command(line, st, renderer, theme, bg_hex, force_kitty, colors)
                if cmd_res is not None:
                    action, payload = cmd_res
                    if action == "quit":
                        break
                    if action == "handled":
                        continue
                    if action == "ask":
                        _run_ai_turn(
                            payload, st, renderer, theme, bg_hex, indent, center, width, force_kitty, colors,
                        )
                        continue

                if st.ai_mode:
                    _run_ai_turn(
                        line, st, renderer, theme, bg_hex, indent, center, width, force_kitty, colors,
                    )
                    continue

                tm = get_term_metrics(force_kitty)
                inline_dpi = max(72, min(600, round(renderer.inline_dpi_factor * tm.ch * st.scale)))
                display_dpi = max(96, min(600, round(renderer.display_dpi_factor * tm.ch * st.scale)))

                # Direct local PNG/image path in REPL
                direct_img = resolve_image_path(line)
                if direct_img is not None:
                    ig = load_image_glyph(direct_img)
                    if ig is not None:
                        scene = DocumentScene(items=[
                            DisplayRow(glyph=ig, weight=1.0, bg_hex=bg_hex, indent=indent, center=center, raw_text=line)
                        ])
                        st.last_spec = None
                        st.last_scene = scene
                        if not tm.is_kitty:
                            print(str(direct_img))
                        else:
                            png, ic, ir = layout_display_glyph(
                                ig, tm, bg_hex=bg_hex, indent=0 if center else indent, weight=1.0,
                            )
                            pad_cols = max(0, (tm.cols - ic) // 2) if center else indent
                            sys.stdout.write(f"{kitty_image_seq(png, ic, ir, pad_cols=pad_cols)}\n")
                            sys.stdout.flush()
                        if st.auto_copy:
                            _export_last(":card" if st.card else ":copy", st, renderer, theme, bg_hex, force_kitty, dim, red, grn, rst)
                        continue

                if renderer.typst_mode:
                    from ltx_cli.typst import scan_typst_math

                    spans = scan_typst_math(line)
                else:
                    spans = scan_math(line)
                img_spans = scan_images(line, exclude_ranges=[(s.start, s.end) for s in spans])
                if img_spans or (spans and not (len(spans) == 1 and spans[0].start == 0 and spans[0].end == len(line))):
                    scene = DocumentScene()
                    rendered, _, errs = render_text_chunk(
                        line + "\n", renderer, tm, inline_dpi, display_dpi, bg_hex, indent, center, True,
                        collector=scene.items,
                    )
                    st.last_spec = None
                    st.last_scene = scene
                    sys.stdout.write(rendered)
                    sys.stdout.flush()
                    for e in errs:
                        print(f"{red}{e}{rst}")
                    if st.auto_copy:
                        font_path, cell_pct = _term_font_args(renderer)
                        ok, msg = copy_scene_to_clipboard(
                            scene, tm, theme, fg=renderer.fg, bg_hex=bg_hex, card=st.card,
                            baseline_ratio=renderer.baseline_ratio,
                            term_font_path=font_path, cell_height_pct=cell_pct,
                            renderer=renderer,
                        )
                        print(f"{grn if ok else red}{msg.lower()}{rst}")
                    continue

                if renderer.typst_mode:
                    from ltx_cli.typst import (
                        TypstSpec,
                        render_typst_batch,
                        strip_outer_typst_delims,
                        typst_spec_key,
                    )

                    inner, forced_disp = strip_outer_typst_delims(line)
                    disp = st.display_mode if forced_disp is None else forced_disp
                    tspec = TypstSpec(
                        expr=inner,
                        display=disp,
                        dpi=display_dpi if disp else inline_dpi,
                        fg=renderer.fg,
                        is_snippet=False,
                    )
                    tkey = typst_spec_key(tspec)
                    tg, te = render_typst_batch([tspec], no_cache=renderer.no_cache, theme=theme)
                    tlist = tg.get(tkey)
                    if not tlist:
                        print(f"{red}{te.get(tkey, 'typst render failed')}{rst}")
                        continue
                    glyph = tlist[0]
                    st.last_spec = None
                    st.last_scene = DocumentScene(items=[
                        DisplayRow(glyph=glyph, weight=renderer.weight, bg_hex=bg_hex, indent=indent, center=center, raw_text=inner)
                    ])
                    if not tm.is_kitty:
                        print(inner)
                    elif disp:
                        png, ic, ir = layout_display_glyph(glyph, tm, bg_hex=bg_hex, indent=0 if center else indent, weight=renderer.weight)
                        pad_cols = max(0, (tm.cols - ic) // 2) if center else indent
                        sys.stdout.write(f"{kitty_image_seq(png, ic, ir, pad_cols=pad_cols)}\n")
                        sys.stdout.flush()
                    else:
                        png, ic, ir, _ = layout_inline_glyph(
                            glyph, tm, bg_hex=bg_hex, baseline_ratio=renderer.baseline_ratio, weight=renderer.weight,
                        )
                        pad_cols = max(0, (tm.cols - ic) // 2) if center else 0
                        sys.stdout.write(f"{kitty_image_seq(png, ic, ir, pad_cols=pad_cols)}\n")
                        sys.stdout.flush()
                    if st.auto_copy:
                        _export_last(":card" if st.card else ":copy", st, renderer, theme, bg_hex, force_kitty, dim, red, grn, rst)
                    continue

                inner, forced_disp, is_env = strip_outer_delims(line)
                if is_diagram_expr(inner, is_env):
                    d_glyphs, derr = renderer.render_tikz(inner, dpi=display_dpi, bg=bg_hex, card=False)
                    if derr or not d_glyphs:
                        print(f"{red}{derr or 'render failed'}{rst}")
                        continue
                    scene = DocumentScene(items=[
                        DisplayRow(
                            glyph=gl, weight=1.0, bg_hex=bg_hex, indent=indent, center=center,
                            raw_text=inner, tikz_code=inner, tikz_dpi=display_dpi, tikz_page=pg_idx,
                        )
                        for pg_idx, gl in enumerate(d_glyphs)
                    ])
                    st.last_spec = None
                    st.last_scene = scene
                    if not tm.is_kitty:
                        print(inner)
                    else:
                        for gl in d_glyphs:
                            png, ic, ir = layout_display_glyph(gl, tm, bg_hex=bg_hex, indent=0 if center else indent, weight=1.0)
                            pad_cols = max(0, (tm.cols - ic) // 2) if center else indent
                            sys.stdout.write(f"{kitty_image_seq(png, ic, ir, pad_cols=pad_cols)}\n")
                        sys.stdout.flush()
                    if st.auto_copy:
                        _export_last(":card" if st.card else ":copy", st, renderer, theme, bg_hex, force_kitty, dim, red, grn, rst)
                    continue

                disp = st.display_mode if forced_disp is None else forced_disp
                spec = RenderSpec(inner, disp or is_env, is_env, display_dpi if (disp or is_env) else inline_dpi, renderer.fg, renderer.preamble_hash)
                g, e = renderer.render_batch([spec])
                key = spec_key(spec)
                glyph = g.get(key)
                if glyph is None:
                    print(f"{red}{e.get(key, 'render failed')}{rst}")
                    continue
                st.last_spec = spec
                st.last_scene = None
                if not tm.is_kitty:
                    print(inner)
                else:
                    eff_w = 1.0 if is_diagram_expr(inner, is_env) else renderer.weight
                    if disp or is_env:
                        png, ic, ir = layout_display_glyph(glyph, tm, bg_hex=bg_hex, indent=0 if center else indent, weight=eff_w)
                        pad_cols = max(0, (tm.cols - ic) // 2) if center else indent
                        sys.stdout.write(f"{kitty_image_seq(png, ic, ir, pad_cols=pad_cols)}\n")
                    else:
                        png, ic, ir, _ = layout_inline_glyph(
                            glyph, tm, bg_hex=bg_hex, baseline_ratio=renderer.baseline_ratio, weight=eff_w,
                        )
                        pad_cols = max(0, (tm.cols - ic) // 2) if center else 0
                        sys.stdout.write(f"{kitty_image_seq(png, ic, ir, pad_cols=pad_cols)}\n")
                    sys.stdout.flush()

                if st.auto_copy:
                    _export_last(":card" if st.card else ":copy", st, renderer, theme, bg_hex, force_kitty, dim, red, grn, rst)
    finally:
        if st.ai_session is not None:
            st.ai_session.close()
    return 0
