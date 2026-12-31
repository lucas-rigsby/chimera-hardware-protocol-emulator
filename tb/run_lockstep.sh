#!/bin/bash
# RTL against the model every clk, JOBS tests at a time; the long replays are sharded.
# Usage: [JOBS=6] tb/run_lockstep.sh core|core_fast
cd "$(dirname "$0")"; R=$(cd .. && pwd); export B=$1 PATH=$R/.venv/bin:/opt/homebrew/bin:$PATH
mkdir -p logs; rm -f logs/$B.*.log
one() { t=${1%@*}; sh=${1#*@}; [ "$sh" = "$1" ] && sh=0/1; n=${t}_${sh%/*}
  SHARD=$sh make $B TAG=_$n COCOTB_TESTCASE=lockstep_$t > logs/$B.$n.log 2>&1; }
export -f one
[ "$B" = core ] && M=mode_switch || M=          # it starts in normal mode
printf '%s\n' replay_directed@{0,1,2,3,4}/5 replay_protocols@{0,1,2,3,4}/5 random_systems stuffing_bias streams exec \
  boundary_configs $M crc_random directed_basics host_memory | xargs -P ${JOBS:-6} -I{} bash -c 'one {}'
for f in logs/$B.*.log; do echo "$(basename $f .log): $(grep -oE 'PASS=[0-9]+ FAIL=[0-9]+' $f | tail -1)"; grep -hE 'AssertionError: |Error:|error:|REPLAY.*fails' $f | sort -u | cut -c1-260 | head -4; done
