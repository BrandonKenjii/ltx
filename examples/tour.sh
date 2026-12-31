#!/usr/bin/env bash
# Guided, runnable tour of all features in the `ltx` suite.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"

# Prefer repository tool binaries if not installed on PATH
export PATH="$PATH:$REPO_ROOT/tools/ltx/bin:$REPO_ROOT/tools/ltx-render/bin:$REPO_ROOT/tools/tikz/bin"

NO_PAUSE=0
EXPORT_DIR=""

usage() {
  cat <<'EOF'
Usage: ./examples/tour.sh [OPTIONS] [CHAPTER]

Chapters:
  01 | direct     Direct CLI rendering, optical font/baseline matching, rich TeX, cards
  02 | markdown   texmd / ltx -m notes, Obsidian callouts, tables, local PNGs, pager/watch
  03 | latex      texcat / ltx -f, .tex preamble extraction, -p macros, ANSI pipe & overlay
  04 | tikz       tikz / ltx -t gallery (theme colors, tikzcd, pgfplots, circuitikz, forest, polar & 3D)
  05 | typst      Typst .typ notes, shared upward preamble.typ, baseline math, @eq: refs, PDF export
  06 | workers    ltx-render CLI, --json, --batch, and NDJSON workers (LaTeX, TikZ, Typst)
  07 | nvim       Interactive REPL, Ask AI study commands, and ltx.nvim walkthrough
  all             Run chapters 01 through 06 in sequence

Options:
  --list          Show this chapter summary and exit
  --no-pause      Do not prompt between chapters when running `all`
  --export DIR    Run headless export tour (PNG, card, SVG, PDF) into DIR
  -h, --help      Show help
EOF
}

banner() {
  printf '\n\033[1;32m==================================================================\033[0m\n'
  printf '\033[1;32m  %s\033[0m\n' "$1"
  printf '\033[1;32m==================================================================\033[0m\n\n'
}

pause_if_tty() {
  if [[ "$NO_PAUSE" -eq 0 && -t 0 && -t 1 ]]; then
    printf '\n\033[2mPress Enter for the next chapter (or Ctrl+C to stop)...\033[0m'
    read -r _
  fi
}

run_01() {
  banner "01 · Direct CLI, Optical Font Matching & Rich TeX"
  "$SCRIPT_DIR/01-direct-and-optical/run.sh"
  printf '\n\033[1m--- Optical baseline & translucent fills (texcat) ---\033[0m\n'
  texcat "$SCRIPT_DIR/01-direct-and-optical/optical_baseline.tex"
  printf '\n\033[1m--- Rich TeX: cancel, xcolor, box transforms, Unicode ---\033[0m\n'
  texmd "$SCRIPT_DIR/01-direct-and-optical/rich_tex_and_colors.md"
}

run_02() {
  banner "02 · Markdown Notes (texmd), Callouts, Tables & Images"
  texmd "$SCRIPT_DIR/02-markdown-notes/lecture_note.md"
  printf '\n\033[1m--- Local PNG / Image References + Math ---\033[0m\n'
  texmd "$SCRIPT_DIR/02-markdown-notes/images_and_math.md"
  printf '\n\033[2mInteractive tips:\033[0m\n'
  printf '  ltx -m --pager %s\n' "$SCRIPT_DIR/02-markdown-notes/long_note_pager.md"
  printf '  ltx -m --watch %s\n' "$SCRIPT_DIR/02-markdown-notes/lecture_note.md"
}

run_03() {
  banner "03 · LaTeX Filter (texcat), Preambles & ANSI Streams"
  printf '\033[1m--- Auto-extracted .tex preamble + math environments ---\033[0m\n'
  texcat "$SCRIPT_DIR/03-latex-and-preambles/paper_excerpt.tex"
  printf '\n\033[1m--- External macro preamble (-p macros.tex) ---\033[0m\n'
  texmd -p "$SCRIPT_DIR/03-latex-and-preambles/macros.tex" \
    "$SCRIPT_DIR/03-latex-and-preambles/uses_external_macros.md"
  printf '\n\033[1m--- Piped ANSI-colored stream into texcat ---\033[0m\n'
  "$SCRIPT_DIR/03-latex-and-preambles/ansi_stream_demo.sh" | texcat
  printf '\n\033[2mOverlay tip (Kitty):\033[0m\n'
  printf '  %s | ltx --overlay\n' "$SCRIPT_DIR/03-latex-and-preambles/ansi_stream_demo.sh"
}

