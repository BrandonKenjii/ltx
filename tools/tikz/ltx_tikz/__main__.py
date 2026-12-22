"""Allow `python -m ltx_tikz ...` (behaves like the `tikz` command)."""

import sys

from ltx_tikz.cli import run

if __name__ == "__main__":
    sys.argv[0] = "tikz"
    run()
