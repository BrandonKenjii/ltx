#!/usr/bin/env bash
# Emits ANSI-colored derivation output with embedded LaTeX.
# Pipe into `texcat` (inline stream) or `ltx --overlay` (Kitty overlay viewer):
#   ./examples/03-latex-and-preambles/ansi_stream_demo.sh | texcat
#   ./examples/03-latex-and-preambles/ansi_stream_demo.sh | ltx --overlay
set -euo pipefail

BOLD=$'\033[1m'
GREEN=$'\033[32m'
CYAN=$'\033[36m'
YELLOW=$'\033[33m'
DIM=$'\033[2m'
RST=$'\033[0m'

printf '%s%s[solver]%s Starting symbolic Gaussian integral verification\n' "$BOLD" "$CYAN" "$RST"
printf '%sStep 1:%s Square the integral $I = \\int_{-\\infty}^{\\infty} e^{-x^2}\\,dx$:\n' "$YELLOW" "$RST"
printf '\n'
printf '$$I^2 = \\iint_{\\mathbb{R}^2} e^{-(x^2 + y^2)}\\,dx\\,dy$$\n'
printf '\n'
printf '%sStep 2:%s Switch to polar coordinates ($x = r\\cos\\theta$, $y = r\\sin\\theta$, Jacobian $r$):\n' "$YELLOW" "$RST"
printf '\n'
printf '$$I^2 = \\int_0^{2\\pi} d\\theta \\int_0^{\\infty} r e^{-r^2}\\,dr = 2\\pi \\cdot \\frac{1}{2} = \\pi$$\n'
printf '\n'
printf '%s%s[PASS]%s Result confirmed: $I = \\sqrt{\\pi}$ (tolerance $\\epsilon < 10^{-12}$, cost $0).\n' "$BOLD" "$GREEN" "$RST"
printf '%sTip: pipe this script into `ltx --overlay` to view in a dismissible Kitty overlay.%s\n' "$DIM" "$RST"
