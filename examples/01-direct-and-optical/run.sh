#!/usr/bin/env bash
# Showcase of direct `ltx` CLI flags: display/inline, prose, fonts, alignment, colors, scale.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/../.." && pwd)"
export PATH="$PATH:$REPO_ROOT/tools/ltx/bin:$REPO_ROOT/tools/ltx-render/bin:$REPO_ROOT/tools/tikz/bin"

printf '\033[1m1. Terminal font & optical profile (`ltx --font-info`)\033[0m\n'
ltx --font-info

printf '\n\033[1m2. Display equation (centered by default)\033[0m\n'
ltx '\int_0^\infty e^{-x^2}\,dx = \frac{\sqrt{\pi}}{2}'

printf '\n\033[1m3. Left-indented display equation (`--no-center --indent 4`)\033[0m\n'
ltx --no-center --indent 4 '\sum_{n=1}^\infty \frac{1}{n^2} = \frac{\pi^2}{6}'

printf '\n\033[1m4. Mixed prose with baseline-aligned inline math & literal currency\033[0m\n'
ltx 'Let $R/I \cong S$ with $x_0 = 1/2$; $2 + 2 = 4$, while $5 and $10 stay plain text.'

printf '\n\033[1m5. Forced inline (`-i`) vs scaled display (`-s 1.35`)\033[0m\n'
ltx -i '\lim_{h \to 0} \frac{f(x+h) - f(x)}{h}'
ltx -s 1.35 '\nabla \cdot \mathbf{E} = \frac{\rho}{\varepsilon_0}'

printf '\n\033[1m6. Custom foreground/background colors (`--fg` / `--bg`)\033[0m\n'
ltx --fg '#8ec07c' --bg '#1e2326' 'e^{i\pi} + 1 = 0'

printf '\n\033[1m7. Math font presets (`--font cm`, `--font euler`, `--font sfmath`)\033[0m\n'
for fnt in cm euler sfmath; do
  printf '  --font %s:\n' "$fnt"
  ltx --no-center --indent 4 --font "$fnt" '\mathcal{F}\{f\}(\xi) = \int_{-\infty}^{\infty} f(x)\,e^{-2\pi i x \xi}\,dx'
done

printf '\n\033[1m8. Direct LaTeX environment (`align*`)\033[0m\n'
ltx '\begin{align*}
  \sin^2\theta + \cos^2\theta &= 1 \\
  1 + \tan^2\theta &= \sec^2\theta
\end{align*}'
