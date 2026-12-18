#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SOURCE="$SCRIPT_DIR/ltx"
BIN_DIR="${BIN_DIR:-$HOME/.local/bin}"
NAMES=(ltx texcat texmd tikz)
UNINSTALL=0

usage() {
    cat <<EOF
Usage: $(basename "$0") [--bin-dir DIR] [--uninstall]

Symlinks ltx, texcat, texmd, and tikz into DIR (default: \$HOME/.local/bin).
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

if [[ ! -f "$SOURCE" ]]; then
    echo "error: missing script at $SOURCE" >&2
    exit 1
fi

if [[ "$UNINSTALL" -eq 1 ]]; then
    for name in "${NAMES[@]}"; do
        target="$BIN_DIR/$name"
        if [[ -L "$target" && "$(readlink "$target")" == "$SOURCE" ]]; then
            rm "$target"
            echo "Removed $target"
        elif [[ -e "$target" || -L "$target" ]]; then
            echo "Skipping $target (does not point to $SOURCE)"
        fi
    done
    exit 0
fi

mkdir -p "$BIN_DIR"
chmod +x "$SOURCE"

for name in "${NAMES[@]}"; do
    target="$BIN_DIR/$name"
    if [[ -e "$target" && ! -L "$target" ]]; then
        backup="${target}.backup.$(date +%Y%m%d_%H%M%S)"
        mv "$target" "$backup"
        echo "Backed up $target -> $backup"
    fi
    ln -sfn "$SOURCE" "$target"
    echo "Linked $target -> $SOURCE"
done

case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *) echo "Note: $BIN_DIR is not currently in your PATH." ;;
esac
