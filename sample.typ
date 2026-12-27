// Sample Typst lecture note for `ltx` and `ltx.nvim`
// Try:
//   ltx -m sample.typ
//   ltx -m --pager sample.typ
//   ltx -m --watch sample.typ
//   ltx -m -o sample.pdf sample.typ
//   ltx -f sample.typ
//   (In Neovim: :LtxToggle, :LtxSplit, or :LtxTypst)

#let RR = math.bb[R]
#let inner(u, v) = $chevron.l #u, #v chevron.r$

= Vector Spaces & Calculus (Typst Sample)

== Baseline-Aligned Inline Math

Notice how inline Typst equations sit flush on the text baseline:
does $1 = -1$? No! Fractions like $1/2 + x_i^2$ and sums like $2 + 2 = 4$ align cleanly
with surrounding prose, while currency like \$5 and \$10 or \$1,000 stays literal.

We also use the lifted `#let` macros above: $v in RR^n$ with inner product $inner(u, v)$.

== Numbered Display Equations

The Gaussian integral is given by:

$ integral_(-oo)^oo e^(-x^2) dif x = sqrt(pi) $ <eq:gauss>

And the Basel problem sums to:

$ sum_(n=1)^oo 1/n^2 = pi^2/6 $ <eq:basel>

Both @eq:gauss and @eq:basel resolve automatically in terminal previews and PDF export!

== Notes & Checklist

- *Bold emphasis*, _italic emphasis_, and `inline code` are styled in `ltx -m sample.typ`.
- Comments like `// comment $a = b$` and block comments are skipped by the math scanner.
+ Run `ltx -m -o sample.pdf sample.typ` to compile a printable PDF handout.
+ Edit this file while running `ltx -m --watch sample.typ` to see live reloads.

/* Multi-line block comment:
   Nothing here ($x = 999$) should be rendered as math! */
