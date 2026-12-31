---
title: Eigenvalues, Singular Value Decomposition & Matrix Norms
course: MATH 240
date: 2026-12-27
tags: [svd, eigenvalues, matrix-norms, study-notes]
---

> [!TIP] Try With Ask AI Study Commands
> Launch `ltx --ai` and run:
> - `:quiz examples/07-repl-ai-and-neovim/study_notes_for_ai.md`
> - `:cards examples/07-repl-ai-and-neovim/study_notes_for_ai.md`

## 1. Eigenvalues & Characteristic Polynomial

A scalar $\lambda \in \mathbb{C}$ is an eigenvalue of $A \in \mathbb{C}^{n \times n}$ with nonzero eigenvector $v$ if $Av = \lambda v$, equivalently:

$$
\det(A - \lambda I) = 0 \label{eq:charpoly}
$$

Key invariants of the spectrum $\{\lambda_1, \dots, \lambda_n\}$:

$$
\operatorname{tr}(A) = \sum_{i=1}^n \lambda_i, \qquad \det(A) = \prod_{i=1}^n \lambda_i
$$

## 2. Singular Value Decomposition (SVD)

Every matrix $A \in \mathbb{R}^{m \times n}$ of rank $r$ factors as:

$$
A = U \Sigma V^\top = \sum_{i=1}^r \sigma_i u_i v_i^\top \label{eq:svd}
$$

where $U \in \mathbb{R}^{m \times m}$ and $V \in \mathbb{R}^{n \times n}$ are orthogonal, and $\sigma_1 \ge \sigma_2 \ge \dots \ge \sigma_r > 0$ are the square roots of the nonzero eigenvalues of $A^\top A$.

## 3. Matrix Norms & Low-Rank Approximation

- **Spectral (operator 2-) norm:** $\|A\|_2 = \sigma_1$
- **Frobenius norm:** $\|A\|_F = \sqrt{\operatorname{tr}(A^\top A)} = \sqrt{\sum_{i=1}^r \sigma_i^2}$
- **Condition number (invertible $A$):** $\kappa_2(A) = \sigma_1 / \sigma_n$

> [!THEOREM] Eckart–Young–Mirsky Theorem
> Truncating \eqref{eq:svd} to its first $k < r$ terms, $A_k = \sum_{i=1}^k \sigma_i u_i v_i^\top$, yields the best rank-$k$ approximation to $A$ in both spectral and Frobenius norms:
> $$
> \|A - A_k\|_2 = \sigma_{k+1}, \qquad \|A - A_k\|_F = \sqrt{\sum_{i=k+1}^r \sigma_i^2}
> $$
