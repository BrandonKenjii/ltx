// Week 01 Typst Note — automatically inherits the shared parent course preamble!
// Try:
//   ltx -m examples/05-typst-notes/week01/linear_algebra.typ
//   ltx -f examples/05-typst-notes/week01/linear_algebra.typ
//   ltx -m -o /tmp/linear_algebra.pdf examples/05-typst-notes/week01/linear_algebra.typ

// Local note-specific macros (lifted automatically alongside the shared parent preamble)
#let proj(u, y) = $inner(#y, #u) / inner(#u, #u) #u$
#let diag = math.op("diag")

= Week 01: Inner Products & Spectral Decomposition

== Inherited Shared Macros & Baseline Alignment

Notice how this note uses `RR`, `CC`, `inner(u, v)`, and `vecnorm(v)` directly from the shared parent course preamble without any manual import!
Inline Typst equations sit flush on the baseline: let $u, v in RR^n$ with $inner(u, v) = sum_(i=1)^n u_i v_i$, norm $vecnorm(v) = sqrt(inner(v, v))$, ratio $1:2$, and check $2 + 2 = 4$ (while currency like \$5 and \$1,000 remains literal).

== Numbered Display Equations & Cross-References

Using our local `#let proj(u, y)` macro, the orthogonal projection of $y$ onto $u$ is:

$ hat(y) = proj(u, y) $ <eq:projection>

Every real symmetric matrix $A = A^T in RR^(n times n)$ admits an orthogonal diagonalization:

$ A = Q Lambda Q^T, quad Lambda = diag(lambda_1, dots, lambda_n) $ <eq:spectral>

Combine @eq:projection and @eq:spectral to project onto each eigenspace independently.

== Highlights & Comment Handling

- *Bold text*, _italic text_, and `inline code` render cleanly in `ltx -m`.
- Single-line comments like `// $x = 123$` are dimmed and never compiled as math.
+ Edit this note alongside `ltx -m --watch` for instant terminal reloads.
+ Export to PDF with `ltx -m -o /tmp/linear_algebra.pdf`.

/* Multi-line block comment:
   Nothing inside here ($a + b = c$) is ever scanned or rendered as math! */
