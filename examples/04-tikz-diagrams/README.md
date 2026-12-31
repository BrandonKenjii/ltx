# 04 · Dedicated TikZ & PGFPlots Gallery (`tikz` / `ltx -t`)

This chapter tours the standalone `tikz` tool (`ltx -t`): bare snippets, `.tikz` files, full `.tex` papers, lifted preamble directives, theme-synced colors, dark/light adaptation, auto-detected TeX packages, vector export (`.svg` / `.pdf`), and live `--watch` mode.

## Files

- [theme_flowchart.tikz](theme_flowchart.tikz) — uses built-in theme palette colors (`ltxfg`, `ltxbg`, `ltxaccent`, `ltxdim`, `ltxborder`), `\usetikzlibrary`, and `\tikzset`. Ideal for trying `tikz --watch`.
- [dark_vs_light.tikz](dark_vs_light.tikz) — uses explicit `black` and `white` strokes/fills to demonstrate dark-theme auto-adaptation vs. `--raw-colors` vs. `--light`.
- [commutative_diagram.tikz](commutative_diagram.tikz) — `tikzcd` universal property of a quotient group.
- [pgfplots_waves.tikz](pgfplots_waves.tikz) — `pgfplots` Fourier partial sums of a square wave (auto-loads `pgfplots`).
- [circuit_rlc.tikz](circuit_rlc.tikz) — `circuitikz` series-parallel RLC band-pass filter (auto-loads `circuitikz`).
- [syntax_tree.tikz](syntax_tree.tikz) — `forest` probability decision tree (auto-loads `forest`).
- [polar_and_3d.tikz](polar_and_3d.tikz) — multi-diagram file combining a `polaraxis` rose curve (`\usepgfplotslibrary{polar}`) and `tikz-3dplot` (auto-loaded) spherical coordinates.
- [multi_figure_paper.tex](multi_figure_paper.tex) — complete `\documentclass{article}` paper with two figures automatically extracted by `tikz`.

## Commands to Try

```sh
# Render a bare TikZ snippet directly on the command line
tikz '\draw[-Stealth, thick, ltxaccent] (0,0) -- (2,0) -- (2,1.2);'

# Render with extra TikZ libraries from the CLI (--lib)
tikz --lib decorations.pathmorphing '\draw[decorate, decoration=snake, thick, ltxaccent] (0,0) -- (4,0);'

# Render files in Kitty
tikz examples/04-tikz-diagrams/theme_flowchart.tikz
tikz examples/04-tikz-diagrams/commutative_diagram.tikz
tikz examples/04-tikz-diagrams/pgfplots_waves.tikz
tikz examples/04-tikz-diagrams/circuit_rlc.tikz
tikz examples/04-tikz-diagrams/syntax_tree.tikz
tikz examples/04-tikz-diagrams/polar_and_3d.tikz
tikz examples/04-tikz-diagrams/multi_figure_paper.tex

# Compare dark auto-adaptation, --raw-colors, and publication --light mode
tikz examples/04-tikz-diagrams/dark_vs_light.tikz
tikz --raw-colors examples/04-tikz-diagrams/dark_vs_light.tikz
tikz --light examples/04-tikz-diagrams/dark_vs_light.tikz

# Export to rounded card PNG, SVG, and PDF (multi-diagram files auto-number outputs!)
tikz --card -o /tmp/flowchart.png examples/04-tikz-diagrams/theme_flowchart.tikz
tikz -o /tmp/comm_diag.svg examples/04-tikz-diagrams/commutative_diagram.tikz
tikz -o /tmp/waves.pdf examples/04-tikz-diagrams/pgfplots_waves.tikz
tikz -o /tmp/paper_fig.png examples/04-tikz-diagrams/multi_figure_paper.tex

# Live-reload in place whenever you save edits
tikz --watch examples/04-tikz-diagrams/theme_flowchart.tikz

# Launch the interactive multiline TikZ REPL
tikz
```
