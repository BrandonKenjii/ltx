"""CLI AI agent runner and multi-turn session manager for `ltx` Ask AI mode."""

from __future__ import annotations

import atexit
import json
import os
import queue
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ltx_cli.theme import ansi_fg

KNOWN_AI_TOOLS: tuple[str, ...] = ("agy", "claude", "gemini", "codex", "opencode")
_SPINNER_FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")

LTX_AI_SYSTEM_INSTRUCTIONS: str = (
    "You are responding inside `ltx` Ask AI mode, a Kitty terminal chat renderer that "
    "natively renders Markdown, LaTeX math, and TikZ diagrams inline in the chat.\n"
    "- Format prose using clean Markdown (headings, bold/italic, bullet/numbered lists, "
    "tables, blockquotes, and fenced code blocks).\n"
    "- Format math using standard LaTeX (`$...$` for inline math, `$$...$$` or standard "
    "math environments like `align*` for display math).\n"
    "- NEVER create HTML, CSS, SVG, or Canvas files and render/screenshot them to PNG "
    "(no headless browser, Chromium/Chrome, Playwright, Puppeteer, wkhtmltoimage, "
    "WeasyPrint, Selenium, or HTML-to-PNG scripts), and NEVER use Python/matplotlib/"
    "Pillow/Graphviz/Mermaid scripts to generate diagram PNGs.\n"
    "- For ALL diagrams, figures, plots, flowcharts, architecture diagrams, graphs, "
    "trees, commutative diagrams, geometric figures, and circuits, use TikZ "
    "(`tikzpicture`, `tikzcd`, `pgfplots`/`axis`, `circuitikz`, or `forest`).\n"
    "- Embed TikZ directly in your Markdown response inside a fenced ```tikz block "
    "(you may include `\\usetikzlibrary{...}`, `\\tikzset{...}`, `\\definecolor{...}`, "
    "or `\\usepackage{pgfplots}` inside the same block; theme colors `ltxfg`, `ltxbg`, "
    "`ltxaccent`, `ltxdim`, `ltxborder` are available and dark-theme adaptation is "
    "automatic). `ltx` compiles and renders ```tikz blocks inline using its internal "
    "`tikz` tool.\n"
    "- If you need to test-compile or export a diagram or equation to a file, use ONLY "
    "the internal `tikz` CLI (e.g. `tikz -o /tmp/diagram.png ...`) or `ltx-render` — "
    "never HTML/browser/screenshot tools. Avoid embedding both a ```tikz block and an "
    "exported PNG of the same diagram so it is not shown twice."
)

LTX_TYPST_AI_SYSTEM_INSTRUCTIONS: str = (
    "You are responding inside `ltx --typst` Ask AI mode, a Kitty terminal chat renderer that "
    "natively renders Markdown, Typst math, and Typst snippets/diagrams inline in the chat.\n"
    "- Format prose using clean Markdown.\n"
    "- Format math using Typst math syntax (`$...$` without outer spaces for inline math, "
    "`$ ... $` with spaces inside both delimiters for display math).\n"
    "- Embed Typst figures/diagrams inside fenced ```typst blocks (theme colors `ltxfg`, "
    "`ltxbg`, `ltxaccent`, `ltxdim`, `ltxborder` are predefined)."
)

_CLAUDE_SYS_PROMPT_FLAGS: tuple[str, ...] = (
    "--system-prompt",
    "--system-prompt-file",
    "--append-system-prompt",
    "--append-system-prompt-file",
)


@dataclass(frozen=True)
class AiToolSpec:
    kind: str                       # "agy" | "claude" | "gemini" | "codex" | "opencode" | "custom"
    executable: str                 # resolved path to executable
    display_name: str               # short label shown in prompt & spinner
    extra_args: tuple[str, ...] = ()
    template: tuple[str, ...] = ()  # full argv template when kind == "custom"

    @property
    def raw_command(self) -> str:
        if self.kind == "custom":
            return shlex.join(self.template)
        return shlex.join([self.display_name, *self.extra_args])


@dataclass(frozen=True)
class AiReply:
    text: str
    error: str | None = None
    canceled: bool = False
    session_id: str | None = None
    duration_seconds: float = 0.0
    tool_name: str = ""


