.PHONY: all libane tools check install clean ci-darkhorse

all: libane tools

libane:
	make -C libane libane

tools: libane
	make -C tools tools

check: tools
	make -C tools check

# Trusted CI host only; see tools/ci/darkhorse_build.py for setup.
DARKHORSE_PYTHON ?= python3
ci-darkhorse:
	$(DARKHORSE_PYTHON) tools/ci/darkhorse_build.py

install-smoke:
	make -C tools install-smoke

install:
	make -C tools install-smoke
	make -C libane install
	make -C bindings install

clean:
	make -C libane clean
	make -C tools clean
