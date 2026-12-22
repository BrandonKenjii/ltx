"""Allow `python -m ltx_cli ...` (behaves like the `ltx` command)."""

import sys

from ltx_cli.cli import run

if __name__ == "__main__":
    sys.argv[0] = "ltx"
    run()