run_04() {
  banner "04 · Dedicated TikZ & PGFPlots Gallery"
  printf '\033[1m--- Bare one-liner snippet ---\033[0m\n'
  tikz '\draw[-Stealth, thick, ltxaccent] (0,0) -- (2.2,0) -- (2.2,1.1) node[above] {$\vec{v}$};'
  printf '\n\033[1m--- Theme-synced flowchart (ltxfg / ltxaccent / ltxborder) ---\033[0m\n'
  tikz "$SCRIPT_DIR/04-tikz-diagrams/theme_flowchart.tikz"
  printf '\n\033[1m--- Commutative diagram (tikzcd) ---\033[0m\n'
  tikz "$SCRIPT_DIR/04-tikz-diagrams/commutative_diagram.tikz"
  printf '\n\033[1m--- Fourier partial sums (pgfplots) ---\033[0m\n'
  tikz "$SCRIPT_DIR/04-tikz-diagrams/pgfplots_waves.tikz"
  printf '\n\033[1m--- RLC band-pass filter (circuitikz) ---\033[0m\n'
  tikz "$SCRIPT_DIR/04-tikz-diagrams/circuit_rlc.tikz"
  printf '\n\033[1m--- Probability decision tree (forest) ---\033[0m\n'
  tikz "$SCRIPT_DIR/04-tikz-diagrams/syntax_tree.tikz"
  printf '\n\033[1m--- Polar rose curve (polaraxis) & 3D coordinates (tikz-3dplot) ---\033[0m\n'
  tikz "$SCRIPT_DIR/04-tikz-diagrams/polar_and_3d.tikz"
  printf '\n\033[2mMore TikZ commands:\033[0m\n'
  printf '  tikz --light %s\n' "$SCRIPT_DIR/04-tikz-diagrams/dark_vs_light.tikz"
  printf '  tikz --watch %s\n' "$SCRIPT_DIR/04-tikz-diagrams/theme_flowchart.tikz"
  printf '  tikz %s\n' "$SCRIPT_DIR/04-tikz-diagrams/multi_figure_paper.tex"
}

run_05() {
  banner "05 · Typst Notes, Shared preamble.typ & PDF Handouts"
  if ! command -v typst >/dev/null 2>&1; then
    printf '\033[33mSkipping Typst chapter: `typst` binary not found on PATH.\033[0m\n'
    return 0
  fi
  printf '\033[1m--- Direct Typst expression ---\033[0m\n'
  ltx --typst 'integral_0^oo e^(-x^2) dif x = sqrt(pi)/2'
  printf '\n\033[1m--- Nested .typ note auto-inheriting ../preamble.typ ---\033[0m\n'
  ltx -m "$SCRIPT_DIR/05-typst-notes/week01/linear_algebra.typ"
  printf '\n\033[1m--- Probability handout (.typ) ---\033[0m\n'
  ltx -m "$SCRIPT_DIR/05-typst-notes/week02/probability_handout.typ"
  printf '\n\033[2mPDF export tip:\033[0m\n'
  printf '  ltx -m -o /tmp/probability_handout.pdf %s\n' "$SCRIPT_DIR/05-typst-notes/week02/probability_handout.typ"
}

run_06() {
  banner "06 · Standalone ltx-render, --batch & NDJSON Workers"
  printf '\033[1m--- ltx-render --json ---\033[0m\n'
  ltx-render --json 'e^{i\pi} + 1 = 0'
  printf '\n\033[1m--- ltx-render --batch ---\033[0m\n'
  ltx-render --batch < "$SCRIPT_DIR/06-ltx-render-and-workers/batch_request.json"
  printf '\n\033[1m--- Multi-worker Python NDJSON demo ---\033[0m\n'
  python3 "$SCRIPT_DIR/06-ltx-render-and-workers/worker_client_demo.py"
}

run_07() {
  banner "07 · Interactive REPL, Ask AI & ltx.nvim"
  texmd "$SCRIPT_DIR/07-repl-ai-and-neovim/README.md"
}

