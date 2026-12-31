"""Record reference-model runs as per-cycle stimulus traces for RTL replay (R33).

`record(fn)` runs `fn` with every `System` the reference model creates swapped
for a recording subclass. Each `step()` is logged as (host ops queued for that
cycle, ui_in, uio_in). Replaying the same trace into rtl/core.v must give the
same state on every cycle. The replay is open-loop: peer models in the protocol
benches react to the pins, but in lockstep the RTL drives the same pins, so the
recorded inputs are exactly what the peers would have driven.
"""
from __future__ import annotations

import sys
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sw"))
import iss.iss as iss_mod  # noqa: E402

_traces: list[list] = []


class RecordingSystem(iss_mod.System):
    def reset(self):
        super().reset()
        self.trace: list = []
        _traces.append(self.trace)

    def step(self, ui_in: int = 0, uio_in: int = 0) -> dict:
        self.trace.append((list(self._ops), ui_in, uio_in))
        return super().step(ui_in, uio_in)


@contextmanager
def recording():
    """Swap System everywhere the model and benches look it up."""
    mods = [m for m in list(sys.modules.values())
            if m is not None and getattr(m, "System", None) is iss_mod.System]
    for m in mods:
        m.System = RecordingSystem
    try:
        yield
    finally:
        for m in mods:
            m.System = iss_mod.System


def record(fn, *args, **kw):
    """Run fn and return (its result, [trace per System it created])."""
    start = len(_traces)
    with recording():
        try:
            result = fn(*args, **kw)
        except Exception as x:  # noqa: BLE001  prototype: full-rate expectations do
            result = x          # not hold; the stimulus is still a valid RTL replay
    return result, _traces[start:]


def to_cycles(trace):
    """Trace -> list of Twin.cycle() kwargs. One op per host port per cycle."""
    out = []
    for ops, ui, uio in trace:
        kw = dict(pad=(uio & 0xFF) | ((ui >> 3) & 0x1F) << 14)
        for kind, a, v in ops:
            key = {"wreg": "wr", "wimem": "imem", "rimem": "rimem", "push": "push",
                   "pop": "pop", "wdmem": "dmem", "rdmem": "rdmem"}[kind]
            assert key not in kw, f"two {kind} ops in one cycle: the RTL has one port"
            kw[key] = {"wr": (a, v), "imem": (a, v), "rimem": a, "push": (a, v), "pop": a,
                       "dmem": (a, v), "rdmem": a}[key]
        out.append(kw)
    return out
