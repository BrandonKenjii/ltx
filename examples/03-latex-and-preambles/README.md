# 03 · LaTeX Filter (`texcat` / `ltx -f`), Custom Preambles, ANSI Streams & `--overlay`

This chapter tours `texcat` (`ltx -f`) for filtering raw files and streaming command output while preserving surrounding plain text and ANSI escape sequences.

## Files

- [macros.tex](macros.tex) — reusable external LaTeX macro preamble (pass with `-p examples/03-latex-and-preambles/macros.tex`).
- [paper_excerpt.tex](paper_excerpt.tex) — complete `.tex` document whose preamble macros (`\newcommand`, `\DeclareMathOperator`, `\DeclarePairedDelimiter`) and `\begin{document}...\end{document}` body are extracted automatically when passed to `texcat`.
- [uses_external_macros.md](uses_external_macros.md) — note using custom macros from `macros.tex` (works in both `texcat -p` and `texmd -p`).
- [ansi_stream_demo.sh](ansi_stream_demo.sh) — prints ANSI-colored step-by-step output containing inline and display LaTeX; great for piping into `texcat`, `ltx`, or `ltx --overlay`.

## Commands to Try

```sh
# Filter a full .tex file (auto-extracts preamble macros & body)
texcat examples/03-latex-and-preambles/paper_excerpt.tex

# Same with --strict to surface any TeX compile errors
texcat --strict examples/03-latex-and-preambles/paper_excerpt.tex

# Pipe a .tex file on stdin with explicit --tex extraction
cat examples/03-latex-and-preambles/paper_excerpt.tex | texcat --tex

# Supply an external macro preamble file (-p) to texcat or texmd
texcat -p examples/03-latex-and-preambles/macros.tex examples/03-latex-and-preambles/uses_external_macros.md
texmd  -p examples/03-latex-and-preambles/macros.tex examples/03-latex-and-preambles/uses_external_macros.md

# Stream ANSI-colored tool output through texcat (or plain `ltx` on a pipe)
./examples/03-latex-and-preambles/ansi_stream_demo.sh | texcat

# Launch the interactive Kitty overlay viewer (press q / Esc / Enter to close)
./examples/03-latex-and-preambles/ansi_stream_demo.sh | ltx --overlay

# Open a .tex file in the scrollable pager
texcat --pager examples/03-latex-and-preambles/paper_excerpt.tex
```