run_export() {
  local out="$1"
  mkdir -p "$out"
  banner "Headless Export Tour -> $out"

  printf '1. Exporting transparent & rounded-card LaTeX PNGs (ltx & ltx-render)...\n'
  ltx -o "$out/gaussian_transparent.png" '\int_0^\infty e^{-x^2}\,dx = \frac{\sqrt{\pi}}{2}'
  ltx --card -o "$out/basel_card.png" '\sum_{n=1}^\infty \frac{1}{n^2} = \frac{\pi^2}{6}'
  ltx-render --light --dpi 300 '\nabla \times \mathbf{E} = -\frac{\partial \mathbf{B}}{\partial t}' -o "$out/maxwell_light.png"
  ltx-render -p "$SCRIPT_DIR/03-latex-and-preambles/macros.tex" '\inner{f}{g} = \int_{\RR} \overline{f(x)} g(x)\,\dd x' -o "$out/custom_macros.png"

  printf '2. Exporting TikZ diagrams to PNG (card), light PNG, SVG, and PDF...\n'
  tikz --card -o "$out/flowchart_card.png" "$SCRIPT_DIR/04-tikz-diagrams/theme_flowchart.tikz"
  tikz --light -o "$out/dark_vs_light.png" "$SCRIPT_DIR/04-tikz-diagrams/dark_vs_light.tikz"
  tikz -o "$out/commutative_diagram.svg" "$SCRIPT_DIR/04-tikz-diagrams/commutative_diagram.tikz"
  tikz -o "$out/pgfplots_waves.pdf" "$SCRIPT_DIR/04-tikz-diagrams/pgfplots_waves.tikz"
  tikz -o "$out/multi_figure.png" "$SCRIPT_DIR/04-tikz-diagrams/multi_figure_paper.tex"

  if command -v typst >/dev/null 2>&1; then
    printf '3. Exporting Typst card PNG and printable PDF handout...\n'
    ltx --typst --card -o "$out/typst_euler_card.png" 'e^(i pi) + 1 = 0'
    ltx -m -o "$out/probability_handout.pdf" "$SCRIPT_DIR/05-typst-notes/week02/probability_handout.typ"
  else
    printf '3. Skipping Typst exports (`typst` not installed).\n'
  fi

  printf '4. Running batch & NDJSON worker verification...\n'
  ltx-render --batch < "$SCRIPT_DIR/06-ltx-render-and-workers/batch_request.json" > "$out/batch_result.json"
  python3 "$SCRIPT_DIR/06-ltx-render-and-workers/worker_client_demo.py"

  printf '\nExported files:\n'
  ls -lh "$out"
}

CHAPTER=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --list|-h|--help)
      usage
      exit 0
      ;;
    --no-pause)
      NO_PAUSE=1
      shift
      ;;
    --export)
      if [[ $# -lt 2 ]]; then
        echo "tour.sh: --export requires a directory argument" >&2
        exit 2
      fi
      EXPORT_DIR="$2"
      shift 2
      ;;
    *)
      CHAPTER="$1"
      shift
      ;;
  esac
done

if [[ -n "$EXPORT_DIR" ]]; then
  run_export "$EXPORT_DIR"
  exit 0
fi

case "${CHAPTER:-}" in
  "")
    usage
    ;;
  01|1|direct|optical)
    run_01
    ;;
  02|2|md|markdown|notes)
    run_02
    ;;
  03|3|tex|latex|preambles|filter)
    run_03
    ;;
  04|4|tikz|diagrams)
    run_04
    ;;
  05|5|typst|typ)
    run_05
    ;;
  06|6|render|workers|batch)
    run_06
    ;;
  07|7|repl|ai|nvim|neovim)
    run_07
    ;;
  all)
    run_01; pause_if_tty
    run_02; pause_if_tty
    run_03; pause_if_tty
    run_04; pause_if_tty
    run_05; pause_if_tty
    run_06
    printf '\n\033[1;32mTour complete!\033[0m Try Chapter 07 interactively: ./examples/tour.sh 07\n'
    ;;
  *)
    echo "tour.sh: unknown chapter '$CHAPTER' (run --list to see options)" >&2
    exit 2
    ;;
esac
