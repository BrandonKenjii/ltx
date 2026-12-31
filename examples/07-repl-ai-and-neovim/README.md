# 07 · Interactive REPL, Ask AI Study Mode & `ltx.nvim`

This chapter tours the interactive experiences in `ltx`: the LaTeX/Typst REPL, the multiline TikZ REPL, Ask AI study commands, and the zero-dependency `ltx.nvim` Neovim plugin.

## Files

- [study_notes_for_ai.md](study_notes_for_ai.md) — concise lecture note designed to feed into `:quiz` and `:cards` inside `ltx --ai`.
- [nvim_playground.md](nvim_playground.md) — interactive Neovim sandbox covering every `ltx.nvim` command, span-level conceal, side-by-side split view, fenced TikZ/Typst previews, local PNG preview, and live inline error diagnostics.

---

## 1. Interactive `ltx` REPL (LaTeX & Typst)

Launch `ltx` with no arguments (or `ltx --typst` for Typst mode):

```sh
ltx
ltx --typst
```

Try entering these lines in sequence inside the REPL:

```text
\int_0^\infty e^{-x^2}\,dx = \frac{\sqrt{\pi}}{2}
:scale 1.3
:fg #8ec07c
Let $A = Q \Lambda Q^\top$ be symmetric.
:i
\sum_{n=1}^\infty \frac{1}{n^2} = \frac{\pi^2}{6}
:d
:card
:save /tmp/repl_equation.png
:autocopy
:q
```

## 2. Multiline `tikz` REPL

Launch `tikz` with no arguments; unclosed `\begin{...}` and `{...}` blocks buffer automatically across lines:

```sh
tikz
```

Try inside the `tikz` REPL:

```text
:lib shapes.geometric
\begin{tikzpicture}[>=Stealth]
  \node[diamond, draw=ltxaccent, thick] (d) {Check};
  \node[right=1.4cm of d, draw=CornflowerBlue, rounded corners] (ok) {Done};
  \draw[->, thick] (d) -- node[above, font=\scriptsize] {yes} (ok);
\end{tikzpicture}
:light
:show
:save /tmp/sketch.svg
:q
```

## 3. Ask AI Mode & Study Commands (`:ai`, `:quiz`, `:cards`)

Start directly in Ask AI mode (or toggle `:ai` inside a regular `ltx` REPL):

```sh
ltx --ai
# Or choose a specific CLI agent (`agy`, `claude`, `gemini`, `codex`, `opencode`, or custom)
ltx --ai --ai-cmd claude
# Or ask a one-shot question rendered directly in Kitty
ltx --ai 'Derive Euler'\''s formula and sketch the unit circle in TikZ'
```

Inside the Ask AI REPL, try the study workflow on [study_notes_for_ai.md](study_notes_for_ai.md):

```text
ai> :ai status
ai> :quiz examples/07-repl-ai-and-neovim/study_notes_for_ai.md
ai> :cards examples/07-repl-ai-and-neovim/study_notes_for_ai.md
ai> :save-note /tmp/study_flashcards.md
ai> Explain the geometric meaning of the Jacobian determinant with a TikZ sketch
ai> :append /tmp/study_flashcards.md
```

## 4. Neovim Plugin (`ltx.nvim`)

Open the playground buffer in Neovim (requires Neovim 0.10+ and `termguicolors`):

```sh
nvim examples/07-repl-ai-and-neovim/nvim_playground.md
```

Verify worker health first with `:checkhealth ltx`, then follow the inline exercises inside `nvim_playground.md` to test `:Ltx`, `:Ltx!`, `:LtxTikz`, `:LtxTypst`, `:LtxToggle`, `:LtxSplit right`, `:LtxSplit below`, `:LtxMode`, `:LtxClear`, and `:LtxRestart`.
