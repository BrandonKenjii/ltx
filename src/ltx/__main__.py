"""Allow `python -m ltx ...` (behaves like the `ltx` command)."""

import sys

from ltx.cli import run

if __name__ == "__main__":
    sys.argv[0] = "ltx"
    run()
