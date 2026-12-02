"""Decode a bench Capture with sigrok's protocol decoders (third-party, independent
of our firmware and peer models). Requires `sigrok-cli` (brew install sigrok-cli).

    anns = decode(cap, "uart", {"rx": 8}, {"baudrate": 115200}, "rx-data")
    [a.text for a in anns]  -> ["55", "41"]

Channels map decoder channel names to GPIO numbers. The capture is written as
sigrok's raw `binary` input: one byte per clk, up to 8 channels, at 50 MS/s, so
annotation sample numbers are clk numbers.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .bench import CLK_HZ, Capture

SIGROK = shutil.which("sigrok-cli")


@dataclass
class Ann:
    start: int          # first clk
    end: int            # last clk
    decoder: str
    cls: str
    text: str


_LINE = re.compile(r"^(\d+)-(\d+)\s+([\w-]+):\s*(.*)$")


def available() -> bool:
    return SIGROK is not None


def decode(cap: Capture, decoder: str, channels: dict, options: dict | None = None,
           ann: str | None = None, stack: list | None = None) -> list[Ann]:
    """Run one decoder (optionally with stacked decoders) over the capture.

    channels: decoder channel name -> GPIO number, e.g. {"scl": 1, "sda": 0}.
    options:  decoder options, e.g. {"baudrate": 115200}.
    ann:      annotation filter, e.g. "rx-data" (decoder=class syntax is built here).
    stack:    further decoders, e.g. [("i2cfilter", {...})].
    """
    if SIGROK is None:
        raise RuntimeError("sigrok-cli not found: brew install sigrok-cli")
    gpios = list(channels.values())
    assert len(gpios) <= 8, "binary capture holds at most 8 channels"
    order = sorted(set(gpios))
    n = cap.cycles
    data = bytearray(n)
    for bit, g in enumerate(order):
        lv = cap.levels[g]
        for c in range(n):
            if lv[c]:
                data[c] |= 1 << bit
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "cap.bin"
        f.write_bytes(bytes(data))
        # sigrok's binary input names its channels "0".."7"
        spec = decoder + "".join(f":{k}={order.index(g)}" for k, g in channels.items())
        spec += "".join(f":{k}={v}" for k, v in (options or {}).items())
        cmd = [SIGROK, "-i", str(f), "-I", f"binary:numchannels=8:samplerate={CLK_HZ}",
               "-P", ",".join([spec] + [s + "".join(f":{k}={v}" for k, v in o.items())
                                        for s, o in (stack or [])]),
               "--protocol-decoder-samplenum"]
        if ann:
            top = (stack[-1][0] if stack else decoder)
            cmd += ["-A", f"{top}={ann}"]
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    # sigrok-cli exits 0 even when a channel name is wrong, and the decoder then
    # silently falls back to defaults: treat any stderr complaint as a failure.
    if out.returncode != 0 or "No channel" in out.stderr or "rror" in out.stderr:
        raise RuntimeError(f"sigrok-cli failed: {out.stderr.strip()}\n{' '.join(cmd)}")
    anns = []
    for line in out.stdout.splitlines():
        m = _LINE.match(line.strip())
        if m:
            anns.append(Ann(int(m[1]), int(m[2]), m[3], ann or "", m[4].strip()))
    return anns
