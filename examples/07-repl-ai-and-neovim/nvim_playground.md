---
title: ltx.nvim Interactive Playground
tags: [neovim, ltx.nvim, inline, split, tikz, typst]
---

Open this file in Neovim (`nvim examples/07-repl-ai-and-neovim/nvim_playground.md`) and walk through the exercises below.
First check your environment with `:checkhealth ltx`.

## Exercise 1 — Floating Previews (`:Ltx`, `:Ltx!`, Visual Selection)

Place your cursor inside the display equation below and run `:Ltx` (press `q` or `Esc` to close, `p` to pin/unpin, `y` to yank the cached PNG path; or run `:Ltx!` to open already pinned):

$$
\mathcal{L}\{f(t)\}(s) = \int_0^\infty f(t)\,e^{-st}\,dt
$$

You can also visually select just `\int_0^\infty f(t)\,e^{-st}\,dt` and run `:'<,'>Ltx`.

## Exercise 2 — Inline Mode & Span-Level Conceal (`:LtxToggle`)

Run `:LtxToggle` to render every equation inline inside this buffer.
Now move your cursor along this line:

Let $a = 1$, $b = \sqrt{2}$, $c = e^{i\pi}$, and $d = \frac{a + b}{2}$ share one line.

Notice **span-level conceal**: placing your cursor inside $b$ reveals only `$b = \sqrt{2}$`, while $a$, $c$, and $d$ stay rendered right beside it!
Currency like $5 and $1,000 stays untouched, whereas numeric math like $1 = -1$ and $2 + 2 = 4$ renders inline.

## Exercise 3 — Live Side-by-Side Split (`:LtxSplit`, `:LtxMode`)

Run `:LtxSplit right` (or `:LtxSplit below` / `:LtxSplit!`) to open a live, scroll-synced rendered pane while keeping this source buffer completely unconcealed!
Inside the split pane:

- `s` — toggle layout between `right` and `below`
- `i` or `m` — switch back to inline mode
- `r` — manual refresh
- `Enter` — jump back to the source buffer
- `q` — close the split

You can also switch directly with `:LtxMode split`, `:LtxMode inline`, or `:LtxMode off`.

## Exercise 4 — Fenced TikZ Block (`:LtxTikz` / `:Ltx`)

Put your cursor inside the fenced `tikz` block below and run `:LtxTikz` (or `:Ltx`):

```tikz
\begin{tikzpicture}[>=Stealth]
  \node[circle, draw=ltxaccent, fill=ltxaccent!18, thick] (A) at (0,0) {$A$};
  \node[circle, draw=CornflowerBlue, fill=CornflowerBlue!18, thick] (B) at (2.8,0) {$B$};
  \draw[->, thick] (A) to[bend left=22] node[above, font=\scriptsize] {$f$} (B);
  \draw[->, thick] (B) to[bend left=22] node[below, font=\scriptsize] {$g$} (A);
\end{tikzpicture}
```

## Exercise 5 — Fenced Typst Block (`:LtxTypst` / `:Ltx`)

Put your cursor inside the fenced `typst` block below and run `:LtxTypst` (or `:Ltx`; requires `typst`):

```typst
#set text(size: 12pt)
#rect(stroke: ltxaccent, radius: 5pt, inset: 8pt)[
  *Euler's Identity in Typst:* $e^(i pi) + 1 = 0$
]
```

## Exercise 6 — Local Image Preview Under Cursor (`:Ltx`)

Place your cursor on the Markdown image line below and run `:Ltx` to preview the PNG in a floating Kitty window:

![Basel card preview](../../assets/card.png)

## Exercise 7 — Live Inline Error Diagnostics

With `:LtxToggle` active, remove the backticks around `$\frac{1}{$` on the line below to see inline virtual-text diagnostics (`ltx: ...`) appear on the broken span and vanish automatically as soon as you fix the closing brace:

Try breaking and fixing: `$\frac{1}{$` → `$\frac{1}{2}$`
