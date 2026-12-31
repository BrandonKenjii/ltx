---
title: Inner Product Spaces & Orthogonal Projections
course: MATH 240 — Linear Algebra
author: Lecture 08
date: 2026-12-27
tags: [linear-algebra, inner-products, gram-schmidt, obsidian-notes]
---

> [!ABSTRACT] Overview
> This note demonstrates `texmd` (`ltx -m`) note-taking features: frontmatter cards, Obsidian callouts, numbered equations with `\eqref` / `\ref`, GFM tables with math, checkboxes, wikilinks, embedded TikZ, and currency-safe scanning.

## 1. Definitions & Callouts

> [!DEFINITION] Inner Product
> A real inner product on a vector space $V$ is a map $\langle \cdot, \cdot \rangle : V \times V \to \mathbb{R}$ satisfying symmetry, linearity in the first slot, and positive definiteness:
> $$
> \langle v, v \rangle \ge 0, \qquad \langle v, v \rangle = 0 \iff v = 0 \label{eq:posdef}
> $$
> The induced norm is $\|v\| = \sqrt{\langle v, v \rangle}$.

> [!THEOREM] Cauchy–Schwarz Inequality
> For all $u, v \in V$,
> $$
> |\langle u, v \rangle| \le \|u\|\,\|v\| \label{eq:cs}
> $$
> with equality if and only if $u$ and $v$ are linearly dependent.

> [!PROOF] Quadratic Discriminant
> For any $t \in \mathbb{R}$, positive definiteness \eqref{eq:posdef} gives:
> $$
> 0 \le \|u + tv\|^2 = \|v\|^2 t^2 + 2\langle u, v \rangle t + \|u\|^2
> $$
> A non-negative real quadratic has discriminant $\Delta = 4\langle u, v \rangle^2 - 4\|u\|^2\|v\|^2 \le 0$, yielding \eqref{eq:cs}.

> [!COROLLARY] Triangle Inequality
> Expanding $\|u + v\|^2$ and applying eq. \ref{eq:cs} yields $\|u + v\| \le \|u\| + \|v\|$.

> [!EXAMPLE] Standard vs. Weighted Inner Product
> In $\mathbb{R}^2$, $\langle u, v \rangle = u_1 v_1 + u_2 v_2$ gives ratio $1:2$ scaling when comparing $v = (1, 2)$ and $2v = (2, 4)$. Notice numeric math like $1 = -1$, $2 + 2 = 4$, and $1 < x < 2$ renders cleanly while prices like $5, $12.50, or $1,000 remain plain text!

## 2. Orthogonal Projection Geometry (Embedded TikZ)

The projection of $y$ onto $W = \operatorname{span}\{u\}$ minimizes $\|y - \hat{y}\|$:

$$
\hat{y} = \operatorname{proj}_u(y) = \frac{\langle y, u \rangle}{\langle u, u \rangle}\,u \label{eq:proj}
$$

\begin{tikzpicture}[scale=1.05, >=Stealth]
  \draw[thick, ltxdim] (-0.4, 0) -- (4.8, 0) node[right] {$W = \operatorname{span}\{u\}$};
  \draw[very thick, ->, ltxaccent] (0, 0) -- (3.1, 0) node[midway, below] {$\hat{y} = \operatorname{proj}_u(y)$};
  \draw[very thick, ->, CornflowerBlue] (0, 0) -- (3.1, 2.0) node[midway, above left] {$y$};
  \draw[thick, dashed, IndianRed, ->] (3.1, 0) -- (3.1, 2.0) node[midway, right] {$y - \hat{y} \perp W$};
  \draw[ltxdim] (2.86, 0) -- (2.86, 0.24) -- (3.1, 0.24);
\end{tikzpicture}

## 3. Common Inner Product Spaces

| Space $V$ | Inner Product $\langle f, g \rangle$ | Induced Norm $\|f\|$ | Notes |
| --- | --- | --- | --- |
| $\mathbb{R}^n$ | $\sum_{i=1}^n u_i v_i$ | $\sqrt{\sum_i u_i^2}$ | Euclidean |
| $\mathbb{C}^n$ | $\sum_{i=1}^n u_i \overline{v_i}$ | $\sqrt{\sum_i |u_i|^2}$ | Hermitian |
| $L^2([a,b])$ | $\int_a^b f(x)\overline{g(x)}\,dx$ | $\left(\int_a^b |f|^2\,dx\right)^{1/2}$ | Hilbert space |
| $M_{n \times n}(\mathbb{R})$ | $\operatorname{tr}(A^\top B)$ | $\|A\|_F$ | Frobenius |

## 4. Code Blocks & Wikilinks Stay Safe

> [!WARNING] Code Safety
> Backtick spans like `$\alpha + \beta$` and `[[Not A Link]]` are never transformed, and fenced code blocks stay verbatim:

```python
# Gram-Schmidt orthogonalization (fenced code block stays untouched)
def proj(u, v):
    # Price $5 and $x^2$ inside code are never rendered as math
    return (u @ v) / (u @ u) * u
```

Related notes: [[Gram-Schmidt Process]], [[Spectral Theorem#Orthogonal Diagonalization]], and [[Least Squares|Linear Least Squares Derivation]].

## 5. Study Checklist

- [x] Verify Cauchy–Schwarz \eqref{eq:cs} implies the triangle inequality
- [x] Confirm projection formula \eqref{eq:proj} satisfies $\langle y - \hat{y}, u \rangle = 0$
- [ ] Practice QR factorization on a $3 \times 2$ matrix
- [ ] Open `long_note_pager.md` with `ltx -m --pager` to test search & scroll
