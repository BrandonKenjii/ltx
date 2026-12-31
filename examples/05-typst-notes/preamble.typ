// Shared course-level Typst preamble for `examples/05-typst-notes/`.
// Any `.typ` note inside `week01/`, `week02/`, etc. inherits these definitions
// automatically in `ltx -m`, `ltx -f`, PDF export (`-o out.pdf`), and `ltx.nvim`!

#let RR = math.bb[R]
#let CC = math.bb[C]
#let EE = math.bb[E]
#let PP = math.bb[P]
#let Var = math.op("Var")
#let Cov = math.op("Cov")
#let inner(u, v) = $chevron.l #u, #v chevron.r$
#let vecnorm(v) = $norm(#v)$
#let pdv(f, x) = $(diff #f) / (diff #x)$
