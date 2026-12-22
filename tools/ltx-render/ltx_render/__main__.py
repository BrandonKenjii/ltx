"""Allow `python -m ltx_render ...`."""

import sys

from ltx_render.cli import run

if __name__ == "__main__":
    sys.argv[0] = "ltx-render"
    run()
