# `ltx` Note-Taking Guide

A practical guide to using `ltx`, `texmd`, `texcat`, `tikz`, Typst mode, Ask AI study commands, and `ltx.nvim` for math and science notes.

Try the runnable demos right in this repository:
- [sample.md](sample.md) — Markdown + LaTeX + TikZ + Obsidian note features
- [sample.typ](sample.typ) — Typst note with `#let` macros, baseline-aligned inline math, and `@eq:` refs

---

## 1. Quick Start

| Goal | Command |
| --- | --- |
| Read a Markdown note | `ltx -m sample.md` (or `texmd sample.md`) |
| Read a Typst note (styled) | `ltx -m sample.typ` (or `texmd sample.typ`) |
| Open a long note in the resize-safe pager | `ltx -m --pager sample.md` |
| Live-reload while editing | `ltx -m --watch sample.md` (or `sample.typ`) |
| Filter math in-place (raw text preserved) | `ltx -f sample.typ` or `texcat sample.md` |
| Export a Typst note to printable PDF | `ltx -m -o sample.pdf sample.typ` |
| Render a single LaTeX expression | `ltx '\int_0^\infty e^{-x^2}\,dx = \frac{\sqrt{\pi}}{2}'` |
| Render a single Typst expression | `ltx --typst 'integral_0^oo e^(-x^2) dif x = sqrt(pi)/2'` |
| Export a rounded PNG card | `ltx --card -o eq.png 'E = mc^2'` (works with `--typst` too) |
| Copy rendered note/equation to clipboard | Add `-c` / `--copy` to any command above |

---

## 2. Reading & Reviewing Notes

### Rich Markdown Features (`texmd` / `ltx -m`)
- **YAML frontmatter:** Leading `--- ... ---` blocks with `title`, `course`, `subject`, `date`, `author`, `topic`, or `tags` render as a compact header instead of being swallowed by `glow`.
- **Obsidian-style callouts:** Blockquotes starting with `> [!KIND] Optional Title` render with an icon and bold title. Supported kinds include `NOTE`, `INFO`, `TIP`, `HINT`, `IMPORTANT`, `WARNING`, `CAUTION`, `DANGER`, `DEFINITION`, `THEOREM`, `LEMMA`, `PROPOSITION`, `COROLLARY`, `PROOF`, `EXAMPLE`, `QUESTION`, `SUMMARY`, `ABSTRACT`, and `TODO`.
- **Task checkboxes:** `- [ ]` renders as `☐` and `- [x]` / `- [X]` renders as `☑`.
- **Wikilinks:** `[[Page]]`, `[[Page#Heading]]`, and `[[Page|Display Text]]` render cleanly (untouched inside fenced code blocks and backtick spans).
- **Equation labels & cross-references:**
  - **LaTeX:** `\label{eq:name}` becomes `\tag{N}`; `\eqref{eq:name}` becomes `(N)`; `\ref{eq:name}` becomes `N`.
  - **Typst:** `$ ... $ <eq:name>` becomes numbered `(N)`; `@eq:name` becomes `(N)`.
- **Smart numeric math vs. currency:** Inline spans like `$1 = -1$`, `$2 + 2 = 4$`, `$1 < x < 2$`, `$1, 2$`, `$1, x, y$`, and `$1:2$` render normally while currency like `$5`, `$5 and $10`, `$5 and the $x$`, and `$1,000$` stay literal (in both `ltx` and `ltx.nvim`).

### Scrollable, Searchable, Resize-Safe Pager (`--pager`)
Use `--pager` for long lecture notes:

```sh
ltx -m --pager sample.md
ltx -m --pager sample.typ
ltx -f --pager notes.tex
```

The pager runs in the alternate screen using Kitty `U=1` placeholders and automatically re-renders on `SIGWINCH` when you resize your terminal.

| Key | Action |
| --- | --- |
| `j` / `k` / `↓` / `↑` | Scroll one line |
| `d` / `u` | Scroll half page |
| `Space` / `b` / `PgDn` / `PgUp` | Scroll full page |
| `g` / `G` / `Home` / `End` | Jump to top / bottom |
| `/` | Search (case-insensitive) |
| `n` / `N` | Next / previous search match |
| `q` / `Esc` | Quit pager |

### Live Watch Mode (`--watch`)
Keep a note open in a side terminal pane while editing in your editor:

```sh
ltx -m --watch sample.md
ltx -m --watch sample.typ
ltx -f --watch sample.typ
tikz --watch diagram.tikz
```

Press `Ctrl+C` to stop watching.

### Resize Behavior in Normal Scrollback
When printing normally (without `--pager` or `--overlay`):
- **Single-row inline equations** use Kitty Unicode placeholders (`U=1`) so they reflow with surrounding text.
- **Multi-row display equations & TikZ diagrams** use classic direct placement (`a=T`) so narrowing the terminal never wraps or tears rows apart with blank gaps.
- In Markdown mode, display blocks center relative to the wrapped text column width (`min(terminal_cols, wrap_width)`).

---

## 3. Typst Workflows

Requires the `typst` CLI (`/usr/bin/typst`).

- **Auto-detection:** Any `.typ` file passed to `ltx -m` or `ltx -f` automatically switches to Typst mode, skips `//` and `/* ... */` comments, and extracts local `#let`, `#import`, `#show`, and `#set math.` rules.
- **Inline vs. display syntax:**
  - `$x$` (no outer spaces inside `$`) renders **inline** with exact single-pass sub-cell baseline alignment.
  - `$ x $` (spaces inside both delimiters) renders as **display** math.
