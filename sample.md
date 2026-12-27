---
title: Complex Numbers & Spectral Theory (Sample Note)
course: MATH 240
date: 2026-12-27
tags: [complex-analysis, linear-algebra, ltx-demo]
---

Welcome to the `ltx` note-taking sample! Open this file with:

- `ltx -m sample.md` (rendered Markdown with `glow` + inline math)
- `ltx -m --pager sample.md` (scrollable, searchable, resize-safe pager)
- `ltx -m --watch sample.md` (live-reload on save)
- `ltx -f sample.md` (filter mode)
- Neovim: open `sample.md` and run `:LtxToggle` or `:LtxSplit`

> [!NOTE] Currency vs. Numeric Math
> Inline math starting with a number works seamlessly: wait, does $1 = -1$? No, $i^2 = -1$!
> Ratios like $1:2$, lists like $1, 2$ and $1, x, y$, and sums like $2 + 2 = 4$ all render—while
> currency such as $5, $5 and $10, or $1,000 remains plain text.

## 1. Definitions, Theorems & Cross-References

> [!DEFINITION] Complex Number
> A complex number has the form $z = a + bi$ where $a, b \in \mathbb{R}$ and $i^2 = -1$.
> Its modulus is $|z| = \sqrt{a^2 + b^2}$.

Recall Euler's formula in equation \eqref{eq:euler}:

$$
e^{i\theta} = \cos\theta + i\sin\theta \label{eq:euler}
$$

Setting $\theta = \pi$ in \eqref{eq:euler} gives the classic identity \eqref{eq:identity}:

$$
e^{i\pi} + 1 = 0 \label{eq:identity}
$$

> [!THEOREM] Spectral Theorem
> Every real symmetric matrix $A = A^\top \in \mathbb{R}^{n \times n}$ is orthogonally diagonalizable:
> $$
> A = Q \Lambda Q^\top \label{eq:spectral}
> $$
> where $Q^\top Q = I$ and $\Lambda = \operatorname{diag}(\lambda_1, \dots, \lambda_n)$.

> [!PROOF] Idea
> Using \eqref{eq:spectral}, the eigenvalues of $A$ are real and eigenvectors corresponding to distinct eigenvalues are orthogonal. See [[Linear Algebra Overview|related note]] for the full induction.

> [!TIP] Span-Level Conceal in Neovim
> Try placing your cursor inside $a$ on this line containing $a$, $b$, and $c$—only $a$ reveals its raw source while $b$ and $c$ stay rendered!

> [!WARNING] Code Blocks Stay Untouched
> Inline code like `$1 = -1$` and `[[not-a-wikilink]]` is never transformed.

## 2. Number Systems Diagram (TikZ)

\begin{tikzpicture}[
  box/.style={draw=ltxborder, rounded corners=3pt, minimum width=1.1cm, minimum height=0.7cm, inner sep=4pt, text=ltxfg},
  arr/.style={-Stealth, thick, draw=ltxdim}
]
  \node[box] (N) at (0,0) {$\mathbb{N}$};
  \node[box] (Z) at (2.2,0) {$\mathbb{Z}$};
  \node[box] (Q) at (4.4,0) {$\mathbb{Q}$};
  \node[box] (R) at (6.6,0) {$\mathbb{R}$};
  \node[box, draw=ltxaccent, thick] (C) at (8.8,0) {$\mathbb{C}$};
  \draw[arr] (N) -- node[above, font=\scriptsize] {$x+3=1$} (Z);
  \draw[arr] (Z) -- node[above, font=\scriptsize] {$2x=1$} (Q);
  \draw[arr] (Q) -- node[above, font=\scriptsize] {$x^2=2$} (R);
  \draw[arr, draw=ltxaccent] (R) -- node[above, font=\scriptsize, text=ltxaccent] {$x^2=-1$} (C);
\end{tikzpicture}

## 3. Comparison Table

| Form | Formula | Notes |
| --- | --- | --- |
| Rectangular | $z = a + bi$ | Easy addition |
| Polar | $z = r e^{i\theta}$ | Easy multiplication |
| Identity | $e^{i\pi} = -1$ | From eq. \ref{eq:identity} |

## 4. Study Checklist

- [x] Verify inline math like $1 = -1$ and $2 + 2 = 4$ renders cleanly
- [x] Check that `\label` / `\eqref` resolves to (1), (2), (3)
- [ ] Run `:quiz sample.md` or `:cards sample.md` inside `ltx` REPL
- [ ] Review [[Eigenvalues#Applications]] before Friday
- [ ] Try resizing the terminal narrower to confirm the TikZ diagram stays intact
