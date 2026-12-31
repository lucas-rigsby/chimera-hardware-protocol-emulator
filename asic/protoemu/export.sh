#!/bin/sh
# Copy this Tiny Tapeout project into the root of its own repository (the TT
# GitHub actions expect info.yaml, src/ and test/ at the repository root).
# The RTL in src/ is symlinks into the repository's rtl/; they become real files.
# gds/, lef/ and gl/ (the finished layout) live only in that repository and are kept.
#   ./export.sh <path to the checkout of the TT repository>
set -eu
dest=${1:?usage: ./export.sh <dest>}
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$dest"
rsync -aL --delete \
  --exclude .git --exclude export.sh --exclude 'test/sim_build' --exclude 'test/__pycache__' \
  --exclude 'test/results.xml' --exclude '*.fst' --exclude 'tt/' --exclude runs \
  --exclude 'src/config_merged.json' --exclude 'src/user_config.json' --exclude tt_submission \
  --exclude /gds --exclude /lef --exclude /gl \
  "$here/" "$dest/"
echo "exported $here -> $dest"
