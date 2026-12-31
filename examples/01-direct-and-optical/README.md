# 01 · Direct CLI, Optical Font Matching & Rich TeX

This chapter tours single-expression rendering (`ltx`), mixed inline prose, optical font and baseline matching, rich TeX (`cancel`, `xcolor`, box transforms, Unicode symbols), and PNG/card export.

## Files

- [run.sh](run.sh) — runs a visual CLI tour of direct rendering, inline vs display mode, fonts, weights, colors, alignment, and exports.
- [optical_baseline.tex](optical_baseline.tex) — tests x-height matching, sub-cell baseline alignment across ascenders/descenders, stroke-weight compensation, tall inline auto-promotion, and translucent TikZ fill preservation.
- [rich_tex_and_colors.md](rich_tex_and_colors.md) — demonstrates automatic `pdflatex` rich rendering (`\cancel`, `\bcancel`, `\xcancel`, `\cancelto`, `\textcolor`, `\colorbox`, `\fcolorbox`, `\rotatebox`, `\scalebox`) and Unicode math symbol translation.

## Commands to Try

```sh
# Inspect detected terminal font metrics & available TeX math fonts
ltx --font-info

# Run the direct CLI tour
./examples/01-direct-and-optical/run.sh

# Compare optical matching vs raw defaults and font presets
texcat examples/01-direct-and-optical/optical_baseline.tex
texcat --no-optical examples/01-direct-and-optical/optical_baseline.tex
texcat --font euler examples/01-direct-and-optical/optical_baseline.tex
texcat --font sfmath examples/01-direct-and-optical/optical_baseline.tex
texcat --weight 1.6 examples/01-direct-and-optical/optical_baseline.tex

# Render rich TeX colors, cancellations, and Unicode math symbols
texmd examples/01-direct-and-optical/rich_tex_and_colors.md

# Export high-DPI PNGs or rounded theme-colored cards (and/or copy with -c)
ltx -o /tmp/integral.png '\int_0^\infty e^{-x^2}\,dx = \frac{\sqrt{\pi}}{2}'
ltx --card -o /tmp/basel_card.png '\sum_{n=1}^\infty \frac{1}{n^2} = \frac{\pi^2}{6}'
ltx --card --copy '\det(A - \lambda I) = 0'
```
