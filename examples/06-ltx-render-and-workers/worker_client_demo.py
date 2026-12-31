#!/usr/bin/env python3
"""Zero-dependency NDJSON client demo for `ltx-render --worker`, `tikz --worker`, and `ltx --typst --worker`."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def find_bin(name: str, rel_fallback: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    cand = REPO_ROOT / rel_fallback
    return str(cand) if cand.is_file() and os.access(cand, os.X_OK) else None


class WorkerClient:
    """Minimal synchronous client for an NDJSON stdio worker."""

    def __init__(self, cmd: list[str]) -> None:
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self._next_id = 1

    def call(self, op: str, args: dict[str, object] | None = None) -> dict[str, object]:
        assert self.proc.stdin is not None and self.proc.stdout is not None
        req_id = self._next_id
        self._next_id += 1
        payload: dict[str, object] = {"id": req_id, "op": op}
        if args is not None:
            payload["args"] = args
        line = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        self.proc.stdin.write(line)
        self.proc.stdin.flush()
        reply_raw = self.proc.stdout.readline()
        if not reply_raw:
            stderr = self.proc.stderr.read().decode("utf-8", errors="replace") if self.proc.stderr else ""
            raise RuntimeError(f"worker exited early on op={op!r}: {stderr.strip()}")
        return json.loads(reply_raw.decode("utf-8"))

    def close(self) -> None:
        if self.proc.stdin:
            self.proc.stdin.close()
        self.proc.wait(timeout=10)


def demo_ltx_render_worker() -> None:
    bin_path = find_bin("ltx-render", "tools/ltx-render/bin/ltx-render")
    if not bin_path:
        raise RuntimeError("ltx-render executable not found")
    print("== 1. ltx-render --worker ==")
    w = WorkerClient([bin_path, "--worker"])
    try:
        ping = w.call("ping")
        assert ping.get("ok"), f"ping failed: {ping}"
        print(f"  ping: ok={ping['ok']}")

        finfo = w.call("font_info", {"font": "auto"})
        assert finfo.get("ok"), f"font_info failed: {finfo}"
        fres = finfo["result"]
        assert isinstance(fres, dict)
        font_info = fres.get("font") if isinstance(fres.get("font"), dict) else {}
        term_info = fres.get("term") if isinstance(fres.get("term"), dict) else {}
        print(
            f"  font_info: math_font={font_info.get('name')} "
            f"term_font={term_info.get('family')} weight={fres.get('weight')}"
        )

        latex = w.call(
            "latex",
            {
                "latex": r"\int_0^\infty e^{-x^2}\,dx = \frac{\sqrt{\pi}}{2}",
                "display": True,
                "card": True,
                "dpi": 240,
            },
        )
        assert latex.get("ok"), f"latex failed: {latex}"
        lres = latex["result"]
        assert isinstance(lres, dict) and Path(str(lres["path"])).is_file()
        print(f"  latex (card): {lres['width']}x{lres['height']}px -> {lres['path']}")

        inline = w.call(
            "latex",
            {
                "latex": r"g(x_0) = \frac{a}{b}",
                "display": False,
                "card": False,
                "cell_width": 10,
                "cell_height": 22,
            },
        )
        assert inline.get("ok"), f"inline latex failed: {inline}"
        ires = inline["result"]
        assert isinstance(ires, dict) and Path(str(ires["path"])).is_file()
        print(
            f"  latex (inline baseline): {ires['width']}x{ires['height']}px "
            f"has_baseline={ires['has_baseline']} depth={ires['depth']}"
        )
    finally:
        w.close()


def demo_tikz_worker() -> None:
    bin_path = find_bin("tikz", "tools/tikz/bin/tikz")
    if not bin_path:
        raise RuntimeError("tikz executable not found")
    print("\n== 2. tikz --worker ==")
    w = WorkerClient([bin_path, "--worker"])
    try:
        ping = w.call("ping")
        assert ping.get("ok"), f"ping failed: {ping}"
        print(f"  ping: ok={ping['ok']}")

        res = w.call(
            "tikz",
            {
                "code": r"\draw[-Stealth, very thick, ltxaccent] (0,0) -- (2.2,0) node[right] {$x$};"
                "\n"
                r"\draw[-Stealth, very thick, CornflowerBlue] (0,0) -- (0,1.4) node[above] {$y$};",
                "card": True,
                "dpi": 220,
                "format": "svg",
            },
        )
        assert res.get("ok"), f"tikz failed: {res}"
        tres = res["result"]
        assert isinstance(tres, dict) and Path(str(tres["path"])).is_file()
        print(f"  tikz (PNG + SVG): {tres['width']}x{tres['height']}px -> {tres['path']}")
        if tres.get("vector_path"):
            assert Path(str(tres["vector_path"])).is_file()
            print(f"  tikz vector_path: {tres['vector_path']}")
    finally:
        w.close()


def demo_typst_worker() -> None:
    if not shutil.which("typst"):
        print("\n== 3. ltx --typst --worker (skipped: `typst` not installed) ==")
        return
    bin_path = find_bin("ltx", "tools/ltx/bin/ltx")
    if not bin_path:
        raise RuntimeError("ltx executable not found")
    print("\n== 3. ltx --typst --worker ==")
    w = WorkerClient([bin_path, "--typst", "--worker"])
    try:
        ping = w.call("ping")
        assert ping.get("ok"), f"ping failed: {ping}"
        print(f"  ping: ok={ping['ok']}")

        res = w.call(
            "typst",
            {
                "code": "sum_(n=1)^oo 1/n^2 = pi^2/6",
                "display": True,
                "card": True,
                "dpi": 240,
            },
        )
        assert res.get("ok"), f"typst failed: {res}"
        tyres = res["result"]
        assert isinstance(tyres, dict) and Path(str(tyres["path"])).is_file()
        print(f"  typst (card): {tyres['width']}x{tyres['height']}px -> {tyres['path']}")
    finally:
        w.close()


def main() -> int:
    demo_ltx_render_worker()
    demo_tikz_worker()
    demo_typst_worker()
    print("\nAll NDJSON worker checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
