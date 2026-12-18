# ltx

Theme-synced inline LaTeX renderer for [Kitty](https://sw.kovidgoyal.net/kitty/) using the Kitty graphics protocol. A single executable Python script provides three entrypoints selected by `argv[0]` (or flags): `ltx`, `texcat`, and `texmd`.

## Features

- **Fast rendering:** batched `latex` with a precompiled `.fmt` format file and `dvipng --truecolor`
- **Baseline-aligned inline math:** uses `dvipng --depth` metrics so inline equations sit naturally in terminal lines (tall spans such as matrices auto-promote)
- **Rich LaTeX fallback:** automatically switches to `pdflatex` + Ghostscript (`gs`) for `tikz`, `tikz-cd`, `cancel`, color macros, and box transform commands (such as `\rotatebox`, `\scalebox`, and `\resizebox`)
- **Persistent disk cache:** caches compiled PNGs and `.fmt` files in `~/.cache/ltx/`, keyed by expression, foreground color, DPI, preamble, and mode
- **Smart scanning:** handles `$...$`, `\(...\)`, `$$...$$`, `\[...\]`, and standard math environments while skipping fenced code blocks, inline code spans, escaped `\$`, and currency like `$5`
- **Theme sync:** reads colors from `~/.config/theme/current` (when present) or falls back to built-in defaults; override with `--fg` and `--bg`
- **PNG export & clipboard:** save high-DPI (300 DPI default) transparent or rounded theme-colored card PNGs to a file or clipboard
- **Safe by default:** runs TeX with `-no-shell-escape`, `openin_any=p`, `openout_any=p`, Ghostscript with `-dSAFER`, and blocks dangerous TeX primitives (such as `\write18`, `\input`, `\include`, `\catcode`, and LuaTeX escapes)

## Requirements

- **Terminal:** Kitty (or another terminal supporting the Kitty graphics protocol; non-Kitty terminals pass plain text through unless `--force` is used, and PNG export `-o`/`-c` works anywhere)
- **Python:** Python 3.9+ with [Pillow](https://python-pillow.org/) (`PIL`)
- **TeX Live (core):** `latex`, `dvipng`, and packages `amsmath`, `amssymb`, `amsfonts`, `mathtools`, `bm`, `preview`, `varwidth`
- **Optional — rich diagrams/color:** `pdflatex`, Ghostscript (`gs`), and packages `standalone`, `xcolor`, `cancel`, `tikz`, `tikz-cd`
- **Optional — Markdown (`texmd`):** `glow` (falls back to plain `texcat`-style rendering if unavailable)
- **Optional — clipboard (`-c` / `:copy` / `:card`):** `wl-copy` (Wayland) or `xclip` (X11)

## Installation

Run `install.sh` from the repository root to symlink `ltx`, `texcat`, and `texmd` into `~/.local/bin`:

```sh
./install.sh
```

Options:

- `./install.sh --bin-dir /path/to/bin` — install into a custom directory (also honors `BIN_DIR`)
- `./install.sh --uninstall` — remove symlinks that point to this repository's `ltx`

Existing non-symlink files at the target paths are backed up before replacing. Make sure the target directory is on your `PATH`.

## Usage

### Direct rendering & export (`ltx`)

```sh
ltx '\int_0^\infty e^{-x^2}\,dx = \frac{\sqrt{\pi}}{2}'
ltx 'Let $R/I \cong S$ be a ring isomorphism.'
ltx -o integral.png '\int_0^1 x^2\,dx = \frac{1}{3}'
ltx --card --copy '\sum_{n=1}^\infty \frac{1}{n^2} = \frac{\pi^2}{6}'
```

### Interactive REPL (`ltx`)

Run `ltx` with no arguments on a TTY (or pass `-r` / `--repl`):

```sh
ltx
```

REPL commands: `:d` (display mode), `:i` (inline mode), `:scale N` (0.3–4.0), `:fg #hex`, `:copy`, `:card`, `:save FILE`, `:clear`, `:help`, `:q` (also `:quit` / `:exit`).

### Stream & file filter (`texcat` / `ltx -f`)

```sh
texcat notes.md
texcat paper.tex
cmd | texcat
cmd | ltx
```

### Markdown viewer (`texmd` / `ltx -m`)

Formats Markdown with `glow` and renders embedded LaTeX inline via Kitty graphics:

```sh
texmd notes.md
```

### Overlay mode (`ltx --overlay`)

Reads stdin (preserving ANSI formatting), renders embedded math, and waits for `q`, `Esc`, `Enter`, `Ctrl+C`, or `Ctrl+D` while keeping Kitty scrollback usable.

### CLI options

| Flag | Description |
| --- | --- |
| `-f`, `--filter` | Filter mode: render embedded math in files or stdin (`texcat`) |
| `-m`, `--md` | Render Markdown via `glow` with embedded math (`texmd`) |
| `-r`, `--repl` | Start interactive LaTeX REPL |
| `--overlay` | Kitty overlay viewer (reads stdin, waits to close) |
| `-d`, `--display` | Force display-style math for a direct expression |
| `-i`, `--inline` | Force inline-style math for a direct expression |
| `--fg HEX` | Foreground hex color (default: active theme `FG` or built-in default) |
| `--bg HEX` | Background hex color (default: transparent) |
| `--card` | With `--copy`/`--out`, render on a rounded theme-colored card |
| `-s`, `--scale N` | Size multiplier relative to terminal cell height (default: `1.0`) |
| `--dpi N` | Explicit DPI (overrides automatic cell-height scaling) |
| `--center` | Center display equations horizontally |
| `--indent N` | Left indent in columns for display equations (default: `2`) |
| `-w`, `--width N` | Wrap width for `texmd` (default: terminal width up to `110`) |
| `-p`, `--preamble FILE` | Additional LaTeX macro preamble file |
| `--tex` | Extract macros and body from `\begin{document}...\end{document}` |
| `-o`, `--out FILE` | Save rendered PNG of a direct expression to `FILE` |
| `-c`, `--copy` | Copy rendered PNG of a direct expression to clipboard |
| `--force` | Emit Kitty graphics sequences even if stdout is not a TTY |
| `--strict` | Report LaTeX compile errors in filter mode |
| `--no-cache` | Bypass cached PNGs |
| `--rebuild-fmt` | Rebuild the precompiled LaTeX `.fmt` file |
| `--clear-cache` | Delete `~/.cache/ltx` (cached PNGs, format files, and REPL history) |

## Configuration

- **Custom macros:** Place reusable macros in `~/.config/ltx/preamble.tex` (or pass `-p FILE`). When filtering `.tex` files (or passing `--tex`), macros and body are extracted automatically around `\begin{document}...\end{document}`.
- **Theme sync:** If `~/.config/theme/current` contains a theme slug `<slug>`, `ltx` reads `FG`, `BG`, `ACCENT`, `FG_DARK`, and `BG_SELECTED` from `~/.config/theme/themes/<slug>.conf` (`KEY="#rrggbb"` format).
- **Cache & history:** Stored under `~/.cache/ltx/` (`img/`, `fmt/`, and `history`).

## Optional Integrations

### Kitty (`~/.config/kitty/kitty.conf`)

Preview math from the visible screen or last command output in a Kitty overlay:

```conf
map ctrl+shift+m launch --type=overlay --title "LaTeX Preview" --stdin-source=@screen --stdin-add-formatting sh -c 'exec "${HOME}/.local/bin/ltx" --overlay'
map ctrl+shift+alt+m launch --type=overlay --title "LaTeX Preview" --stdin-source=@last_cmd_output --stdin-add-formatting sh -c 'exec "${HOME}/.local/bin/ltx" --overlay'
```

### Zsh (`~/.zshrc`)

Preview LaTeX on the current command line with `Alt+L` without executing it:

```zsh
if command -v ltx >/dev/null 2>&1; then
    _ltx_preview_widget() {
        [[ -n "${BUFFER// /}" ]] || return 0
        zle -I
        ltx -- "$BUFFER"
        zle reset-prompt
    }
    zle -N _ltx_preview_widget
    bindkey '^[l' _ltx_preview_widget
fi
```
