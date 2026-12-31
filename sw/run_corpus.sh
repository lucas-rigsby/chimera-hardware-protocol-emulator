#!/bin/bash
# Protocol corpus on the model, split over JOBS processes; ISS_FAST=1 runs it in fast mode.
# Usage: [ISS_FAST=1] [JOBS=7] sw/run_corpus.sh [pytest -k expression]
cd "$(dirname "$0")/.."; export PATH=$PWD/.venv/bin:$PATH:/opt/homebrew/bin
J=${JOBS:-7}; T=$(mktemp -d)
python3 -m pytest -q -p no:cacheprovider --collect-only sw/protocols ${1:+-k "$1"} 2>/dev/null | grep '::' > $T/ids
for i in $(seq 0 $((J-1))); do
  awk -v j=$J -v i=$i 'NR%j==i' $T/ids > $T/ids$i
  [ -s $T/ids$i ] && (python3 - "$T/ids$i" <<'PY' > $T/out$i 2>&1
import sys, pytest
ids = open(sys.argv[1]).read().splitlines()
sys.exit(pytest.main(["-q", "-p", "no:cacheprovider", "--tb=line", "--durations=4", *ids]))
PY
  ) &
done; wait
grep -hE '^FAILED|^ERROR' $T/out* | sort
grep -hE '^[0-9.]+s call' $T/out* | sort -rn | head -5
echo "collected $(wc -l < $T/ids)"; grep -hE '(passed|failed).* in ' $T/out*
rm -rf "$T"
