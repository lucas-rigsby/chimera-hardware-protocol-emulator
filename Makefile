# Top-level flow. Tools:
#   cocotb   project venv (.venv, Python 3.12) + Homebrew Icarus 13 (stable)
#   lint     Verilator from OSS CAD Suite (~/eda/oss-cad-suite)
#   formal   SymbiYosys from OSS CAD Suite
#   models   project venv (sw/ tests; sigrok-cli for the protocol corpus)
SUITE   ?= $(HOME)/eda/oss-cad-suite
SUITEENV = source $(SUITE)/environment >/dev/null 2>&1
SIMPATH  = PATH=$(CURDIR)/.venv/bin:/opt/homebrew/bin:$$PATH
SHELL    = /bin/bash
RTL      = $(shell find rtl -name '*.v' | sort)
FORMAL   = pe_fifo slot_sched latch_word
BLOCK   ?= all

.PHONY: all lint test formal models site coverage mutate
all: lint test formal models

lint:
	@$(SUITEENV); for f in $(RTL); do verilator --lint-only -Wall -Ilint -Irtl -Irtl/sync -Irtl/sram $$f || exit 1; done; echo "lint: $(words $(RTL)) files clean"

test:
	$(SIMPATH) $(MAKE) -C tb $(BLOCK)

formal:
	@$(SUITEENV); cd formal && for b in $(FORMAL); do sby -f $$b.sby >/dev/null || { echo "formal: $$b FAILED"; exit 1; }; echo "formal: $$b prove+cover PASS"; done

# normal mode, then fast mode (R9); the corpus is split over JOBS processes
models:
	.venv/bin/python -m pytest -q sw/iss/test_iss.py site/playground/test_runner.py
	ISS_FAST=1 .venv/bin/python -m pytest -q sw/iss/test_iss.py
	.venv/bin/python -m pytest -q sw/asm/test_timing.py
	sw/run_corpus.sh
	ISS_FAST=1 sw/run_corpus.sh

site:
	python3 tools/build_site.py

# how good the tests are: code coverage (Verilator), and small bugs planted in copies of the RTL
coverage:
	tools/coverage.sh runs/coverage
	python3 tools/coverage_report.py runs/coverage/*.dat

MUTATE ?= rtl/engine.v
mutate:
	python3 tools/mutate.py --out runs/mutation.json $(MUTATE)
