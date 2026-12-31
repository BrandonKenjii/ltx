# ltx

A modular collection of theme-synced LaTeX and TikZ tools built around a standalone LaTeX-to-PNG renderer (`ltx-render`). Each tool lives in its own directory under `tools/` with zero cross-tool Python imports; every tool that needs LaTeX rendering calls `ltx-render` as a separate external tool.

| Tool | Location | Role |
| --- | --- | --- |
| `ltx-render` | `tools/ltx-render/` | Standalone LaTeX → PNG converter (one-shot CLI, `--batch`, and persistent NDJSON `--worker`) |
| `ltx`, `texcat`, `texmd` | `tools/ltx/` | Kitty terminal direct viewer, REPL, overlay, stream/file filter, and `glow` Markdown viewer (calls `ltx-render`) |
| `tikz` | `tools/tikz/` | Dedicated TikZ/PGFPlots renderer, live watcher, multiline REPL, vector exporter, and `--worker` (calls `ltx-render` for incremental label slots) |
| `ltx.nvim` | `tools/ltx.nvim/` | Zero-dependency Neovim 0.10+ plugin (calls `ltx-render --worker` and `tikz --worker`) |

![ltx rendering a Gaussian integral, baseline-aligned inline math, and a tikz-cd commutative diagram in Kitty](assets/direct.png)

## Features

- **Fast rendering:** batched `latex` with a precompiled `.fmt` format file and `dvipng --truecolor`
- **Optical font & baseline matching:** detects the active terminal font (Kitty/Ghostty config, `LTX_TERM_FONT`, or `fc-match`) to measure x-height, cap-height, baseline ratio, and stroke weight; picks the closest installed TeX math font (or override with `--font`); applies subtle alpha-gamma stroke-weight compensation (leaving TikZ fills untouched unless `--weight` is set); and aligns inline math to the exact measured baseline inside a cell-height canvas in both the CLI and `ltx.nvim`
- **Rich LaTeX & TikZ rendering:** compiles `tikz`, `tikz-cd`, `pgfpicture`, `circuitikz`, `forest`, `pgfplots` (`axis`, etc.), `cancel`, color macros, and box transform commands via `pdflatex` + Ghostscript (`gs`) with a precompiled `pdflatex` `.fmt` cache (`arrows.meta`, `positioning`, `calc`, and `dvipsnames`/`svgnames` colors preloaded)
- **Dedicated `tikz` workflow:** render bare TikZ commands, `.tikz`/`.tex` files, or stdin; lift preamble directives (`\usetikzlibrary`, `\tikzset`, `\pgfplotsset`, `\definecolor`, `\colorlet`, allowlisted `\usepackage`); auto-adapt `black`/`white` to dark themes (or pass `--light` / `--raw-colors`); live-reload with `--watch`; sketch interactively in a multiline REPL; and export to PNG, SVG, or PDF
- **Persistent disk cache:** caches compiled PNGs and `.fmt` files in `~/.cache/ltx/`, keyed by expression, foreground color, DPI, preamble, and mode
- **Smart scanning:** handles `$...$`, `\(...\)`, `$$...$$`, `\[...\]`, and standard math environments while skipping fenced code blocks, inline code spans, escaped `\$`, and currency like `$5`
- **Theme sync:** reads colors from `~/.config/theme/current` (when present) or falls back to built-in defaults; override with `--fg` and `--bg`
- **Ask AI mode (`:ai` / `--ai`):** toggle Ask AI mode inside the `ltx` REPL (or pass `--ai`) to send questions to `agy`, `claude`, `gemini`, `codex`, `opencode`, or any custom CLI agent (`--ai-cmd` / `LTX_AI_CMD`) with multi-turn session continuity, instructing the agent to use TikZ (not HTML-to-PNG) for diagrams and rendering Markdown (`glow` or built-in ANSI fallback), LaTeX math (`ltx-render`), and TikZ diagrams (`tikz`) inline in the chat
- **PNG export & clipboard:** save high-DPI (300 DPI default) transparent or rounded theme-colored card PNGs to a file, or copy rendered output to the clipboard with `-c`/`--copy` across `ltx`, `texcat`, `texmd`, `--overlay`, and `tikz` (composite text + math PNGs for documents and mixed prose; terminal output continues rendering alongside copy)
- **Safe by default:** runs TeX with `-no-shell-escape`, `openin_any=p`, `openout_any=p`, Ghostscript with `-dSAFER`, and blocks dangerous TeX primitives (such as `\write18`, `\input`, `\include`, `\catcode`, and LuaTeX escapes)

