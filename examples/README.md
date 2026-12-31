---
title: ltx Feature Tour
tags: [ltx, latex, tikz, typst, neovim, examples]
---

A hands-on tour of every tool and workflow in the `ltx` suite (`ltx`, `texcat`, `texmd`, `tikz`, `ltx-render`, Typst mode, Ask AI, and `ltx.nvim`).

> [!TIP] Read This File With `ltx`
> Open this tour index directly in Kitty with `ltx -m examples/README.md` (or `ltx -m --pager examples/README.md`), or run the guided script `./examples/tour.sh --list`.

## Tour Chapters

| # | Directory | What It Tours | Quick Try |
| --- | --- | --- | --- |
| 01 | [01-direct-and-optical/](01-direct-and-optical/README.md) | Direct CLI math, mixed prose, optical font & baseline matching, `--font`, `--weight`, `cancel`/color rich TeX, PNG & `--card` exports | `./examples/01-direct-and-optical/run.sh` |
| 02 | [02-markdown-notes/](02-markdown-notes/README.md) | `texmd` / `ltx -m`, YAML frontmatter, Obsidian callouts, `\label`/`\eqref`, GFM math tables, checkboxes, wikilinks, local PNGs, `--pager`, `--watch` | `ltx -m examples/02-markdown-notes/lecture_note.md` |
| 03 | [03-latex-and-preambles/](03-latex-and-preambles/README.md) | `texcat` / `ltx -f`, auto-extracted `.tex` preambles (`--tex`), shared `-p macros.tex`, streaming ANSI pipes, Kitty `--overlay` | `texcat examples/03-latex-and-preambles/paper_excerpt.tex` |
| 04 | [04-tikz-diagrams/](04-tikz-diagrams/README.md) | Standalone `tikz` (`ltx -t`): theme palette (`ltxaccent`, `ltxfg`, ...), dark/light adaptation, `tikzcd`, `pgfplots`, `polaraxis`, `circuitikz`, `forest`, `tikz-3dplot`, SVG/PDF export, `--watch` | `tikz examples/04-tikz-diagrams/theme_flowchart.tikz` |
| 05 | [05-typst-notes/](05-typst-notes/README.md) | Typst `.typ` auto-detection, upward-discovered shared `preamble.typ`, local `#let` lifting, single-pass baseline alignment, `<eq:...>`/`@eq:...`, printable PDF handout export | `ltx -m examples/05-typst-notes/week01/linear_algebra.typ` |
| 06 | [06-ltx-render-and-workers/](06-ltx-render-and-workers/README.md) | Headless `ltx-render` CLI (`-o`, `--json`, `--card`, `--batch`) and persistent NDJSON `--worker` servers for LaTeX, TikZ, and Typst | `python3 examples/06-ltx-render-and-workers/worker_client_demo.py` |
| 07 | [07-repl-ai-and-neovim/](07-repl-ai-and-neovim/README.md) | Interactive `ltx` & `tikz` REPLs, Ask AI study commands (`:ai`, `:quiz`, `:cards`, `:save-note`), and `ltx.nvim` authoring playground | `nvim examples/07-repl-ai-and-neovim/nvim_playground.md` |

## Guided Runner (`tour.sh`)

Run individual chapters, the full visual tour, or a headless export check (generates PNG, card, SVG, and PDF samples):

```sh
./examples/tour.sh --list              # list chapters and commands
./examples/tour.sh 01                  # run Chapter 01 (direct & optical)
./examples/tour.sh tikz                # run Chapter 04 (TikZ gallery)
./examples/tour.sh all                 # walk through all non-interactive chapters
./examples/tour.sh --export /tmp/ltx-tour-out  # export PNG/card/SVG/PDF samples
```

## Quick Feature Matrix

- **Inline baseline alignment:** $x^2 + y^2 = r^2$, $g(x_0) = \frac{a}{b}$, and $i^2 = -1$ sit flush with terminal text, while currency like `$5` and `$1,000` stays literal.
- **Display math & numbering:**
  $$
  \int_0^\infty e^{-x^2}\,dx = \frac{\sqrt{\pi}}{2} \label{eq:tour-gauss}
  $$
  Equation \eqref{eq:tour-gauss} is numbered automatically in `ltx -m` and `ltx -f`.
- **Zero-install local testing:** Every script under `examples/` uses your `PATH` binaries if installed (`./install.sh` / `make install`) and automatically falls back to `tools/*/bin/*` inside this repository.
