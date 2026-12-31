---
title: Local Images & Inline Math Together
tags: [images, png, markdown, texmd]
---

`ltx` scans local image paths (`.png`, `.jpg`, `.jpeg`, `.webp`) outside fenced code blocks and renders them directly via the Kitty graphics protocol alongside your equations.

## 1. Standard Markdown Image Syntax (Replaces In Place)

Here is the rounded Basel problem card exported from `ltx --card`:

![Basel problem card](../../assets/card.png)

Notice it sits cleanly next to live-rendered LaTeX:
$$
\zeta(2) = \sum_{n=1}^\infty \frac{1}{n^2} = \frac{\pi^2}{6}
$$

## 2. Markdown Links & Bare Paths (Appended Below the Line)

When an image is referenced as a regular link or bare path, `ltx` keeps the text line intact and appends the rendered preview right below it:

- Link reference: [direct terminal screenshot](../../assets/direct.png)
- Backtick path: `../../assets/card.png`

## 3. Fenced Code Blocks Stay Untouched

```markdown
![This image path inside a code fence is never rendered](../../assets/card.png)
```