def _is_exec_file(p: Path) -> bool:
    return p.is_file() and os.access(p, os.X_OK)


def _resolve_exe(token: str) -> str | None:
    if "/" in token or token.startswith("~"):
        p = Path(token).expanduser()
        return str(p) if _is_exec_file(p) else None
    found = shutil.which(token)
    return found


def detect_available_tools() -> list[str]:
    """Return installed known CLI AI agent tools in priority order."""
    return [name for name in KNOWN_AI_TOOLS if shutil.which(name)]


def detect_default_tool_cmd() -> str | None:
    """Pick the default CLI agent tool from LTX_AI_CMD, active agent env, or PATH."""
    override = os.environ.get("LTX_AI_CMD", "").strip()
    if override:
        return override

    # Detect whichever CLI agent environment is currently active
    agy_exe = os.environ.get("ANTIGRAVITY_AGENTAPI_EXE", "").strip()
    if agy_exe and _is_exec_file(Path(agy_exe)):
        return "agy" if shutil.which("agy") else agy_exe
    if os.environ.get("ANTIGRAVITY_APP_DATA_DIR") and shutil.which("agy"):
        return "agy"
    if (os.environ.get("CLAUDECODE") or os.environ.get("CLAUDE_CODE_ENTRYPOINT")) and shutil.which("claude"):
        return "claude"
    if os.environ.get("GEMINI_CLI") and shutil.which("gemini"):
        return "gemini"
    if (
        os.environ.get("CODEX_SANDBOX")
        or os.environ.get("CODEX_CI")
        or os.environ.get("CODEX_THREAD_ID")
    ) and shutil.which("codex"):
        return "codex"
    if os.environ.get("OPENCODE") and shutil.which("opencode"):
        return "opencode"

    for name in KNOWN_AI_TOOLS:
        if shutil.which(name):
            return name
    return None


def parse_ai_tool(cmd: str | None = None) -> tuple[AiToolSpec | None, str | None]:
    """Parse a CLI agent name or command string into an `AiToolSpec`."""
    raw = (cmd or "").strip() or detect_default_tool_cmd()
    if not raw:
        return None, (
            "no CLI AI agent found on PATH (checked: "
            + ", ".join(KNOWN_AI_TOOLS)
            + "); pass --ai-cmd CMD, set LTX_AI_CMD, or run :ai tool CMD"
        )

    try:
        tokens = shlex.split(raw)
    except ValueError as exc:
        return None, f"invalid AI command {raw!r}: {exc}"
    if not tokens:
        return None, "empty AI command"

    exe = _resolve_exe(tokens[0])
    if exe is None:
        return None, f"AI CLI executable not found: {tokens[0]!r}"

    base = Path(tokens[0]).name
    base_lower = base.lower()
    if base_lower.endswith(".exe"):
        base_lower = base_lower[:-4]
    has_placeholder = any("{prompt}" in tok for tok in tokens[1:])

    if base_lower in KNOWN_AI_TOOLS and not has_placeholder:
        return AiToolSpec(
            kind=base_lower,
            executable=exe,
            display_name=base_lower,
            extra_args=tuple(tokens[1:]),
        ), None

    return AiToolSpec(
        kind="custom",
        executable=exe,
        display_name=base,
        template=(exe, *tokens[1:]),
    ), None


def _has_flag(args: tuple[str, ...], *flags: str) -> bool:
    for arg in args:
        for flag in flags:
            if arg == flag or arg.startswith(f"{flag}="):
                return True
    return False


