# 06 · Standalone `ltx-render`, `--batch` & NDJSON Workers

This chapter tours the headless, terminal-agnostic rendering interfaces used by scripts, build pipelines, and editor plugins (`ltx.nvim`):

- **`ltx-render` CLI:** one-shot LaTeX → PNG rendering to a file (`-o eq.png`), raw PNG bytes on stdout (`-o -`), JSON metadata (`--json`), rounded theme cards (`--card`), light mode (`--light`), custom padding/cropping (`--pad`, `--crop`/`--no-crop`), inline baseline canvas sizing (`--cell-width`/`--cell-height`), and custom preambles (`-p` / `--preamble-text`).
- **`ltx-render --batch`:** compiles a whole list of expressions in one batched `latex` + `dvipng` invocation from a JSON request on stdin.
- **Persistent NDJSON `--worker` servers:**
  - `ltx-render --worker` — `ping`, `font_info`, `latex` (micro-batched), `batch`, `slots`
  - `tikz --worker` — `ping`, `tikz` (PNG, SVG, PDF)
  - `ltx --typst --worker` — `ping`, `typst` (math & full snippets)

## Files

- [batch_request.json](batch_request.json) — sample JSON payload for `ltx-render --batch`.
- [worker_client_demo.py](worker_client_demo.py) — zero-dependency Python client that launches `ltx-render --worker`, `tikz --worker`, and `ltx --typst --worker`, sends NDJSON requests, and reports each rendered asset's path and dimensions.

## Commands to Try

```sh
# One-shot PNG and rounded card exports (works in any terminal or headless CI)
ltx-render '\int_0^\infty e^{-x^2}\,dx = \frac{\sqrt{\pi}}{2}' -o /tmp/integral.png
ltx-render --card --dpi 300 '\sum_{n=1}^\infty \frac{1}{n^2} = \frac{\pi^2}{6}' -o /tmp/sum_card.png
ltx-render --light --dpi 300 'E = mc^2' -o /tmp/einstein_light.png

# Emit JSON metadata (path, width, height, depth, glyph_height, has_baseline, dpi)
ltx-render --json 'f(x) = \frac{1}{\sqrt{2\pi}} e^{-x^2/2}'

# Stream raw PNG bytes over stdout
echo 'a^2 + b^2 = c^2' | ltx-render -o - > /tmp/pythagoras.png

# Inline baseline-aligned canvas using explicit terminal cell dimensions
ltx-render -i --cell-width 10 --cell-height 22 --json 'g(x_0) = p_1'

# Compile multiple equations in one batched run via JSON on stdin
ltx-render --batch < examples/06-ltx-render-and-workers/batch_request.json

# Exercise all three persistent NDJSON worker processes from Python
python3 examples/06-ltx-render-and-workers/worker_client_demo.py
```
