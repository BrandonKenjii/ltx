---
title: Using an External Macro Preamble (`-p macros.tex`)
tags: [preamble, macros, texcat, texmd]
---

Run this note with `-p examples/03-latex-and-preambles/macros.tex`:

```sh
texmd  -p examples/03-latex-and-preambles/macros.tex examples/03-latex-and-preambles/uses_external_macros.md
texcat -p examples/03-latex-and-preambles/macros.tex examples/03-latex-and-preambles/uses_external_macros.md
```

## Hilbert Space & Probability Identities

Let $f, g \in L^2(\RR)$ and $A \in \RR^{n \times n}$. Using macros defined in `macros.tex`:

- Inner product and norm: $\inner{f}{g} = \int_{\RR} \overline{f(x)}\,g(x)\dd x$ and $\norm{f}_2 = \sqrt{\inner{f}{f}}$.
- Matrix invariants: $\Tr(A^\top A) = \norm{A}_F^2$ with $\rank(A) = \dim(\spn\{a_1, \dots, a_n\})$.
- Variance decomposition:

$$
\Var(X) = \EE[X^2] - (\EE[X])^2, \qquad \pdv{u}{t} = D\,\frac{\partial^2 u}{\partial x^2}
$$
