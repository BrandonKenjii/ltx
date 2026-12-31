// Week 02 Typst Handout — demonstrates styled terminal viewing + printable PDF export.
// Try:
//   ltx -m examples/05-typst-notes/week02/probability_handout.typ
//   ltx -m --pager examples/05-typst-notes/week02/probability_handout.typ
//   ltx -m -o /tmp/probability_handout.pdf examples/05-typst-notes/week02/probability_handout.typ

#let Ndist(mu, sig) = $cal(N)(#mu, #sig^2)$

= Week 02: Probability Distributions & Limit Theorems

== Expectation, Variance & Covariance

For square-integrable random variables $X, Y$ taking values in $RR$, we use `EE`, `PP`, `Var`, and `Cov` inherited automatically from the parent course preamble:

$ Var(X) = EE[(X - EE[X])^2] = EE[X^2] - (EE[X])^2 $ <eq:variance>

For a sum of random variables, bilinearity gives:

$ Var(X + Y) = Var(X) + Var(Y) + 2 Cov(X, Y) $ <eq:var-sum>

When $X$ and $Y$ are independent, $Cov(X, Y) = 0$ and @eq:var-sum reduces to simple additivity.

== Gaussian Density & Central Limit Theorem

A normal variable $X tilde Ndist(mu, sigma)$ has probability density:

$ f_X(x) = 1 / (sigma sqrt(2 pi)) exp(- (x - mu)^2 / (2 sigma^2)) $ <eq:normal-pdf>

Let $X_1, dots, X_n$ be i.i.d. with mean $mu$ and variance $sigma^2 > 0$ from @eq:variance. The standardized sample mean $Z_n = sqrt(n) (overline(X)_n - mu) / sigma$ converges in distribution to the standard normal @eq:normal-pdf:

$ lim_(n -> oo) PP(Z_n <= z) = 1 / sqrt(2 pi) integral_(-oo)^z e^(-t^2 / 2) dif t $ <eq:clt>

== Key Takeaways

- Variance identity @eq:variance and additivity @eq:var-sum hold without assuming normality.
- By @eq:clt, averages of $n$ independent observations shrink standard error as $sigma / sqrt(n)$.
+ Generate a clean printable handout with `ltx -m -o /tmp/probability_handout.pdf examples/05-typst-notes/week02/probability_handout.typ`.
+ Inspect the rendered note in Neovim with `:LtxToggle`, `:LtxSplit`, or `:LtxTypst`.
