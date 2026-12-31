---
title: Rich TeX, Colors, Cancellations & Unicode Math
tags: [rich-tex, cancel, xcolor, unicode]
---

Expressions using `cancel`, `xcolor` (with `dvipsnames` and `svgnames` preloaded), or box transforms automatically route through the precompiled `pdflatex` rich pipeline—no extra flags required.

## 1. Cancellations (`cancel`, `bcancel`, `xcancel`, `cancelto`)

Simplifying a rational function by canceling common factors:

$$
\frac{\cancel{(x - 2)}(x + 3)}{\cancel{(x - 2)}(x + 1)} = \frac{x + 3}{x + 1}, \qquad
\lim_{x \to 0} \left( \cancelto{0}{\frac{x^2}{1 + x}} + \cos x \right) = 1
$$

Comparing all four cancel styles: $\cancel{a}$, $\bcancel{b}$, $\xcancel{c}$, and $\cancelto{0}{\epsilon}$.

## 2. Semantic Color Highlighting (`xcolor`)

Color-coded integration by parts using preloaded `svgnames` / `dvipsnames`:

$$
\int \textcolor{CornflowerBlue}{u}\, \textcolor{MediumSeaGreen}{dv}
  = \textcolor{CornflowerBlue}{u}\textcolor{DarkOrange}{v}
  - \int \textcolor{DarkOrange}{v}\, \textcolor{IndianRed}{du}
$$

Color-coded Bayes' theorem with boxed highlight:

$$
\textcolor{MediumSeaGreen}{P(A \mid B)}
  = \frac{\textcolor{CornflowerBlue}{P(B \mid A)}\,\textcolor{DarkOrange}{P(A)}}{\textcolor{MediumPurple}{P(B)}}
$$

Framed color callout boxes (`\fcolorbox`):

$$
\fcolorbox{CornflowerBlue}{MidnightBlue}{\textcolor{White}{$\; E^2 = (pc)^2 + (m_0 c^2)^2 \;$}}
$$

## 3. Box Transforms (`\scalebox`, `\rotatebox`, `\reflectbox`)

$$
\scalebox{1.35}{$\oint_{\partial \Sigma} \mathbf{E} \cdot d\mathbf{l}$}
  \quad \text{and} \quad
\rotatebox{12}{\textcolor{DarkOrange}{$\Delta x\,\Delta p \ge \frac{\hbar}{2}$}}
$$

## 4. Unicode Math Symbol Auto-Mapping

Even Unicode operators inside `$...$` compile cleanly in the fast `latex` + `dvipng` path:

- Quantifiers and set theory: $∀ x ∈ A, ∃ y ∈ B ⇒ x ≤ y,\; x ≠ y$
- Limits and infinity: $\lim_{n → ∞} (1 + 1/n)^n ≈ 2.71828$, $a × b · c ± d$
- Equivalence and subsets: $A ⊆ B ⇔ A ∪ B ≡ B$, $A ∩ ∅ = ∅$
