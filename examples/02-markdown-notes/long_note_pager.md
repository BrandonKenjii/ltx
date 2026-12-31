---
title: Fourier Series & the Heat Equation (Pager Tour)
course: MATH 312 — Partial Differential Equations
date: 2026-12-27
tags: [fourier, pde, heat-equation, pager]
---

> [!TIP] Pager Navigation Controls
> Open this file with `ltx -m --pager examples/02-markdown-notes/long_note_pager.md`:
> - `j` / `k` or `↓` / `↑`: scroll line-by-line
> - `d` / `u`: half-page down / up; `Space` / `b`: full page
> - `g` / `G`: jump to top / bottom
> - `/`: case-insensitive search (try `/Parseval` or `/eigenvalue`), then `n` / `N`
> - Resize your terminal window while inside the pager—everything reflows cleanly on `SIGWINCH`!
> - `q` or `Esc`: exit back to your shell

---

## 1. The One-Dimensional Heat Equation

Consider a thin homogeneous rod of length $L > 0$ with thermal diffusivity $\kappa > 0$ and Dirichlet boundary conditions held at zero temperature:

$$
\frac{\partial u}{\partial t} = \kappa \frac{\partial^2 u}{\partial x^2}, \qquad 0 < x < L,\; t > 0 \label{eq:heat}
$$

subject to boundary and initial conditions:

$$
u(0, t) = 0, \qquad u(L, t) = 0, \qquad u(x, 0) = f(x) \label{eq:bcs}
$$

## 2. Separation of Variables

Seek nontrivial separable solutions of the form $u(x, t) = X(x) T(t)$. Substituting into \eqref{eq:heat} and dividing by $\kappa X(x) T(t)$ separates the variables:

$$
\frac{T'(t)}{\kappa T(t)} = \frac{X''(x)}{X(x)} = -\lambda \label{eq:sep}
$$

where $\lambda \in \mathbb{R}$ is the separation constant. Equation \eqref{eq:sep} decouples into two ordinary differential equations:

1. **Temporal ODE:** $T'(t) + \kappa \lambda T(t) = 0$, giving $T(t) = e^{-\kappa \lambda t}$.
2. **Spatial Sturm–Liouville problem:** $X''(x) + \lambda X(x) = 0$ with $X(0) = X(L) = 0$.

> [!LEMMA] Eigenvalues of the Dirichlet Laplacian
> Only strictly positive $\lambda$ produce nontrivial solutions satisfying $X(0) = X(L) = 0$. The eigenvalues and eigenfunctions are:
> $$
> \lambda_n = \left(\frac{n\pi}{L}\right)^2, \qquad X_n(x) = \sin\!\left(\frac{n\pi x}{L}\right), \qquad n = 1, 2, 3, \dots \label{eq:eig}
> $$

> [!NOTE] Physical Meaning
> Higher modes ($n \gg 1$) have larger eigenvalues $\lambda_n \propto n^2$, so their amplitudes $e^{-\kappa \lambda_n t}$ decay exponentially faster than the fundamental mode $n = 1$. That is why diffusion instantaneously smooths sharp corners in $f(x)$ for any $t > 0$.

## 3. Orthogonality of Sine Modes

The eigenfunctions \eqref{eq:eig} form an orthogonal basis of $L^2([0, L])$:

$$
\int_0^L \sin\!\left(\frac{m\pi x}{L}\right)\sin\!\left(\frac{n\pi x}{L}\right) dx = \frac{L}{2}\,\delta_{mn} \label{eq:orth}
$$

By superposition, the formal series solution is:

$$
u(x, t) = \sum_{n=1}^\infty b_n \sin\!\left(\frac{n\pi x}{L}\right) \exp\!\left(-\kappa \frac{n^2 \pi^2}{L^2} t\right) \label{eq:sol}
$$

Setting $t = 0$ in \eqref{eq:sol} and projecting onto $X_m$ via \eqref{eq:orth} determines the Fourier sine coefficients:

$$
b_n = \frac{2}{L} \int_0^L f(x) \sin\!\left(\frac{n\pi x}{L}\right) dx \label{eq:bn}
$$

## 4. Worked Example: Uniform Initial Temperature

Suppose the rod starts at constant temperature $f(x) = T_0$ for $0 < x < L$. Evaluating \eqref{eq:bn}:

$$
b_n = \frac{2 T_0}{L} \int_0^L \sin\!\left(\frac{n\pi x}{L}\right) dx
    = \frac{2 T_0}{n\pi}\left(1 - (-1)^n\right)
    = \begin{cases}
        \dfrac{4 T_0}{n\pi}, & n \text{ odd}, \\[6pt]
        0, & n \text{ even}.
      \end{cases}
$$

Thus the temperature distribution for $t > 0$ is:

$$
u(x, t) = \frac{4 T_0}{\pi} \sum_{k=0}^\infty \frac{1}{2k+1} \sin\!\left(\frac{(2k+1)\pi x}{L}\right) \exp\!\left(-\kappa \frac{(2k+1)^2 \pi^2}{L^2} t\right)
$$

## 5. Energy Decay & Parseval's Identity

Define the thermal $L^2$ energy $E(t) = \frac{1}{2}\int_0^L u(x, t)^2\,dx$. Differentiating under the integral sign and integrating by parts using \eqref{eq:bcs}:

$$
\frac{dE}{dt} = \int_0^L u\,u_t\,dx = \kappa \int_0^L u\,u_{xx}\,dx = -\kappa \int_0^L (u_x)^2\,dx \le 0
$$

> [!THEOREM] Parseval's Identity for Sine Series
> At any time $t \ge 0$, the total energy equals the sum of modal energies:
> $$
> \frac{2}{L} \int_0^L |u(x, t)|^2\,dx = \sum_{n=1}^\infty |b_n|^2 \exp\!\left(-2\kappa \frac{n^2 \pi^2}{L^2} t\right) \label{eq:parseval}
> $$

Using \eqref{eq:parseval} at $t = 0$ with $f(x) = 1$ gives the celebrated odd-squares sum:

$$
\sum_{k=0}^\infty \frac{1}{(2k+1)^2} = \frac{\pi^2}{8}
$$

## 6. Summary Comparison of Boundary Conditions

| Boundary Condition | Eigenfunctions $X_n(x)$ | Eigenvalues $\lambda_n$ | Zero Mode? |
| --- | --- | --- | --- |
| Dirichlet ($u=0$) | $\sin(n\pi x/L)$ | $(n\pi/L)^2$, $n \ge 1$ | No |
| Neumann ($u_x=0$) | $\cos(n\pi x/L)$ | $(n\pi/L)^2$, $n \ge 0$ | Yes ($n=0$) |
| Periodic | $e^{2\pi i n x / L}$ | $(2\pi n / L)^2$, $n \in \mathbb{Z}$ | Yes ($n=0$) |

## 7. Review Tasks

- [x] Derive separation of variables \eqref{eq:sep} and eigenfunctions \eqref{eq:eig}
- [x] Verify Parseval's identity \eqref{eq:parseval}
- [ ] Repeat the derivation for insulated (Neumann) ends
- [ ] Test `/` search inside `--pager` (try searching for `Sturm` or `Parseval`)
