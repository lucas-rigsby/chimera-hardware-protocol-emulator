# cocotb block tests. Use the root Makefile (`make test`), which puts the project
# venv's cocotb and Homebrew's Icarus first on PATH. One target per block:
# `make test BLOCK=pe_fifo`.

SIM ?= icarus
TOPLEVEL_LANG = verilog
RTL = $(abspath ../rtl)
BLOCKS = pe_fifo sync core t6_skeleton

all: $(BLOCKS)

pe_fifo:
	$(MAKE) -f $(firstword $(MAKEFILE_LIST)) sim \
	  COCOTB_TOPLEVEL=pe_fifo COCOTB_TEST_MODULES=test_pe_fifo \
	  VERILOG_SOURCES="$(RTL)/pe_fifo.v" SIM_BUILD=sim_build/pe_fifo

sync:
	$(MAKE) -f $(firstword $(MAKEFILE_LIST)) sim \
	  COCOTB_TOPLEVEL=sync_tb COCOTB_TEST_MODULES=test_sync \
	  VERILOG_SOURCES="$(RTL)/sync/sync_2ff.v $(RTL)/sync/rst_sync.v $(abspath sync_tb.v)" \
	  SIM_BUILD=sim_build/sync

core:
	$(MAKE) -f $(firstword $(MAKEFILE_LIST)) sim \
	  COCOTB_TOPLEVEL=core COCOTB_TEST_MODULES=test_core_lockstep \
	  VERILOG_SOURCES="$(RTL)/engine.v $(RTL)/pe_fifo.v $(RTL)/core.v" SIM_BUILD=sim_build/core

# T6 skeleton (all 10 SRAM macros): its cocotb test lives in the Tiny Tapeout
# project layout under asic/t6_skeleton/test
t6_skeleton:
	$(MAKE) -C ../asic/t6_skeleton/test

.PHONY: all $(BLOCKS)

ifneq ($(COCOTB_TOPLEVEL),)
include $(shell cocotb-config --makefiles)/Makefile.sim
endif
