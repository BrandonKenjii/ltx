"""Thread-safe batched LaTeX renderer coordinating memory/disk cache and fast/rich engines."""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from ltx_render.cache import load_cache_entry
from ltx_render.constants import BASELINE_RATIO, BASE_PACKAGES, BASE_PACKAGES_NO_AMSSYMB
from ltx_render.fonts import MATH_FONTS, MathFont
from ltx_render.types import RenderedGlyph, RenderSpec, spec_key
from ltx_render.util import check_unsafe, compile_workers, needs_rich_engine, new_pool

if TYPE_CHECKING:
    from ltx_render.optical import OpticalProfile


class LatexRenderer:
    def __init__(
        self,
        fg: str,
        preamble: str = "",
        no_cache: bool = False,
        rebuild_fmt: bool = False,
        warm_addon_fmt: bool = False,
        math_font: MathFont | None = None,
        optical: OpticalProfile | None = None,
    ) -> None:
        self.fg = fg
        self.user_preamble = preamble.strip()
        mf = math_font if math_font is not None else (optical.font if optical is not None else MATH_FONTS["cm"])
        self.math_font = mf
        self.optical = optical
        self.baseline_ratio = optical.baseline_ratio if optical is not None else BASELINE_RATIO
        self.weight = optical.weight if optical is not None else 1.0
        self.inline_dpi_factor = optical.inline_dpi_factor if optical is not None else 5.2
        self.display_dpi_factor = optical.display_dpi_factor if optical is not None else 6.5
        self.base_packages = BASE_PACKAGES_NO_AMSSYMB if mf.replaces_amssymb else BASE_PACKAGES
        parts = [p for p in (mf.preamble.strip(), self.user_preamble) if p]
        self.preamble = "\n".join(parts)
        if not self.preamble and self.base_packages == BASE_PACKAGES:
            self.preamble_hash = "default"
        else:
            key_src = f"{mf.name}|{self.base_packages}|{self.preamble}"
            self.preamble_hash = hashlib.sha256(key_src.encode("utf-8")).hexdigest()[:16]
        self.no_cache = no_cache
        self.warm_addon_fmt = warm_addon_fmt
        self._rebuild_fast = rebuild_fmt
        self._rebuild_rich = rebuild_fmt
        self._fmt_checked = False
        self._fmt_path: Path | None = None
        self._rich_fmt_checked = False
        self._rich_fmt_path: Path | None = None
        self._mem: dict[str, RenderedGlyph] = {}
        self._lock = threading.Lock()

    def get_fmt(self) -> Path | None:
        with self._lock:
            if self._fmt_checked and not self._rebuild_fast:
                return self._fmt_path
            rebuild = self._rebuild_fast
            self._rebuild_fast = False
        from ltx_render.formats import ensure_format

        built = ensure_format(self.preamble, self.preamble_hash, rebuild=rebuild, base_packages=self.base_packages)
        with self._lock:
            self._fmt_path = built
            self._fmt_checked = True
            return self._fmt_path

    def get_rich_fmt(self) -> Path | None:
        if self.math_font.replaces_amssymb:
            return None
        with self._lock:
            if self._rich_fmt_checked and not self._rebuild_rich:
                return self._rich_fmt_path
            rebuild = self._rebuild_rich
            self._rebuild_rich = False
        from ltx_render.formats import ensure_rich_format

        built = ensure_rich_format(rebuild=rebuild)
        with self._lock:
            self._rich_fmt_path = built
            self._rich_fmt_checked = True
            return self._rich_fmt_path

    def lookup_cached(self, spec: RenderSpec) -> RenderedGlyph | None:
        if self.no_cache:
            return None
        key = spec_key(spec)
        with self._lock:
            hit = self._mem.get(key)
        if hit is not None:
            return hit
        cached = load_cache_entry(key)
        if cached is not None:
            with self._lock:
                self._mem[key] = cached
        return cached

    def _partition_specs(
        self, specs: Sequence[RenderSpec]
    ) -> tuple[
        dict[str, RenderedGlyph],
        dict[str, str],
        dict[tuple[int, str], dict[str, RenderSpec]],
        dict[str, RenderSpec],
    ]:
        results: dict[str, RenderedGlyph] = {}
        errors: dict[str, str] = {}
        missing_fast: dict[tuple[int, str], dict[str, RenderSpec]] = {}
        missing_rich: dict[str, RenderSpec] = {}
        for s in specs:
            key = spec_key(s)
            if key in results or key in errors:
                continue
            unsafe = check_unsafe(s.expr)
            if unsafe is not None:
                errors[key] = unsafe
                continue
            cached = self.lookup_cached(s)
            if cached is not None:
                results[key] = cached
                continue
            if needs_rich_engine(s.expr, s.is_env):
                missing_rich[key] = s
            else:
                missing_fast.setdefault((s.dpi, s.fg), {})[key] = s
        return results, errors, missing_fast, missing_rich

    def _run_fast_groups(
        self,
        missing_fast: dict[tuple[int, str], dict[str, RenderSpec]],
        results: dict[str, RenderedGlyph],
        errors: dict[str, str],
    ) -> None:
        from ltx_render.fast import compile_fast_group

        fmt = self.get_fmt()
        groups = list(missing_fast.items())

        def _run(item: tuple[tuple[int, str], dict[str, RenderSpec]]) -> tuple[dict[str, RenderedGlyph], dict[str, str]]:
            (gdpi, gfg), grp = item
            return compile_fast_group(
                list(grp.values()), gdpi, gfg, self.preamble, fmt,
                get_rich_fmt=self.get_rich_fmt, base_packages=self.base_packages,
            )

        if len(groups) == 1:
            outcomes = [_run(groups[0])]
        else:
            with new_pool(compile_workers(len(groups))) as pool:
                outcomes = list(pool.map(_run, groups))
        for g, e in outcomes:
            results.update(g)
            with self._lock:
                self._mem.update(g)
            errors.update(e)

    def _run_rich_specs(
        self,
        missing_rich: dict[str, RenderSpec],
        results: dict[str, RenderedGlyph],
        errors: dict[str, str],
    ) -> None:
        from ltx_render.pdf import compile_rich_single

        rich_fmt = self.get_rich_fmt()
        rich_items = list(missing_rich.items())

        def _run(item: tuple[str, RenderSpec]) -> tuple[str, RenderedGlyph | None, str]:
            k, sp = item
            gl, er = compile_rich_single(
                sp, self.preamble, fmt_path=rich_fmt,
                warm_addon_fmt=self.warm_addon_fmt, base_packages=self.base_packages,
            )
            return k, gl, er

        if len(rich_items) == 1:
            outcomes = [_run(rich_items[0])]
        else:
            with new_pool(compile_workers(len(rich_items))) as pool:
                outcomes = list(pool.map(_run, rich_items))
        for k, glyph, err in outcomes:
            if glyph is not None:
                results[k] = glyph
                with self._lock:
                    self._mem[k] = glyph
            else:
                errors[k] = err

    def render_batch(self, specs: Sequence[RenderSpec]) -> tuple[dict[str, RenderedGlyph], dict[str, str]]:
        results, errors, missing_fast, missing_rich = self._partition_specs(specs)
        if missing_fast:
            self._run_fast_groups(missing_fast, results, errors)
        if missing_rich:
            self._run_rich_specs(missing_rich, results, errors)
        return results, errors
