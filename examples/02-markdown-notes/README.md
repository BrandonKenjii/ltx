# 02 · Markdown Notes (`texmd` / `ltx -m`), Pager, Watch & Local Images

This chapter tours the rich Markdown note-taking features built into `texmd` (`ltx -m`):

- YAML frontmatter header cards (`title`, `course`, `subject`, `date`, `author`, `topic`, `tags`)
- Obsidian-style callouts (`> [!DEFINITION]`, `> [!THEOREM]`, `> [!LEMMA]`, `> [!PROPOSITION]`, `> [!COROLLARY]`, `> [!PROOF]`, `> [!EXAMPLE]`, `> [!NOTE]`, `> [!TIP]`, `> [!WARNING]`, `> [!IMPORTANT]`, `> [!QUESTION]`, `> [!SUMMARY]`, `> [!TODO]`, etc.) including multi-line display math inside blockquotes
- Automatic equation numbering and cross-references (`\label{eq:...}`, `\eqref{eq:...}`, `\ref{eq:...}`)
- Width-capped inline math inside GFM Markdown tables
- Task checkboxes (`☐` / `☑`) and `[[wikilinks]]` (ignored inside code spans and fences)
- Smart numeric math vs. literal currency (`$1 = -1$`, `$2 + 2 = 4$`, `$1:2$`, `$1, 2$` vs. `$5`, `$1,000`)
- Inline embedded TikZ diagrams (`\begin{tikzpicture}...\end{tikzpicture}`)
- Local PNG/JPG/WebP image rendering (`![alt](...)`, `[link](...)`, bare paths)
- Scrollable, searchable, `SIGWINCH`-resizing pager (`--pager`) and live reload (`--watch`)

## Files

- [lecture_note.md](lecture_note.md) — comprehensive lecture note covering frontmatter, callouts, numbered derivations, tables, checkboxes, wikilinks, embedded TikZ, and currency safety.
- [long_note_pager.md](long_note_pager.md) — longer multi-section Fourier analysis derivation built to explore `ltx -m --pager` (`j`/`k`, `d`/`u`, `g`/`G`, `/` search, `n`/`N`, and live terminal resize).
- [images_and_math.md](images_and_math.md) — demonstrates rendering local PNG files alongside LaTeX equations via Markdown image syntax, links, and bare paths.

## Commands to Try

```sh
# Render a full lecture note with glow + Kitty inline math & TikZ
texmd examples/02-markdown-notes/lecture_note.md

# Custom wrap width and composite PNG clipboard copy
texmd -w 90 -c examples/02-markdown-notes/lecture_note.md

# Open a long note in the scrollable, searchable, resize-safe pager
ltx -m --pager examples/02-markdown-notes/long_note_pager.md

# Live-reload while editing in another pane
ltx -m --watch examples/02-markdown-notes/lecture_note.md

# Render local PNG images alongside LaTeX math
texmd examples/02-markdown-notes/images_and_math.md
```