- **Fenced Typst blocks in Markdown / AI mode:** Use ```` ```typst ```` or ```` ```typ ```` blocks; theme colors `ltxfg`, `ltxbg`, `ltxaccent`, `ltxdim`, and `ltxborder` are predefined.
- **Printable PDF handout export:**
  ```sh
  ltx -m -o handout.pdf sample.typ
  ltx -f -o handout.pdf sample.typ
  ```
  Shared `preamble.typ` and `#set math.equation(numbering: "(1)")` (if `@eq:...` references are present) are injected automatically when missing.
- **CLI Typst mode:** Pass `--typst` to use Typst syntax in direct, Markdown, REPL, or AI mode (`ltx --typst --ai 'Derive Euler identity'`).

---

## 4. Shared Vault / Course Preambles

Keep shared macros once per course or vault—no need to repeat them in every note:

- **Typst (`preamble.typ`):** `ltx` and `ltx.nvim` walk upward from the note's directory up to `$HOME` looking for `preamble.typ`, falling back to `~/.config/ltx/preamble.typ`.
- **LaTeX (`preamble.tex`):** Place global macros in `~/.config/ltx/preamble.tex` or pass `-p path/to/preamble.tex`. For `.tex` files, `\newcommand` / `\DeclareMathOperator` definitions are extracted automatically from the preamble.

Example directory layout:

```text
~/notes/math240/
├── preamble.typ
├── week1/
│   └── lecture1.typ   # automatically picks up ../preamble.typ
└── week2/
    └── lecture2.typ   # automatically picks up ../preamble.typ
```

---

## 5. Interactive REPL & Ask AI Study Commands

Start the REPL with `ltx` (or `ltx --ai` for AI mode, `ltx --typst` for Typst mode):

| Command | Action |
| --- | --- |
| `:ai` / `:ai on` / `:ai off` | Toggle Ask AI mode |
| `:ask QUESTION` | One-off AI question without toggling mode |
| `:ai tool CMD` / `:ai tools` | Switch/list CLI agent (`agy`, `claude`, `gemini`, `codex`, `opencode`, or custom) |
| `:ai new` / `:ai continue` / `:ai resume ID` | Manage conversation continuity |
| `:save-note FILE.md` | Save the last raw AI response (Markdown + LaTeX/Typst) to a note file |
| `:append FILE.md` | Append the last AI response to an existing note separated by `---` |
| `:quiz [FILE]` | Generate a 5-question rendered self-quiz from a note file (or last AI reply) |
| `:cards [FILE]` | Extract 5–8 rendered study flashcards (`Q:` / `A:`) from a note file (or last AI reply) |
| `:d` / `:i` | Switch direct REPL mode between display and inline |
| `:scale N` / `:fg #hex` | Adjust size (`0.3`–`4.0`) or foreground hex color |
| `:copy` / `:card` / `:save FILE.png` | Copy or export the last render as PNG |
| `:autocopy` | Toggle automatic clipboard copy on each render |
| `:clear` / `:help` / `:q` | Clear screen, show help, or quit |

Example study flow:

```text
ltx --ai
ai> Explain the spectral theorem with a short geometric proof and a TikZ sketch
ai> :save-note ~/notes/math240/spectral.md
ai> :cards ~/notes/math240/spectral.md
ai> :append ~/notes/math240/spectral.md
```

---

## 6. Neovim Authoring (`ltx.nvim`)

`ltx.nvim` (Neovim 0.10+, requires `termguicolors`) uses persistent background workers for LaTeX (`ltx-render --worker`), TikZ (`tikz --worker`), and Typst (`ltx --typst --worker`).

| Command | Action |
| --- | --- |
| `:Ltx [expr]` | Preview arg, visual selection, or LaTeX/TikZ/Typst/PNG under cursor (`!` to pin) |
| `:LtxTikz [code]` | Preview TikZ snippet, environment, or buffer |
| `:LtxTypst [code]` | Preview Typst math, snippet, span under cursor, or whole `.typ` buffer |
| `:LtxToggle` | Toggle inline rendering in current buffer (`markdown`, `tex`, `plaintex`, `latex`, `tikz`, `typst`) |
| `:LtxSplit [right\|below]` | Open live side-by-side rendered split (`!` for below) |
| `:LtxMode inline\|split\|off` | Switch buffer rendering mode |
| `:LtxClear` | Clear inline renders & close splits (`!` for all buffers) |
| `:LtxRestart` / `:checkhealth ltx` | Restart workers or verify setup |

Note-taking ergonomics built in:
- **Span-level conceal:** On a line with multiple inline equations (`$a$, $b$, and $c$`), only the span your cursor touches reveals raw source; sibling equations stay rendered.
- **Inline error diagnostics:** Invalid LaTeX, Typst, or TikZ spans display virtual-text warnings (`ltx: ...`) right on the span and clear automatically once fixed or when inline mode is turned off.
- **Typst preamble lifting:** Local `#let`/`#import`/`#show`/`#set math.` rules and upward-discovered `preamble.typ` are forwarded automatically to the Typst worker.
- **`.typ` filetype mapping:** `.typ` files are automatically registered as `typst`.

---

## 7. Quick Troubleshooting

- **Check health in Neovim:** `:checkhealth ltx`
- **Inspect detected terminal font & optical metrics:** `ltx --font-info`
- **Rebuild precompiled TeX format cache:** `ltx --rebuild-fmt`
- **Clear cached PNGs (if upgrading or changing fonts):** `ltx --clear-cache`
- **Force Kitty output (e.g., piping to inspect sequences):** add `--force`
- **Skip `ltx.nvim` on `make install`:** pass `NVIM=0`