def _stop_process(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.send_signal(signal.SIGINT)
        proc.wait(timeout=0.5)
        return
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        proc.terminate()
        proc.wait(timeout=0.5)
        return
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        proc.kill()
        proc.wait(timeout=0.5)
    except (OSError, subprocess.TimeoutExpired):
        pass


class _ProcStream:
    """Non-blocking line queue over a subprocess's stdout with background stderr draining."""

    def __init__(self, proc: subprocess.Popen[bytes]) -> None:
        self.proc = proc
        self.queue: queue.Queue[tuple[str, str | None]] = queue.Queue()
        self.stderr_lines: list[str] = []
        self._stderr_lock = threading.Lock()
        self._out_thread = threading.Thread(target=self._read_stdout, name="ltx-ai-stdout", daemon=True)
        self._err_thread = threading.Thread(target=self._read_stderr, name="ltx-ai-stderr", daemon=True)
        self._out_thread.start()
        self._err_thread.start()

    def _read_stdout(self) -> None:
        assert self.proc.stdout is not None
        try:
            for raw_line in self.proc.stdout:
                self.queue.put(("line", raw_line.decode("utf-8", errors="replace")))
        except OSError:
            pass
        finally:
            self.queue.put(("eof", None))

    def _read_stderr(self) -> None:
        assert self.proc.stderr is not None
        try:
            for raw_line in self.proc.stderr:
                text = raw_line.decode("utf-8", errors="replace").strip()
                if text:
                    with self._stderr_lock:
                        self.stderr_lines.append(text)
                        if len(self.stderr_lines) > 40:
                            del self.stderr_lines[:-40]
        except OSError:
            pass

    def recent_stderr(self, limit: int = 6) -> str:
        with self._stderr_lock:
            return " | ".join(self.stderr_lines[-limit:]).strip()

    def clear_stderr(self) -> None:
        with self._stderr_lock:
            self.stderr_lines.clear()


class _StatusSpinner:
    """Lightweight single-line TTY spinner cleared cleanly before rendering output."""

    def __init__(self, label: str, theme: dict[str, str] | None = None, enabled: bool | None = None) -> None:
        self._label = label
        self._status = "thinking…"
        self._start = time.monotonic()
        self._frame = 0
        self._shown = False
        self._stream = sys.stderr
        self._enabled = self._stream.isatty() if enabled is None else enabled
        pal = theme or {}
        self._acc = ansi_fg(pal.get("ACCENT", "#8ec07c"))
        self._dim = ansi_fg(pal.get("FG_DARK", "#7d8b82"))
        self._rst = "\x1b[0m"

    def set_status(self, status: str) -> None:
        clean = status.strip()
        if clean:
            self._status = clean if clean.endswith("…") else f"{clean}…"

    def tick(self) -> None:
        if not self._enabled:
            return
        ch = _SPINNER_FRAMES[self._frame % len(_SPINNER_FRAMES)]
        self._frame += 1
        elapsed = time.monotonic() - self._start
        self._stream.write(
            f"\r\x1b[2K{self._acc}{ch}{self._rst} {self._dim}{self._label} · {self._status} ({elapsed:.1f}s){self._rst}"
        )
        self._stream.flush()
        self._shown = True

    def clear(self) -> None:
        if self._shown:
            self._stream.write("\r\x1b[2K")
            self._stream.flush()
            self._shown = False


def _extract_claude_text(content: Any) -> tuple[list[str], list[str]]:
    """Return (text_chunks, tool_names) from a Claude assistant message content payload."""
    texts: list[str] = []
    tools: list[str] = []
    if isinstance(content, str):
        if content:
            texts.append(content)
    elif isinstance(content, list):
        for block in content:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "text" and isinstance(block.get("text"), str):
                texts.append(block["text"])
            elif btype == "tool_use":
                name = block.get("name")
                if isinstance(name, str) and name:
                    tools.append(name)
    return texts, tools


def _extract_codex_text(item: dict[str, Any]) -> str:
    txt = item.get("text")
    if isinstance(txt, str) and txt:
        return txt
    content = item.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict):
                val = block.get("text") or block.get("content")
                if isinstance(val, str):
                    parts.append(val)
        return "".join(parts)
    return ""


