# System-wide / packaged install for ltx (used by the AUR PKGBUILDs and debian/rules).
#
#   sudo make install                    # -> /usr/local
#   make install PREFIX=~/.local         # per-user, no root
#   make install DESTDIR=pkg PREFIX=/usr # staged install for distro packages
#
# Layout:
#   $(BINDIR)/ltx                 launcher (texcat, texmd, tikz are symlinks to it)
#   $(LIBDIR)/ltx/                Python package (private; not in site-packages)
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
# NVIM=0 installs the CLI only.
NVIM           ?= 1

INSTALL ?= install
ALIASES := texcat texmd tikz

PY_SRC := $(shell find src/ltx -name '*.py' -not -path '*/__pycache__/*')
LUA_SRC := $(shell find plugin lua -name '*.lua')

.PHONY: all install install-cli install-nvim uninstall check clean

all:
	@echo "Nothing to build. Run 'make install' (PREFIX=$(PREFIX))."

install: install-cli
ifeq ($(strip $(NVIM)),1)
install: install-nvim
endif

install-cli:
	@for f in $(PY_SRC); do \
		$(INSTALL) -Dm644 "$$f" "$(DESTDIR)$(LIBDIR)/$${f#src/}" || exit 1; \
	done
	$(INSTALL) -d "$(DESTDIR)$(BINDIR)"
	sed -e 's|@PYTHON@|$(PYTHON_SHEBANG)|' -e 's|@LIBDIR@|$(LIBDIR)|' \
		packaging/launcher.py.in > "$(DESTDIR)$(BINDIR)/ltx"
	chmod 755 "$(DESTDIR)$(BINDIR)/ltx"
	@for name in $(ALIASES); do \
		ln -sfn ltx "$(DESTDIR)$(BINDIR)/$$name" || exit 1; \
	done
ifeq ($(strip $(PYCOMPILE)),1)
	$(PYTHON) -m compileall -q -d "$(LIBDIR)/ltx" "$(DESTDIR)$(LIBDIR)/ltx"
endif
	$(INSTALL) -Dm644 packaging/ltx.1 "$(DESTDIR)$(MANDIR)/man1/ltx.1"
	@for name in $(ALIASES); do \
		ln -sfn ltx.1 "$(DESTDIR)$(MANDIR)/man1/$$name.1" || exit 1; \
	done

install-nvim:
	@for f in $(LUA_SRC); do \
		$(INSTALL) -Dm644 "$$f" "$(DESTDIR)$(NVIMDIR)/$$f" || exit 1; \
	done

uninstall:
	rm -f "$(DESTDIR)$(BINDIR)/ltx" $(addprefix "$(DESTDIR)$(BINDIR)/,$(addsuffix ",$(ALIASES)))
	rm -f "$(DESTDIR)$(MANDIR)/man1/ltx.1" $(addprefix "$(DESTDIR)$(MANDIR)/man1/,$(addsuffix .1",$(ALIASES)))
	rm -rf "$(DESTDIR)$(LIBDIR)" "$(DESTDIR)$(NVIMDIR)"
	-rmdir "$(DESTDIR)$(DATADIR)/nvim/site/pack/ltx/start" "$(DESTDIR)$(DATADIR)/nvim/site/pack/ltx" 2>/dev/null

# Smoke test without TeX: every module compiles and the CLI parses arguments.
check:
	$(PYTHON) -m compileall -q src/ltx
	$(PYTHON) ./ltx --version
	$(PYTHON) ./ltx --help >/dev/null

clean:
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
	rm -rf build dist *.egg-info src/*.egg-info