## Requirements

- **Terminal:** Kitty (or another terminal supporting the Kitty graphics protocol; non-Kitty terminals pass plain text through unless `--force` is used, and PNG export `-o`/`-c` works anywhere)
- **Python:** Python 3.9+ with [Pillow](https://python-pillow.org/) (`PIL`)
- **TeX Live (core):** `latex`, `dvipng`, and packages `amsmath`, `amssymb`, `amsfonts`, `mathtools`, `bm`, `preview`, `varwidth`
- **Optional — rich diagrams/color & `tikz`:** `pdflatex`, Ghostscript (`gs`, or `pdftocairo`), and packages `standalone`, `xcolor`, `cancel`, `tikz`, `tikz-cd` (plus optional `pgfplots`, `circuitikz`, `forest`, `tikz-3dplot`, etc., auto-loaded when used)
- **Optional — SVG export (`tikz -o file.svg`):** `pdftocairo` or `dvisvgm`
- **Optional — Markdown (`texmd` / `--ai`):** `glow` (falls back to built-in theme-synced ANSI Markdown rendering if unavailable)
- **Optional — clipboard (`-c` / `:copy` / `:card`):** `wl-copy` (Wayland) or `xclip` (X11)

## Installation

Packaged installs (`pacman`, `apt`, and `make install`) install `ltx-render`, `ltx`, `texcat`, `texmd`, and `tikz` into `/usr/bin` (with manual pages under `man ltx-render` and `man ltx`, and isolated private package directories under `/usr/share/ltx/`) and automatically install the bundled `ltx.nvim` plugin into Neovim's system `packpath` (`/usr/share/nvim/site/pack/ltx/start/ltx.nvim`).

### Arch Linux (`pacman` / AUR)

**Option 1 — Hosted `pacman` repository (GPG-signed):**

Import and locally sign the repository key:

```sh
curl -fsSL https://brandonkenjii.github.io/ltx/pacman/ltx.asc | sudo pacman-key --add -
sudo pacman-key --lsign-key 869E7F93DA57F67B71985A226B0E2B748CE2228F
```

Add the `[ltx]` repository to `/etc/pacman.conf`:

```ini
[ltx]
SigLevel = Required DatabaseRequired
Server = https://brandonkenjii.github.io/ltx/pacman/any
```

Then install with `pacman`:

```sh
sudo pacman -Sy ltx
```

**Option 2 — AUR (`yay` / `paru`) or local `makepkg`:**

```sh
# Once published to AUR:
yay -S ltx      # or: paru -S ltx-git

# Or build directly from this repository:
cd packaging/aur/ltx-git && makepkg -si
```

You can also install a release package directly via `sudo pacman -U <url-to-ltx.pkg.tar.zst>` from [GitHub Releases](https://github.com/BrandonKenjii/ltx/releases).

### Debian / Ubuntu (`apt`)

**Option 1 — Hosted `apt` repository:**

```sh
sudo install -dm755 /etc/apt/keyrings
curl -fsSL https://brandonkenjii.github.io/ltx/apt/ltx.gpg | sudo tee /etc/apt/keyrings/ltx.gpg >/dev/null
echo "deb [signed-by=/etc/apt/keyrings/ltx.gpg] https://brandonkenjii.github.io/ltx/apt stable main" | sudo tee /etc/apt/sources.list.d/ltx.list
sudo apt update
sudo apt install ltx
```

**Option 2 — Direct `.deb` download or local build:**

```sh
# Download ltx_<version>-1_all.deb from GitHub Releases, then:
sudo apt install ./ltx_*_all.deb

# Or build the .deb locally from a checkout:
dpkg-buildpackage -us -uc -b
sudo apt install ../ltx_*_all.deb
```

### From source (`make` / `install.sh` / `pipx`)

System-wide or per-user install via `Makefile`:

```sh
sudo make install                  # installs to /usr/local
make install PREFIX="$HOME/.local" # per-user, no root
# Pass NVIM=0 to skip installing the bundled Neovim plugin
```

Or run `install.sh` from a git checkout to symlink `ltx-render`, `ltx`, `texcat`, `texmd`, and `tikz` into `~/.local/bin` (changes in the repo take effect immediately):

```sh
./install.sh
```

Options:

- `./install.sh --bin-dir /path/to/bin` — install into a custom directory (also honors `BIN_DIR`)
- `./install.sh --uninstall` — remove symlinks that point to this repository's tools

Existing non-symlink files at the target paths are backed up before replacing. Make sure the target directory is on your `PATH`. You can also install the full CLI suite with `pipx install .`, or install only the standalone renderer with `pipx install ./tools/ltx-render` (requires TeX Live and `dvipng` from your OS package manager).

## Usage

### Standalone LaTeX → PNG renderer (`ltx-render`)

`ltx-render` is a standalone, terminal-agnostic LaTeX-to-PNG tool used directly or called by other tools over CLI/NDJSON stdio:

```sh
ltx-render '\int_0^\infty e^{-x^2}\,dx = \frac{\sqrt{\pi}}{2}' -o integral.png
ltx-render --card --dpi 300 '\sum_{n=1}^\infty \frac{1}{n^2} = \frac{\pi^2}{6}' -o sum.png
ltx-render --json 'E = mc^2'                 # render to cache and print JSON metadata
echo 'E = mc^2' | ltx-render -o - > eq.png   # raw PNG bytes on stdout
ltx-render --worker                          # persistent NDJSON stdio worker
```

### Direct rendering & export (`ltx`)

```sh
ltx '\int_0^\infty e^{-x^2}\,dx = \frac{\sqrt{\pi}}{2}'
ltx 'Let $R/I \cong S$ be a ring isomorphism.'
ltx -o integral.png '\int_0^1 x^2\,dx = \frac{1}{3}'
ltx --card --copy '\sum_{n=1}^\infty \frac{1}{n^2} = \frac{\pi^2}{6}'
```

Exported card (`ltx --card -o sum.png '\sum_{n=1}^\infty \frac{1}{n^2} = \frac{\pi^2}{6}'`):

![Rounded theme-colored card PNG exported with ltx --card showing the Basel problem](assets/card.png)

### Interactive REPL & Ask AI (`ltx`)

Run `ltx` with no arguments on a TTY (or pass `-r` / `--repl`):

```sh
ltx
ltx --ai                              # start directly with Ask AI toggled on
ltx --ai 'Derive the Gaussian integral'   # one-shot Ask AI rendered in Kitty
ltx --ai --ai-cmd claude              # choose a specific CLI agent tool
```

REPL commands: `:ai` (toggle Ask AI mode on/off), `:ask QUESTION` (one-off AI question without toggling), `:d` (display mode), `:i` (inline mode), `:autocopy` (auto-copy each render to clipboard), `:scale N` (0.3–4.0), `:fg #hex`, `:copy`, `:card`, `:save FILE`, `:clear`, `:help`, `:q` (also `:quit` / `:exit`).

In Ask AI mode (`:ai`), prompts are forwarded to the active CLI agent (`agy` by default or whichever agent is detected from `LTX_AI_CMD`, active agent environment, or `PATH`: `agy`, `claude`, `gemini`, `codex`, `opencode`, or a custom command with optional `{prompt}` placeholder) with instructions to format prose in Markdown/LaTeX and author diagrams in TikZ (using internal `tikz` / `ltx-render` tools rather than HTML-to-PNG). Responses render Markdown (via `glow` or built-in ANSI fallback), inline/display LaTeX, and TikZ diagrams (compiled inline via the internal `tikz` worker) directly in the chat. AI subcommands: `:ai on|off`, `:ai tool CMD`, `:ai tools`, `:ai new`, `:ai continue`, `:ai resume ID`, `:ai status`, `:ai raw`, `:ai help`.

![Interactive ltx REPL rendering a Fourier transform, matrix, inline prose, and color-customized cancellation](assets/repl.png)

### Stream & file filter (`texcat` / `ltx -f`)

```sh
texcat notes.md
texcat -c notes.md          # render in terminal and copy composite PNG to clipboard
texcat paper.tex
cmd | texcat
cmd | ltx
```

![texcat rendering a LaTeX file with custom preamble macros and piped text while leaving $5 literal](assets/texcat.png)

### Markdown viewer (`texmd` / `ltx -m`)

Formats Markdown with `glow` and renders embedded LaTeX inline via Kitty graphics:

```sh
texmd notes.md
```

![texmd rendering a Markdown note with glow styling, inline and display math, and untouched code blocks](assets/texmd.png)

### TikZ renderer (`tikz` / `ltx -t`)

Renders bare TikZ commands, `.tikz`/`.tex` files, or stdin directly in Kitty. Theme colors are exposed as `ltxfg`, `ltxbg`, `ltxaccent`, `ltxdim`, and `ltxborder`, and explicit `black`/`white` are adapted for dark themes unless `--light` or `--raw-colors` is passed:

```sh
tikz '\draw[-Stealth, thick] (0,0) -- (2,0) -- (2,1.2);'
tikz diagram.tikz
tikz --lib shapes.geometric,decorations.pathreplacing flow.tikz
tikz --light paper-figure.tex
tikz --watch diagram.tikz
tikz -o figure.svg diagram.tikz
tikz --card --copy diagram.tikz
```

Run `tikz` with no arguments on a TTY for a multiline interactive REPL (automatically buffering unclosed `\begin{...}` and `{...}` blocks). REPL commands: `:lib LIBS`, `:libs`, `:fg #hex`, `:bg #hex|none`, `:light`, `:scale N`, `:border PT`, `:save FILE` (`.png`/`.svg`/`.pdf`), `:copy`, `:card`, `:show`, `:clear`, `:help`, `:q`.

![tikz rendering a bare snippet, a pgfplots curve, and a circuitikz diagram in Kitty](assets/tikz.png)

### Overlay mode (`ltx --overlay`)

Reads stdin (preserving ANSI formatting), renders embedded math, and waits for `q`, `Esc`, `Enter`, `Ctrl+C`, or `Ctrl+D` while keeping Kitty scrollback usable.

![ltx overlay viewer displaying ANSI-formatted output with rendered equations and footer bar](assets/overlay.png)

### Neovim plugin (`ltx.nvim`)

This repository also ships a zero-dependency Neovim 0.10+ plugin (`tools/ltx.nvim/`, with root `plugin/` and `lua/` compatibility symlinks) that communicates directly with persistent `ltx-render --worker` (LaTeX) and `tikz --worker` (TikZ) processes and displays PNGs via the Kitty graphics protocol (using Unicode placeholders on Kitty/Ghostty, `tmux` passthrough when applicable, chunked transfer over SSH, and a direct fallback where placeholders are unsupported). Requires `termguicolors`.

It supports floating previews, inline buffer rendering, and a live side-by-side rendered split pane.

Install with [`lazy.nvim`](https://github.com/folke/lazy.nvim):

```lua
{
  dir = vim.fn.expand("~/Projects/ltx/tools/ltx.nvim"), -- or ~/Projects/ltx
  name = "ltx.nvim",
  main = "ltx",
  cmd = { "Ltx", "LtxTikz", "LtxTypst", "LtxToggle", "LtxSplit", "LtxSplitToggle", "LtxSplitStop", "LtxMode", "LtxClear", "LtxClose", "LtxRestart" },
  opts = {
    -- render_cmd = { "ltx-render", "--worker" },
    -- tikz_cmd = { "tikz", "--worker" },
    -- inline = { auto = false }, -- opt-in; set `image.math.enabled = false` in snacks.nvim to avoid duplicates
    -- split = { position = "right", width = 0.5, sync_scroll = true },
  },
}
```

Commands:

- `:Ltx [expr]` (also `:'<,'>Ltx`, add `!` to pin) — preview an expression, visual selection, or the LaTeX/TikZ/fenced block/PNG (`file://...png` or Markdown image) under the cursor. Inside the float: `q`/`Esc` close, `p` pin/unpin, `y` yank path.
- `:LtxTikz [code]` (also `:'<,'>LtxTikz`, add `!` to pin) — preview bare TikZ or a diagram environment/buffer.
- `:LtxToggle` — toggle inline rendering in the current buffer (hides each image while the cursor is on its lines; closes side-by-side split if open).
- `:LtxSplit [right|below]` / `:LtxSplitToggle [right|below]` / `:LtxSplitStop` — open, toggle, or close a live side-by-side rendered view of the current buffer (add `!` for `below`; keeps the editable source buffer unconcealed and syncs edits/scroll; closes inline mode if open). Inside the split pane: `i`/`m` switch to inline, `s` toggle `right`/`below`, `r` refresh, `Enter` focus source, `q` close.
- `:LtxMode inline|split|off` — switch the current buffer between `inline`, `split` (`side-by-side`), and `off`.
- `:LtxClear` (add `!` for all buffers) — clear inline rendering and close side-by-side split(s).
- `:LtxClose` / `:LtxRestart` / `:checkhealth ltx` — close preview float, restart the background `ltx --worker` process, or verify setup.

### CLI options

| Flag | Description |
| --- | --- |
| `-f`, `--filter` | Filter mode: render embedded math in files or stdin (`texcat`) |
| `-m`, `--md` | Render Markdown via `glow` with embedded math (`texmd`) |
| `-t`, `--tikz` | Render TikZ snippets, `.tikz`/`.tex` files, or stdin (`tikz`) |
| `-r`, `--repl` | Start interactive LaTeX/TikZ REPL |
| `--ai` | Start REPL with Ask AI mode toggled on, or ask a one-shot question when prompt inputs/stdin are provided |
| `--ai-cmd CMD` | CLI agent command for Ask AI mode (`agy`, `claude`, `gemini`, `codex`, `opencode`, or custom command with optional `{prompt}`; default: `LTX_AI_CMD` or auto-detect) |
| `--ai-continue` | With `--ai`, continue the agent's most recent conversation |
| `--ai-resume ID` | With `--ai`, resume a specific agent conversation/session ID |
| `--overlay` | Kitty overlay viewer (reads stdin, waits to close) |
| `--worker` | Run as a persistent stdio NDJSON render worker (`ltx-render --worker`, `tikz --worker`, or legacy `ltx --worker` proxy) |
| `-d`, `--display` | Force display-style math for a direct expression |
| `-i`, `--inline` | Force inline-style math for a direct expression |
| `--fg HEX` | Foreground hex color (default: active theme `FG` or built-in default) |
| `--bg HEX` | Background hex color (default: transparent) |
| `--light` | With `tikz`, render on a white background with dark foreground |
| `--raw-colors` | With `tikz`, keep explicit `black`/`white` colors unchanged on dark themes |
| `--lib LIBS` | With `tikz`, comma-separated TikZ libraries to load (repeatable) |
| `--border PT` | With `tikz`, standalone border padding in pt (default: `4`) |
| `--watch` | With `tikz`, watch input file(s) and re-render in place on save |
| `--card` | With `--copy`/`--out`, render on a rounded theme-colored card |
| `-s`, `--scale N` | Size multiplier relative to terminal cell height (default: `1.0`) |
| `--dpi N` | Explicit DPI (overrides automatic cell-height scaling) |
| `--font NAME` | Math font preset (`auto`, `cm`, `mlmodern`, `stix2`, `newpx`, `mathpazo`, `newtx`, `mathptmx`, `euler`, `sfmath`, `sansmath`) |
| `--weight N` | Optical stroke-weight compensation (`0.7`–`2.0`; default: auto from terminal font) |
| `--no-optical` | Disable optical font/size/weight matching and measured baseline alignment |
| `--font-info` | Print detected terminal font metrics, available math fonts, and exit |
| `--center` | Center display equations horizontally |
| `--indent N` | Left indent in columns for display equations (default: `2`) |
| `-w`, `--width N` | Wrap width for `texmd` (default: terminal width up to `110`) |
| `-p`, `--preamble FILE` | Additional LaTeX macro preamble file |
| `--tex` | Extract macros and body from `\begin{document}...\end{document}` |
| `-o`, `--out FILE` | Save rendered output to `FILE` (`.png`; `tikz` also supports `.svg` and `.pdf`) |
| `-c`, `--copy` | Copy rendered PNG to clipboard (composite text + math PNG in `texcat`/`texmd`/`--overlay`/prose; also renders to terminal unless `-o` is set; enables auto-copy in REPL) |
| `--force` | Emit Kitty graphics sequences even if stdout is not a TTY |
| `--strict` | Report LaTeX compile errors in filter mode |
| `--no-cache` | Bypass cached PNGs |
| `--rebuild-fmt` | Rebuild the precompiled LaTeX `.fmt` file |
| `--clear-cache` | Delete `~/.cache/ltx` (cached PNGs, format files, and REPL history) |
| `--version` | Print version and exit |

## Configuration

- **Custom macros:** Place reusable macros in `~/.config/ltx/preamble.tex` (or pass `-p FILE`). When filtering `.tex` files (or passing `--tex`), macros and body are extracted automatically around `\begin{document}...\end{document}`.
- **Theme sync:** If `~/.config/theme/current` contains a theme slug `<slug>`, `ltx` reads `FG`, `BG`, `ACCENT`, `FG_DARK`, and `BG_SELECTED` from `~/.config/theme/themes/<slug>.conf` (`KEY="#rrggbb"` format).
- **Cache & history:** Stored under `~/.cache/ltx/` (`img/`, `fmt/`, `renders/`, `history`, and `tikz_history`).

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