class AiSession:
    """Manages multi-turn conversations across `agy` and other CLI agent tools."""

    def __init__(self, spec: AiToolSpec, *, include_instructions: bool | None = None) -> None:
        self.spec = spec
        self.session_id: str | None = None
        self.continue_last: bool = False
        self.turns: int = 0
        if include_instructions is None:
            disabled = os.environ.get("LTX_AI_NO_INSTRUCTIONS", "").strip().lower() in ("1", "true", "yes")
            self.include_instructions = not disabled
        else:
            self.include_instructions = include_instructions
        self._instructions_sent: bool = False
        self._agy_stream: _ProcStream | None = None
        self._closed = False
        weak_self = weakref.ref(self)
        atexit.register(_cleanup_session_ref, weak_self)

    def set_tool(self, spec: AiToolSpec) -> None:
        self._close_agy_proc()
        self.spec = spec
        self.session_id = None
        self.continue_last = False
        self.turns = 0
        self._instructions_sent = False
        self.system_instructions: str = LTX_AI_SYSTEM_INSTRUCTIONS

    def reset(self) -> None:
        """Start a fresh conversation."""
        self._close_agy_proc()
        self.session_id = None
        self.continue_last = False
        self.turns = 0
        self._instructions_sent = False
        self.system_instructions: str = LTX_AI_SYSTEM_INSTRUCTIONS

    def set_continue(self) -> None:
        """Continue the agent's most recent conversation on the next turn."""
        self._close_agy_proc()
        self.session_id = None
        self.continue_last = True
        self._instructions_sent = False
        self.system_instructions: str = LTX_AI_SYSTEM_INSTRUCTIONS

    def set_session_id(self, session_id: str) -> None:
        """Resume a specific conversation/session ID on the next turn."""
        self._close_agy_proc()
        self.session_id = session_id.strip() or None
        self.continue_last = False
        self._instructions_sent = False
        self.system_instructions: str = LTX_AI_SYSTEM_INSTRUCTIONS

    def _prepare_prompt(self, prompt: str) -> tuple[str, bool]:
        """Inject `ltx` AI mode instructions when needed. Returns (effective_prompt, injected)."""
        if not self.include_instructions:
            return prompt, False
        if prompt.lstrip().startswith("/"):
            return prompt, False
        # Claude receives instructions cleanly via `--append-system-prompt`.
        if self.spec.kind == "claude":
            return prompt, False
        # Custom commands are stateless across turns, so include instructions on every turn.
        if self.spec.kind != "custom" and self._instructions_sent:
            return prompt, False
        wrapped = (
            f"<ltx_ai_instructions>\n{self.system_instructions}\n</ltx_ai_instructions>\n\n"
            f"{prompt}"
        )
        return wrapped, True

    def _close_agy_proc(self) -> None:
        stream = self._agy_stream
        self._agy_stream = None
        if stream is None:
            return
        proc = stream.proc
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            _stop_process(proc)

    def close(self) -> None:
        self._closed = True
        self._close_agy_proc()

    def ask(
        self,
        prompt: str,
        *,
        persistent: bool = True,
        theme: dict[str, str] | None = None,
        show_spinner: bool | None = None,
        on_status: Callable[[str], None] | None = None,
    ) -> AiReply:
        spinner = _StatusSpinner(self.spec.display_name, theme=theme, enabled=show_spinner)

        def _notify(msg: str) -> None:
            spinner.set_status(msg)
            if on_status is not None:
                on_status(msg)

        t0 = time.monotonic()
        effective_prompt, injected = self._prepare_prompt(prompt)
        try:
            spinner.tick()
            kind = self.spec.kind
            if kind == "agy":
                reply = self._ask_agy(effective_prompt, persistent=persistent, spinner=spinner, notify=_notify)
            elif kind == "claude":
                reply = self._ask_claude(effective_prompt, spinner=spinner, notify=_notify)
            elif kind == "gemini":
                reply = self._ask_gemini(effective_prompt, spinner=spinner, notify=_notify)
            elif kind == "codex":
                reply = self._ask_codex(effective_prompt, spinner=spinner, notify=_notify)
            elif kind == "opencode":
                reply = self._ask_opencode(effective_prompt, spinner=spinner, notify=_notify)
            else:
                reply = self._ask_custom(effective_prompt, spinner=spinner)
        finally:
            spinner.clear()

        elapsed = time.monotonic() - t0
        if reply.session_id:
            self.session_id = reply.session_id
            self.continue_last = False
        if not reply.canceled and not reply.error:
            self.turns += 1
            if injected and self.spec.kind != "custom":
                self._instructions_sent = True
        return AiReply(
            text=reply.text,
            error=reply.error,
            canceled=reply.canceled,
            session_id=reply.session_id or self.session_id,
            duration_seconds=reply.duration_seconds or elapsed,
            tool_name=self.spec.display_name,
        )

    # ── agy (Antigravity CLI) ────────────────────────────────────────────────

    def _ask_agy(
        self,
        prompt: str,
        *,
        persistent: bool,
        spinner: _StatusSpinner,
        notify: Callable[[str], None],
    ) -> AiReply:
        # CLI slash commands (e.g. /model, /usage) are handled directly by `agy -p`
        # and are unsupported in `--input-format stream-json`.
        has_custom_fmt = _has_flag(self.spec.extra_args, "--output-format", "--input-format")
        if not persistent or prompt.lstrip().startswith("/") or has_custom_fmt:
            return self._ask_agy_oneshot(prompt, spinner=spinner, notify=notify)

        was_warm = self._agy_stream is not None and self._agy_stream.proc.poll() is None
        had_resume = bool(self.session_id or self.continue_last)
        reply = self._ask_agy_persistent(prompt, spinner=spinner, notify=notify)
        if reply.canceled:
            return reply
        # If a fresh persistent stream exited early without producing a result (e.g. older agy
        # or flag conflict with --conversation/--continue), fall back seamlessly to one-shot `-p`.
        err_l = (reply.error or "").lower()
        if reply.error and not reply.text and not was_warm and (
            had_resume or "stream-json" in err_l or "input-format" in err_l
        ):
            return self._ask_agy_oneshot(prompt, spinner=spinner, notify=notify)
        return reply

    def _ensure_agy_stream(self) -> _ProcStream:
        if self._agy_stream is not None and self._agy_stream.proc.poll() is None:
            return self._agy_stream
        self._close_agy_proc()
        cmd = [self.spec.executable, "--input-format", "stream-json", "--output-format", "stream-json"]
        if self.session_id:
            cmd.extend(["--conversation", self.session_id])
        elif self.continue_last:
            cmd.append("--continue")
        cmd.extend(self.spec.extra_args)
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self._agy_stream = _ProcStream(proc)
        return self._agy_stream

    def _ask_agy_persistent(
        self,
        prompt: str,
        *,
        spinner: _StatusSpinner,
        notify: Callable[[str], None],
    ) -> AiReply:
        try:
            stream = self._ensure_agy_stream()
        except OSError as exc:
            return AiReply(text="", error=f"failed to start {self.spec.display_name}: {exc}")

        stream.clear_stderr()
        payload = json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False) + "\n"
        try:
            assert stream.proc.stdin is not None
            stream.proc.stdin.write(payload.encode("utf-8"))
            stream.proc.stdin.flush()
        except OSError as exc:
            self._close_agy_proc()
            return AiReply(text="", error=f"failed writing to {self.spec.display_name}: {exc}")

        deltas: list[str] = []
        raw_lines: list[str] = []
        conv_id: str | None = self.session_id
        got_result = False
        final_text = ""
        err_msg: str | None = None
        duration = 0.0

        try:
            while True:
                try:
                    kind, line = stream.queue.get(timeout=0.08)
                except queue.Empty:
                    spinner.tick()
                    continue
                if kind == "eof":
                    break
                assert line is not None
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    ev = json.loads(stripped)
                except json.JSONDecodeError:
                    raw_lines.append(line)
                    continue
                if not isinstance(ev, dict):
                    continue

                ev_name = ev.get("event")
                cid = ev.get("conversation_id")
                if isinstance(cid, str) and cid:
                    conv_id = cid

                if ev_name == "step_update":
                    su = ev.get("step_update")
                    if isinstance(su, dict):
                        scid = su.get("conversation_id")
                        if isinstance(scid, str) and scid:
                            conv_id = scid
                        stype = su.get("step_type")
                        if stype == "tool":
                            tname = su.get("tool_name")
                            if isinstance(tname, str) and tname:
                                notify(tname)
                        elif stype == "agent_response":
                            td = su.get("text_delta")
                            if isinstance(td, str) and td:
                                deltas.append(td)
                                notify("responding")
                elif ev_name == "result":
                    got_result = True
                    res = ev.get("result")
                    if isinstance(res, dict):
                        rcid = res.get("conversation_id")
                        if isinstance(rcid, str) and rcid:
                            conv_id = rcid
                        if isinstance(res.get("duration_seconds"), (int, float)):
                            duration = float(res["duration_seconds"])
                        resp = res.get("response")
                        if isinstance(resp, str):
                            final_text = resp
                        status = str(res.get("status") or "SUCCESS").upper()
                        res_err = res.get("error")
                        if status != "SUCCESS" or res_err:
                            err_msg = str(res_err or f"agy exited with status {status}")
                    break
        except KeyboardInterrupt:
            _stop_process(stream.proc)
            self._agy_stream = None
            return AiReply(text="", canceled=True, session_id=conv_id)

        if not got_result:
            rc = stream.proc.poll()
            if rc is None:
                try:
                    rc = stream.proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    _stop_process(stream.proc)
                    rc = stream.proc.poll()
            self._agy_stream = None
            text = "".join(deltas) or "".join(raw_lines)
            if text.strip() and rc == 0:
                return AiReply(text=text, session_id=conv_id)
            detail = stream.recent_stderr()
            return AiReply(
                text=text,
                error=detail or f"{self.spec.display_name} exited unexpectedly (code {rc})",
                session_id=conv_id,
            )

        text = final_text or "".join(deltas)
        return AiReply(text=text, error=err_msg, session_id=conv_id, duration_seconds=duration)

    def _ask_agy_oneshot(
        self,
        prompt: str,
        *,
        spinner: _StatusSpinner,
        notify: Callable[[str], None],
    ) -> AiReply:
        is_slash = prompt.lstrip().startswith("/")
        has_fmt = _has_flag(self.spec.extra_args, "--output-format")
        cmd = [self.spec.executable, f"--print={prompt}"]
        if not has_fmt:
            cmd.extend(["--output-format", "text" if is_slash else "stream-json"])
        if self.session_id:
            cmd.extend(["--conversation", self.session_id])
        elif self.continue_last:
            cmd.append("--continue")
        cmd.extend(self.spec.extra_args)
        return self._run_oneshot_stream(cmd, parser="agy_text" if is_slash else "agy", spinner=spinner, notify=notify)

    # ── claude (Claude Code CLI) ─────────────────────────────────────────────

    def _ask_claude(
        self,
        prompt: str,
        *,
        spinner: _StatusSpinner,
        notify: Callable[[str], None],
    ) -> AiReply:
        cmd = [self.spec.executable, "-p"]
        if not _has_flag(self.spec.extra_args, "--output-format"):
            cmd.extend(["--output-format", "stream-json"])
            if not _has_flag(self.spec.extra_args, "--verbose"):
                cmd.append("--verbose")
        if self.include_instructions and not _has_flag(self.spec.extra_args, *_CLAUDE_SYS_PROMPT_FLAGS):
            cmd.extend(["--append-system-prompt", self.system_instructions])
        if self.session_id:
            cmd.extend(["--resume", self.session_id])
        elif self.continue_last:
            cmd.append("--continue")
        cmd.extend(self.spec.extra_args)
        cmd.extend(["--", prompt])
        return self._run_oneshot_stream(cmd, parser="claude", spinner=spinner, notify=notify)

    # ── gemini (Gemini CLI) ──────────────────────────────────────────────────

    def _ask_gemini(
        self,
        prompt: str,
        *,
        spinner: _StatusSpinner,
        notify: Callable[[str], None],
    ) -> AiReply:
        cmd = [self.spec.executable, f"--prompt={prompt}"]
        if not _has_flag(self.spec.extra_args, "-o", "--output-format"):
            cmd.extend(["--output-format", "stream-json"])
        if self.session_id:
            cmd.extend(["--resume", self.session_id])
        elif self.continue_last:
            cmd.extend(["--resume", "latest"])
        cmd.extend(self.spec.extra_args)
        return self._run_oneshot_stream(cmd, parser="gemini", spinner=spinner, notify=notify)

    # ── codex (Codex CLI) ────────────────────────────────────────────────────

    def _ask_codex(
        self,
        prompt: str,
        *,
        spinner: _StatusSpinner,
        notify: Callable[[str], None],
    ) -> AiReply:
        cmd = [self.spec.executable, "exec"]
        if self.session_id:
            cmd.extend(["resume", self.session_id])
        elif self.continue_last:
            cmd.extend(["resume", "--last"])
        if not _has_flag(self.spec.extra_args, "--json"):
            cmd.append("--json")
        cmd.extend(self.spec.extra_args)
        cmd.append(prompt)
        return self._run_oneshot_stream(cmd, parser="codex", spinner=spinner, notify=notify)

    # ── opencode (OpenCode CLI) ──────────────────────────────────────────────

    def _ask_opencode(
        self,
        prompt: str,
        *,
        spinner: _StatusSpinner,
        notify: Callable[[str], None],
    ) -> AiReply:
        cmd = [self.spec.executable, "run"]
        if not _has_flag(self.spec.extra_args, "--format"):
            cmd.extend(["--format", "json"])
        if self.session_id:
            cmd.extend(["--session", self.session_id])
        elif self.continue_last:
            cmd.append("--continue")
        cmd.extend(self.spec.extra_args)
        cmd.append(prompt)
        return self._run_oneshot_stream(cmd, parser="opencode", spinner=spinner, notify=notify)

    # ── custom CLI command ───────────────────────────────────────────────────

    def _ask_custom(self, prompt: str, *, spinner: _StatusSpinner) -> AiReply:
        has_placeholder = any("{prompt}" in tok for tok in self.spec.template)
        if has_placeholder:
            cmd = [tok.replace("{prompt}", prompt) for tok in self.spec.template]
            stdin_data: bytes | None = None
        else:
            cmd = list(self.spec.template)
            stdin_data = (prompt + "\n").encode("utf-8")
        return self._run_oneshot_stream(cmd, parser="text", spinner=spinner, notify=lambda _: None, stdin_data=stdin_data)

    # ── shared one-shot runner & JSONL event parser ──────────────────────────

    def _run_oneshot_stream(
        self,
        cmd: list[str],
        *,
        parser: str,
        spinner: _StatusSpinner,
        notify: Callable[[str], None],
        stdin_data: bytes | None = None,
    ) -> AiReply:
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE if stdin_data is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except OSError as exc:
            return AiReply(text="", error=f"failed to launch {self.spec.display_name}: {exc}")

        if stdin_data is not None:
            def _feed_stdin() -> None:
                try:
                    assert proc.stdin is not None
                    proc.stdin.write(stdin_data)
                    proc.stdin.close()
                except OSError:
                    pass

            threading.Thread(target=_feed_stdin, name="ltx-ai-stdin", daemon=True).start()

        stream = _ProcStream(proc)
        raw_lines: list[str] = []
        deltas: list[str] = []
        assistant_texts: list[str] = []
        final_text: str | None = None
        err_msg: str | None = None
        sid: str | None = self.session_id
        duration = 0.0
        saw_json = False

        try:
            while True:
                try:
                    kind, line = stream.queue.get(timeout=0.08)
                except queue.Empty:
                    spinner.tick()
                    continue
                if kind == "eof":
                    break
                assert line is not None
                raw_lines.append(line)
                if parser in ("text", "agy_text"):
                    continue
                stripped = line.strip()
                if not stripped or not stripped.startswith("{"):
                    continue
                try:
                    ev = json.loads(stripped)
                except json.JSONDecodeError:
                    continue
                if not isinstance(ev, dict):
                    continue
                saw_json = True

                if parser == "agy":
                    ev_name = ev.get("event")
                    if isinstance(ev.get("conversation_id"), str) and ev["conversation_id"]:
                        sid = ev["conversation_id"]
                    if ev_name == "step_update":
                        su = ev.get("step_update")
                        if isinstance(su, dict):
                            if isinstance(su.get("conversation_id"), str) and su["conversation_id"]:
                                sid = su["conversation_id"]
                            if su.get("step_type") == "tool" and isinstance(su.get("tool_name"), str):
                                notify(su["tool_name"])
                            elif su.get("step_type") == "agent_response" and isinstance(su.get("text_delta"), str):
                                deltas.append(su["text_delta"])
                                notify("responding")
                    elif ev_name == "result":
                        res = ev.get("result")
                        if isinstance(res, dict):
                            if isinstance(res.get("conversation_id"), str) and res["conversation_id"]:
                                sid = res["conversation_id"]
                            if isinstance(res.get("duration_seconds"), (int, float)):
                                duration = float(res["duration_seconds"])
                            if isinstance(res.get("response"), str):
                                final_text = res["response"]
                            status = str(res.get("status") or "SUCCESS").upper()
                            if status != "SUCCESS" or res.get("error"):
                                err_msg = str(res.get("error") or f"agy exited with status {status}")
                    elif "response" in ev:
                        # Single-object `--output-format json` fallback
                        if isinstance(ev.get("response"), str):
                            final_text = ev["response"]
                        if ev.get("error"):
                            err_msg = str(ev["error"])

                elif parser == "claude":
                    if isinstance(ev.get("session_id"), str) and ev["session_id"]:
                        sid = ev["session_id"]
                    etype = ev.get("type")
                    if etype == "assistant":
                        msg = ev.get("message")
                        if isinstance(msg, dict):
                            texts, tools = _extract_claude_text(msg.get("content"))
                            for t in tools:
                                notify(t)
                            if texts:
                                assistant_texts.append("".join(texts))
                                notify("responding")
                    elif etype == "result":
                        if isinstance(ev.get("duration_ms"), (int, float)):
                            duration = float(ev["duration_ms"]) / 1000.0
                        res_val = ev.get("result")
                        if ev.get("is_error"):
                            err_msg = (res_val if isinstance(res_val, str) and res_val else None) or str(
                                ev.get("error") or "claude returned an error"
                            )
                        elif isinstance(res_val, str):
                            final_text = res_val

                elif parser == "gemini":
                    if isinstance(ev.get("session_id"), str) and ev["session_id"]:
                        sid = ev["session_id"]
                    etype = ev.get("type")
                    if etype == "tool_use":
                        tname = ev.get("tool_name") or ev.get("name")
                        if isinstance(tname, str) and tname:
                            notify(tname)
                    elif etype == "message" and ev.get("role") == "assistant":
                        content = ev.get("content")
                        if isinstance(content, str) and content:
                            if ev.get("delta") is True:
                                deltas.append(content)
                            else:
                                assistant_texts.append(content)
                            notify("responding")
                    elif etype == "result":
                        if isinstance(ev.get("response"), str):
                            final_text = ev["response"]
                        if ev.get("error"):
                            err_msg = str(ev["error"])
                    elif "response" in ev:
                        if isinstance(ev.get("response"), str):
                            final_text = ev["response"]
                        if ev.get("error"):
                            err_msg = str(ev["error"])

                elif parser == "codex":
                    tid = ev.get("thread_id") or ev.get("session_id")
                    if isinstance(tid, str) and tid:
                        sid = tid
                    etype = str(ev.get("type") or "")
                    item = ev.get("item")
                    if isinstance(item, dict):
                        itype = str(item.get("type") or "")
                        if etype == "item.started" and itype and itype != "agent_message":
                            notify(itype)
                        elif etype == "item.completed" and itype in ("agent_message", "message"):
                            extracted = _extract_codex_text(item)
                            if extracted:
                                assistant_texts.append(extracted)
                                notify("responding")
                    elif isinstance(ev.get("response"), str):
                        final_text = ev["response"]

                elif parser == "opencode":
                    oc_sid = ev.get("sessionID") or ev.get("session_id")
                    if isinstance(oc_sid, str) and oc_sid:
                        sid = oc_sid
                    etype = ev.get("type")
                    part = ev.get("part") if isinstance(ev.get("part"), dict) else {}
                    if etype == "tool_use":
                        tname = part.get("tool") or ev.get("tool")
                        if isinstance(tname, str) and tname:
                            notify(tname)
                    elif etype == "text":
                        txt = part.get("text") if isinstance(part.get("text"), str) else ev.get("text")
                        if isinstance(txt, str) and txt:
                            deltas.append(txt)
                            notify("responding")
        except KeyboardInterrupt:
            _stop_process(proc)
            return AiReply(text="", canceled=True, session_id=sid)

        rc = proc.wait()
        if parser in ("text", "agy_text") or not saw_json:
            text = "".join(raw_lines)
        else:
            if final_text is not None:
                text = final_text
            elif deltas:
                text = "".join(deltas)
            elif assistant_texts:
                text = assistant_texts[-1]
            else:
                text = ""

        if err_msg is None and rc != 0 and not text.strip():
            detail = stream.recent_stderr()
            err_msg = detail or f"{self.spec.display_name} exited with code {rc}"
        return AiReply(text=text, error=err_msg, session_id=sid, duration_seconds=duration)


def _cleanup_session_ref(ref: weakref.ReferenceType[AiSession]) -> None:
    session = ref()
    if session is not None:
        session.close()
