# 05 · Typst Notes, Shared `preamble.typ` & PDF Handout Export

This chapter tours Typst support across `ltx` (`--typst` and automatic `.typ` file detection) and `ltx.nvim`:

- **Automatic `.typ` detection:** Passing any `.typ` file to `ltx -m` (`texmd`) or `ltx -f` (`texcat`) switches automatically to Typst mode, styles headings/lists/bold/italic/code/comments, and skips `//` and `/* ... */` comments.
- **Upward-discovered shared `preamble.typ`:** Both `week01/linear_algebra.typ` and `week02/probability_handout.typ` live in subdirectories under `05-typst-notes/` and automatically inherit `05-typst-notes/preamble.typ` without needing `#import` or `-p`!
- **Local `#let` macro lifting:** Definitions like `#let proj(u, v) = ...` inside a note are lifted and forwarded to Typst math compilation automatically.
- **Single-pass baseline alignment:** Inline `$x$` aligns flush to the terminal text baseline; display `$ x $` (spaces inside both `$`) renders centered.
- **Equation numbering & refs:** `$ ... $ <eq:name>` and `@eq:name` resolve automatically in terminal previews AND in exported PDFs.
- **Printable PDF handout export:** `ltx -m -o handout.pdf note.typ` compiles a publication-ready PDF, automatically injecting `preamble.typ` and equation numbering.

## Directory Layout

```text
05-typst-notes/
├── preamble.typ                    # Shared macros discovered automatically by nested notes
├── week01/
│   └── linear_algebra.typ          # Inherits ../preamble.typ + defines local #let macros
└── week02/
    └── probability_handout.typ     # Styled terminal note & printable PDF handout
```

## Commands to Try

```sh
# Render a single Typst expression or rounded card PNG
ltx --typst 'integral_0^oo e^(-x^2) dif x = sqrt(pi)/2'
ltx --typst --card -o /tmp/typst_card.png 'e^(i pi) + 1 = 0'

# Read nested .typ notes (styled headings, lists, baseline math, inherited ../preamble.typ)
ltx -m examples/05-typst-notes/week01/linear_algebra.typ
ltx -m examples/05-typst-notes/week02/probability_handout.typ

# Filter mode (raw Typst text preserved, math replaced inline)
ltx -f examples/05-typst-notes/week01/linear_algebra.typ

# Scrollable pager or live-reload watch mode
ltx -m --pager examples/05-typst-notes/week02/probability_handout.typ
ltx -m --watch examples/05-typst-notes/week01/linear_algebra.typ

# Export a printable PDF handout (auto-injects ../preamble.typ and equation numbering!)
ltx -m -o /tmp/probability_handout.pdf examples/05-typst-notes/week02/probability_handout.typ
```
