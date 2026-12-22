# System-wide / packaged install for the ltx tool collection (used by AUR PKGBUILDs and debian/rules).
#
#   sudo make install                    # -> /usr/local
#   make install PREFIX=~/.local         # per-user, no root
#   make install DESTDIR=pkg PREFIX=/usr # staged install for distro packages
#
# Layout (each Python tool gets an isolated private directory on sys.path):
#   $(BINDIR)/ltx-render          standalone LaTeX -> PNG renderer
#   $(BINDIR)/ltx                 Kitty terminal LaTeX viewer (texcat, texmd symlink to it)
#   $(BINDIR)/tikz                standalone TikZ / PGFPlots tool
#   $(LIBDIR)/ltx-render/         ltx_render package
#   $(LIBDIR)/ltx/                ltx_cli package
#   $(LIBDIR)/tikz/               ltx_tikz package
#   $(NVIMDIR)/{plugin,lua}       Neovim plugin, auto-loaded from Neovim's system packpath

PREFIX     ?= /usr/local
DESTDIR    ?=
BINDIR     ?= $(PREFIX)/bin
DATADIR    ?= $(PREFIX)/share
LIBDIR     ?= $(DATADIR)/ltx
MANDIR     ?= $(DATADIR)/man
NVIMDIR    ?= $(DATADIR)/nvim/site/pack/ltx/start/ltx.nvim

PYTHON         ?= python3
PYTHON_SHEBANG ?= /usr/bin/env python3
# PYCOMPILE=0 skips byte-compiling (when the distro does it, e.g. dh_python3).
PYCOMPILE      ?= 1
# NVIM=0 installs the CLI tools only.
NVIM           ?= 1

INSTALL ?= install
LTX_ALIASES := texcat texmd

RENDER_PY_SRC := $(shell find tools/ltx-render/ltx_render -name '*.py' -not -path '*/__pycache__/*')
LTX_PY_SRC    := $(shell find tools/ltx/ltx_cli -name '*.py' -not -path '*/__pycache__/*')
TIKZ_PY_SRC   := $(shell find tools/tikz/ltx_tikz -name '*.py' -not -path '*/__pycache__/*')
LUA_SRC       := $(shell find tools/ltx.nvim/plugin tools/ltx.nvim/lua -name '*.lua')

.PHONY: all install install-cli install-nvim uninstall check clean

all:
	@echo "Nothing to build. Run 'make install' (PREFIX=$(PREFIX))."

install: install-cli
ifeq ($(strip $(NVIM)),1)
install: install-nvim
endif

install-cli:
	@for f in $(RENDER_PY_SRC); do \
		$(INSTALL) -Dm644 "$$f" "$(DESTDIR)$(LIBDIR)/ltx-render/$${f#tools/ltx-render/}" || exit 1; \
	done
	@for f in $(LTX_PY_SRC); do \
		$(INSTALL) -Dm644 "$$f" "$(DESTDIR)$(LIBDIR)/ltx/$${f#tools/ltx/}" || exit 1; \
	done
	@for f in $(TIKZ_PY_SRC); do \
		$(INSTALL) -Dm644 "$$f" "$(DESTDIR)$(LIBDIR)/tikz/$${f#tools/tikz/}" || exit 1; \
	done
	$(INSTALL) -d "$(DESTDIR)$(BINDIR)"
	sed -e 's|@PYTHON@|$(PYTHON_SHEBANG)|' -e 's|@NAME@|ltx-render|' \
		-e 's|@LIBDIR@|$(LIBDIR)/ltx-render|' -e 's|@MODULE@|ltx_render.cli|' \
		packaging/launcher.py.in > "$(DESTDIR)$(BINDIR)/ltx-render"
	chmod 755 "$(DESTDIR)$(BINDIR)/ltx-render"
	sed -e 's|@PYTHON@|$(PYTHON_SHEBANG)|' -e 's|@NAME@|ltx / texcat / texmd|' \
		-e 's|@LIBDIR@|$(LIBDIR)/ltx|' -e 's|@MODULE@|ltx_cli.cli|' \
		packaging/launcher.py.in > "$(DESTDIR)$(BINDIR)/ltx"
	chmod 755 "$(DESTDIR)$(BINDIR)/ltx"
	@for name in $(LTX_ALIASES); do \
		ln -sfn ltx "$(DESTDIR)$(BINDIR)/$$name" || exit 1; \
	done
	sed -e 's|@PYTHON@|$(PYTHON_SHEBANG)|' -e 's|@NAME@|tikz|' \
		-e 's|@LIBDIR@|$(LIBDIR)/tikz|' -e 's|@MODULE@|ltx_tikz.cli|' \
		packaging/launcher.py.in > "$(DESTDIR)$(BINDIR)/tikz"
	chmod 755 "$(DESTDIR)$(BINDIR)/tikz"
