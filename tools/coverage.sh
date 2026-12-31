#!/bin/sh
# Code coverage of the RTL from the cocotb tests, measured with Verilator.
#   tools/coverage.sh <output directory>      builds once per target, then runs the tests in parallel
# Leaves one .dat file per run; `tools/coverage_report.py <dir>/*.dat` merges them.
set -e
out=$(mkdir -p "$1" && cd "$1" && pwd)
cd "$(dirname "$0")/../tb"
PATH="$PWD/../.venv/bin:/opt/homebrew/bin:$PATH:$HOME/eda/oss-cad-suite/bin"; export PATH
R=$PWD/../rtl; S=$PWD/../asic/t6_skeleton/test/ihp_sram
SRAM="$S/RM_IHPSG13_1P_core_behavioral.v $S/RM_IHPSG13_1P_core_behavioral_bm_bist.v $S/RM_IHPSG13_1P_64x16_c2.v $S/RM_IHPSG13_1P_512x32_c2_bm_bist.v"
CORE="$R/clk_gate.v $R/latch_word.v $R/slot_sched.v $R/engine.v $R/pe_fifo.v $R/imem_bank.v $R/imem.v $R/dmem_bank.v $R/dmem.v $R/core.v"
TOP="$R/sync/rst_sync.v $R/host_spi.v $R/tt_um_lucas_rigsby_protoemu.v"

run() {   # tag, toplevel, module, sources, extra arguments, test case, name of the .dat file
    make -f Makefile sim SIM=verilator COCOTB_TOPLEVEL="$2" COCOTB_TEST_MODULES="$3" VERILOG_SOURCES="$4" \
      SIM_BUILD="$out/build_$1" COCOTB_RESULTS_FILE="$out/$7.xml" COCOTB_TESTCASE="$6" \
      PLUSARGS="+verilator+coverage+file+$out/$7.dat" \
      EXTRA_ARGS="--coverage --timing -Wno-fatal -Wno-LATCH -Wno-TIMESCALEMOD -j 2 -DSIM -DFUNCTIONAL $5" \
      > "$out/$7.log" 2>&1 || echo "FAILED: $7 (see $out/$7.log)"
    grep -h "TESTS=" "$out/$7.log" | sed "s/^ */$7 /" || true
}
core() { run core core test_core_lockstep "$CORE $SRAM" "" "$1" "core_$1"; }
fast() { ISS_FAST=1 run fast core test_core_lockstep "$CORE $SRAM" "-GSLOT2_RV=1" "$1" "fast_$1"; }

part() { SHARD="$1/20" run core core test_core_lockstep "$CORE $SRAM" "" lockstep_replay_directed "replay_$1"; }

# three at a time; the first run of each build compiles it
core lockstep_directed_basics & fast lockstep_directed_basics &
run top tt_um_lucas_rigsby_protoemu test_top "$TOP $CORE $SRAM" "" "" top & wait
core lockstep_random_systems & core lockstep_boundary_configs & core lockstep_mode_switch & wait
core lockstep_crc_random & core lockstep_stuffing_bias & core lockstep_host_memory & wait
fast lockstep_random_systems & fast lockstep_boundary_configs & fast lockstep_crc_random & wait
core lockstep_streams & fast lockstep_streams & core lockstep_exec & wait
# the directed examples of the specification, without the two that take minutes (9, 13)
for i in 0 3 6 10 14 17; do part $i & part $((i + 1)) & part $((i + 2)) & wait; done
