# cocotb block tests. Use the root Makefile (`make test`), which puts the project
# venv's cocotb and Homebrew's Icarus first on PATH. One target per block:
# `make test BLOCK=pe_fifo`.

SIM ?= icarus
TOPLEVEL_LANG = verilog
RTL = $(abspath ../rtl)
BLOCKS = pe_fifo sync core core_fast top t6_skeleton

all: $(BLOCKS)

pe_fifo:
	$(MAKE) -f $(firstword $(MAKEFILE_LIST)) sim \
	  COCOTB_TOPLEVEL=pe_fifo COCOTB_TEST_MODULES=test_pe_fifo \
	  VERILOG_SOURCES="$(RTL)/clk_gate.v $(RTL)/latch_word.v $(RTL)/pe_fifo.v" \
	  COMPILE_ARGS="-DSIM -f sim_build/pe_fifo/cmds.f" COCOTB_HDL_TIMEUNIT=1ns COCOTB_HDL_TIMEPRECISION=1ps \
	  SIM_BUILD=sim_build/pe_fifo COCOTB_RESULTS_FILE=results_pe_fifo.xml

sync:
	$(MAKE) -f $(firstword $(MAKEFILE_LIST)) sim \
	  COCOTB_TOPLEVEL=sync_tb COCOTB_TEST_MODULES=test_sync \
	  VERILOG_SOURCES="$(RTL)/sync/sync_2ff.v $(RTL)/sync/rst_sync.v $(abspath sync_tb.v)" \
	  SIM_BUILD=sim_build/sync

# core with the IHP SRAM behavioral models (IHP-Open-PDK 89d42ee6, vendored with
# the T6 skeleton); SIM selects them over the black boxes in rtl/sram
SRAM_MODELS = $(addprefix $(abspath ../asic/t6_skeleton/test/ihp_sram)/,RM_IHPSG13_1P_core_behavioral.v \
  RM_IHPSG13_1P_core_behavioral_bm_bist.v RM_IHPSG13_1P_64x16_c2.v RM_IHPSG13_1P_512x32_c2_bm_bist.v)
CORE_SRC = $(RTL)/clk_gate.v $(RTL)/latch_word.v $(RTL)/slot_sched.v $(RTL)/engine.v $(RTL)/pe_fifo.v $(RTL)/imem_bank.v $(RTL)/imem.v \
  $(RTL)/dmem_bank.v $(RTL)/dmem.v $(RTL)/core.v

core:
	$(MAKE) -f $(firstword $(MAKEFILE_LIST)) sim \
	  COCOTB_TOPLEVEL=core COCOTB_TEST_MODULES=test_core_lockstep \
	  VERILOG_SOURCES="$(CORE_SRC) $(SRAM_MODELS)" COMPILE_ARGS="-DSIM -DFUNCTIONAL" \
	  SIM_BUILD=sim_build/core$(TAG) COCOTB_RESULTS_FILE=results$(TAG).xml

# fast mode: engines 0 and 1 on every 2nd clk
core_fast:
	ISS_FAST=1 $(MAKE) -f $(firstword $(MAKEFILE_LIST)) sim \
	  COCOTB_TOPLEVEL=core COCOTB_TEST_MODULES=test_core_lockstep \
	  VERILOG_SOURCES="$(CORE_SRC) $(SRAM_MODELS)" COMPILE_ARGS="-DSIM -DFUNCTIONAL -Pcore.SLOT2_RV=1" \
	  SIM_BUILD=sim_build/core_fast$(TAG) COCOTB_RESULTS_FILE=results_fast$(TAG).xml

# the same lockstep on the flip-flop memory build option (R3)
core_ff:
	$(MAKE) -f $(firstword $(MAKEFILE_LIST)) sim \
	  COCOTB_TOPLEVEL=core COCOTB_TEST_MODULES=test_core_lockstep \
	  VERILOG_SOURCES="$(CORE_SRC)" SIM_BUILD=sim_build/core_ff \
	  COMPILE_ARGS="-DSIM -Pcore.FLOP_MEM=1 -f sim_build/core_ff/cmds.f" \
	  COCOTB_HDL_TIMEUNIT=1ns COCOTB_HDL_TIMEPRECISION=1ps
# (a command-line COMPILE_ARGS replaces cocotb's own "-f cmds.f", which carries
# the timescale; the SRAM build gets one from the models' `timescale instead)

# the Tiny Tapeout top level end to end through the host SPI link (R2, R33)
TOP_SRC = $(RTL)/sync/rst_sync.v $(RTL)/host_spi.v $(CORE_SRC) $(RTL)/tt_um_lucas_rigsby_protoemu.v
top:
	$(MAKE) -f $(firstword $(MAKEFILE_LIST)) sim \
	  COCOTB_TOPLEVEL=tt_um_lucas_rigsby_protoemu COCOTB_TEST_MODULES=test_top \
	  VERILOG_SOURCES="$(TOP_SRC) $(SRAM_MODELS)" COMPILE_ARGS="-DSIM -DFUNCTIONAL" \
	  SIM_BUILD=sim_build/top

# T6 skeleton (all 10 SRAM macros): its cocotb test lives in the Tiny Tapeout
# project layout under asic/t6_skeleton/test
t6_skeleton:
	$(MAKE) -C ../asic/t6_skeleton/test

.PHONY: all $(BLOCKS)

ifneq ($(COCOTB_TOPLEVEL),)
include $(shell cocotb-config --makefiles)/Makefile.sim
endif