ifeq ($(strip $(PYCOMPILE)),1)
	$(PYTHON) -m compileall -q -d "$(LIBDIR)/ltx-render" "$(DESTDIR)$(LIBDIR)/ltx-render"
	$(PYTHON) -m compileall -q -d "$(LIBDIR)/ltx" "$(DESTDIR)$(LIBDIR)/ltx"
	$(PYTHON) -m compileall -q -d "$(LIBDIR)/tikz" "$(DESTDIR)$(LIBDIR)/tikz"
endif
	$(INSTALL) -Dm644 packaging/ltx-render.1 "$(DESTDIR)$(MANDIR)/man1/ltx-render.1"
	$(INSTALL) -Dm644 packaging/ltx.1 "$(DESTDIR)$(MANDIR)/man1/ltx.1"
	@for name in $(LTX_ALIASES) tikz; do \
		ln -sfn ltx.1 "$(DESTDIR)$(MANDIR)/man1/$$name.1" || exit 1; \
	done

install-nvim:
	@for f in $(LUA_SRC); do \
		$(INSTALL) -Dm644 "$$f" "$(DESTDIR)$(NVIMDIR)/$${f#tools/ltx.nvim/}" || exit 1; \
	done

uninstall:
	rm -f "$(DESTDIR)$(BINDIR)/ltx-render" "$(DESTDIR)$(BINDIR)/ltx" "$(DESTDIR)$(BINDIR)/tikz" \
		$(addprefix "$(DESTDIR)$(BINDIR)/,$(addsuffix ",$(LTX_ALIASES)))
	rm -f "$(DESTDIR)$(MANDIR)/man1/ltx-render.1" "$(DESTDIR)$(MANDIR)/man1/ltx.1" "$(DESTDIR)$(MANDIR)/man1/tikz.1" \
		$(addprefix "$(DESTDIR)$(MANDIR)/man1/,$(addsuffix .1",$(LTX_ALIASES)))
	rm -rf "$(DESTDIR)$(LIBDIR)" "$(DESTDIR)$(NVIMDIR)"
	-rmdir "$(DESTDIR)$(DATADIR)/nvim/site/pack/ltx/start" "$(DESTDIR)$(DATADIR)/nvim/site/pack/ltx" 2>/dev/null

# Smoke test without TeX: compile every tool, verify strict import separation, version parity, CLI args, and worker pings.
check:
	$(PYTHON) -m compileall -q tools/ltx-render/ltx_render tools/ltx/ltx_cli tools/tikz/ltx_tikz
	$(PYTHON) -c 'import ast, pathlib, re; \
checks = [("tools/ltx-render/ltx_render", {"ltx_cli", "ltx_tikz"}), ("tools/ltx/ltx_cli", {"ltx_render", "ltx_tikz"}), ("tools/tikz/ltx_tikz", {"ltx_render", "ltx_cli"})]; \
bad = [(str(p), m) for root, forb in checks for p in pathlib.Path(root).rglob("*.py") for n in ast.walk(ast.parse(p.read_text("utf-8"), str(p))) for m in ([a.name for a in n.names] if isinstance(n, ast.Import) else ([n.module] if isinstance(n, ast.ImportFrom) and n.module else [])) if m.split(".")[0] in forb]; \
assert not bad, f"forbidden cross-tool imports: {bad}"; \
vers = {f: re.search(r"__version__\s*=\s*\"([^\"]+)\"", pathlib.Path(f).read_text("utf-8")).group(1) for f in ("tools/ltx-render/ltx_render/__init__.py", "tools/ltx/ltx_cli/__init__.py", "tools/tikz/ltx_tikz/__init__.py")}; \
assert len(set(vers.values())) == 1, f"version mismatch: {vers}"'
	./tools/ltx-render/bin/ltx-render --version
	./tools/ltx-render/bin/ltx-render --help >/dev/null
	./tools/ltx/bin/ltx --version
	./tools/ltx/bin/ltx --help >/dev/null
	./tools/ltx/bin/texcat --version
	./tools/ltx/bin/texmd --version
	./tools/tikz/bin/tikz --version
	./tools/tikz/bin/tikz --help >/dev/null
	./ltx --version
	printf '%s\n' '{"id":1,"op":"ping"}' | ./tools/ltx-render/bin/ltx-render --worker | grep -q '"ok":true'
	printf '%s\n' '{"id":1,"op":"ping"}' | ./tools/tikz/bin/tikz --worker | grep -q '"ok":true'
	printf '%s\n' '{"id":1,"op":"ping"}' | ./tools/ltx/bin/ltx --worker | grep -q '"ok":true'

clean:
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
	rm -rf build dist *.egg-info tools/*/*.egg-info tools/*/build tools/*/dist
