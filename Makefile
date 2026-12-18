# Top-level flow. Tools:
#   cocotb   project venv (.venv, Python 3.12) + Homebrew Icarus 13 (stable)
#   lint     Verilator from OSS CAD Suite (~/eda/oss-cad-suite)
#   formal   SymbiYosys from OSS CAD Suite
#   models   system python3 (sw/ tests; sigrok-cli for the protocol corpus)
SUITE   ?= $(HOME)/eda/oss-cad-suite
SUITEENV = source $(SUITE)/environment >/dev/null 2>&1
SIMPATH  = PATH=$(CURDIR)/.venv/bin:/opt/homebrew/bin:$$PATH
SHELL    = /bin/bash
RTL      = $(shell find rtl -name '*.v' | sort)
FORMAL   = pe_fifo
BLOCK   ?= all

.PHONY: all lint test formal models site
all: lint test formal models

lint:
	@$(SUITEENV); for f in $(RTL); do verilator --lint-only -Wall -Irtl -Irtl/sync -Irtl/sram $$f || exit 1; done; echo "lint: $(words $(RTL)) files clean"

test:
	$(SIMPATH) $(MAKE) -C tb $(BLOCK)

formal:
	@$(SUITEENV); cd formal && for b in $(FORMAL); do sby -f $$b.sby >/dev/null || { echo "formal: $$b FAILED"; exit 1; }; echo "formal: $$b prove+cover PASS"; done

models:
	python3 -m pytest -q sw/iss/test_iss.py sw/protocols site/playground/test_runner.py

site:
	python3 tools/build_site.py
