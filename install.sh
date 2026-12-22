#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
LEGACY_SOURCE="$SCRIPT_DIR/ltx"
BIN_DIR="${BIN_DIR:-$HOME/.local/bin}"
NAMES=(ltx-render ltx texcat texmd tikz)
UNINSTALL=0

source_for() {
    case "$1" in
        ltx-render) echo "$SCRIPT_DIR/tools/ltx-render/bin/ltx-render" ;;
        ltx)        echo "$SCRIPT_DIR/tools/ltx/bin/ltx" ;;
        texcat)     echo "$SCRIPT_DIR/tools/ltx/bin/texcat" ;;
        texmd)      echo "$SCRIPT_DIR/tools/ltx/bin/texmd" ;;
        tikz)       echo "$SCRIPT_DIR/tools/tikz/bin/tikz" ;;
        *)          return 1 ;;
    esac
}

usage() {
    cat <<EOF
Usage: $(basename "$0") [--bin-dir DIR] [--uninstall]

Symlinks ltx-render, ltx, texcat, texmd, and tikz into DIR (default: \$HOME/.local/bin).
Existing non-symlink files at target paths are backed up before replacing.
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --bin-dir)
            if [[ $# -lt 2 || -z "$2" ]]; then
                echo "error: --bin-dir requires a directory path" >&2
                exit 2
            fi
            BIN_DIR="$2"
            shift 2
            ;;
        --uninstall)
            UNINSTALL=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "error: unknown option: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

if [[ "$UNINSTALL" -eq 1 ]]; then
    for name in "${NAMES[@]}"; do
        target="$BIN_DIR/$name"
        expected="$(source_for "$name")"
        if [[ -L "$target" ]]; then
            cur="$(readlink "$target")"
            if [[ "$cur" == "$expected" || "$cur" == "$LEGACY_SOURCE" ]]; then
                rm "$target"
                echo "Removed $target"
            else
                echo "Skipping $target (does not point to this repository)"
            fi
        elif [[ -e "$target" ]]; then
            echo "Skipping $target (not a symlink)"
        fi
    done
    exit 0
fi

for name in "${NAMES[@]}"; do
    src="$(source_for "$name")"
    if [[ ! -e "$src" ]]; then
        echo "error: missing tool entrypoint at $src" >&2
        exit 1
    fi
done

mkdir -p "$BIN_DIR"
chmod +x \
    "$SCRIPT_DIR/tools/ltx-render/bin/ltx-render" \
    "$SCRIPT_DIR/tools/ltx/bin/ltx" \
    "$SCRIPT_DIR/tools/tikz/bin/tikz"

for name in "${NAMES[@]}"; do
    src="$(source_for "$name")"
    target="$BIN_DIR/$name"
    if [[ -e "$target" && ! -L "$target" ]]; then
        backup="${target}.backup.$(date +%Y%m%d_%H%M%S)"
        mv "$target" "$backup"
        echo "Backed up $target -> $backup"
    fi
    ln -sfn "$src" "$target"
    echo "Linked $target -> $src"
done

case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *) echo "Note: $BIN_DIR is not currently in your PATH." ;;
esac
