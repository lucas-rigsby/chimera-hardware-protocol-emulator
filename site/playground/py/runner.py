"""Playground runner: assemble a program, run it on the cycle-exact ISS, and
return a per-cycle trace as JSON-able data.

This is the bridge the browser page calls through Pyodide. It uses the real
assembler (sw/asm) and reference model (sw/iss) unchanged, so the waveforms you
see are the same cycles the RTL is checked against (spec R33).

Config (all fields optional except `source`):
{
  "source": "...asm...",
  "clkdiv": 1.0,                 # R9, int + fraction
  "period": 434.02734375,        # R12 PERIOD, int + fraction (/256)
  "pins": {"out_base":0, "out_count":0, "set_base":0, "set_count":0,
           "in_base":0, "side_base":0, "jmp_pin":0},
  "shift": {"autopush":false, "autopull":false, "in_right":true, "out_right":true,
            "push_thresh":32, "pull_thresh":32, "join_rx":false, "join_tx":false},
  "patmask": 0, "patval": 0,
  "crccfg": 0, "crcpoly": 0,     # R13
  "own": [8],                    # GPIOs engine 0 drives
  "names": {"8": "TX"},          # signal names shown beside the waveform
  "tx": [85, 65],                # words pushed to the TX FIFO before start
  "cycles": 20000,
  "stimulus": [ {"gpio":3, "kind":"clock", "period":40, "phase":0},
                {"gpio":4, "kind":"edges", "edges":[[100,1],[400,0]]},
                {"gpio":2, "kind":"loop", "from":0} ],
  "scenario": "record_replay" (optional, see run_record_replay)
}
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Browser: runner.py sits beside asm/ and iss/ in /py. Repo: site/playground -> ../../sw.
for cand in [HERE, HERE / "py"] + [p / "sw" for p in HERE.parents]:
    if (cand / "iss" / "iss.py").exists():
        sys.path.insert(0, str(cand))
        break

from asm.asm import AsmError, assemble          # noqa: E402
from asm.timing import Analysis                 # noqa: E402
from iss.iss import ENG_BASE, Host, System, record_replay, replay_error  # noqa: E402

CLK_HZ = 50_000_000
NGPIO = 19


def _fixed(v: float, int_bits: int) -> tuple[int, int]:
    whole = int(v)
    frac = int(round((v - whole) * 256))
    if frac == 256:
        whole, frac = whole + 1, 0
    assert 0 <= whole < (1 << int_bits), "value out of range"
    return whole, frac


def _pad_in(stim, cycle: int, prev_out: int) -> int:
    """GPIO input levels (bits 0-18) for this cycle from the stimulus list."""
    v = 0
    for s in stim:
        g, kind = s["gpio"], s["kind"]
        if kind == "clock":
            per = max(2, int(s.get("period", 40)))
            bit = ((cycle + int(s.get("phase", 0))) // (per // 2)) & 1
        elif kind == "edges":
            bit = int(s.get("initial", 0))
            for t, lv in s.get("edges", []):
                if cycle >= t:
                    bit = lv
        elif kind == "loop":
            bit = (prev_out >> int(s["from"])) & 1
        elif kind == "uart":                       # an 8N1 frame stream from bytes
            bit = _uart_level(s, cycle)
        else:
            raise ValueError(f"unknown stimulus kind {kind}")
        v |= (bit & 1) << g
    return v


def _uart_level(s, cycle):
    baud = float(s.get("baud", 115200))
    clks = CLK_HZ / baud
    start = int(s.get("start", 200))
    t = cycle - start
    if t < 0:
        return 1
    frame = 10 * clks + float(s.get("gap", 0))
    data = s.get("bytes", [])
    i = int(t // frame)
    if i >= len(data):
        return 1
    k = int((t - i * frame) // clks)
    if k == 0:
        return 0
    if 1 <= k <= 8:
        return (data[i] >> (k - 1)) & 1
    return 1


def _drive(sysm: System, stim, ui_prev: int, cycle: int, prev_out: int):
    v = _pad_in(stim, cycle, prev_out)
    uio_in = v & 0xFF
    ui_in = ((v >> 14) & 0x1F) << 3
    return ui_in, uio_in, v


def run(cfg: dict) -> dict:
    if cfg.get("scenario") == "record_replay":
        return run_record_replay(cfg)
    src = cfg["source"]
    try:
        settings = dict(clkdiv=float(cfg.get("clkdiv", 1.0)), fast=False)   # the page has no fast mode
        if "period" in cfg:
            settings["period"] = float(cfg["period"])
        prog = assemble(src, settings=settings, reject=False)
    except AsmError as exc:
        return {"ok": False, "error": str(exc)}
    s = System()
    h = Host(s)
    pins = cfg.get("pins", {})
    sh = cfg.get("shift", {})
    shiftctrl = (int(bool(sh.get("autopush"))) | int(bool(sh.get("autopull"))) << 1
                 | int(sh.get("in_right", True)) << 2 | int(sh.get("out_right", True)) << 3
                 | (int(sh.get("push_thresh", 32)) & 63) << 4
                 | (int(sh.get("pull_thresh", 32)) & 63) << 10
                 | int(bool(sh.get("join_tx"))) << 16 | int(bool(sh.get("join_rx"))) << 17)
    pinctrl = (int(pins.get("out_base", 0)) | int(pins.get("out_count", 0)) << 5
               | int(pins.get("set_base", 0)) << 11 | int(pins.get("set_count", 0)) << 16
               | int(pins.get("in_base", 0)) << 20 | int(pins.get("side_base", 0)) << 25)
    ci, cf = _fixed(float(cfg.get("clkdiv", 1.0)), 16)
    try:
        h.load(0, prog, execctrl=int(pins.get("jmp_pin", 0)) << 16, shiftctrl=shiftctrl,
               pinctrl=pinctrl, clkdiv=ci << 16 | cf << 8)
        if "period" in cfg:
            pi, pf = _fixed(float(cfg["period"]), 16)   # R12: 16.8
            h.wr(ENG_BASE(0) + 12, pi << 8 | pf)
        h.wr(ENG_BASE(0) + 10, int(cfg.get("patmask", 0)))
        h.wr(ENG_BASE(0) + 11, int(cfg.get("patval", 0)))
        h.wr(ENG_BASE(0) + 6, int(cfg.get("crccfg", 0)))
        h.wr(ENG_BASE(0) + 7, int(cfg.get("crcpoly", 0)))
        if cfg.get("own"):
            h.own({g: 0 for g in cfg["own"]})
        tx = list(cfg.get("tx", []))
    except AssertionError as exc:
        return {"ok": False, "error": f"configuration rejected: {exc}"}
    stim = cfg.get("stimulus", [])
    n = max(1, min(int(cfg.get("cycles", 20000)), 200_000))
    trace = {k: [] for k in ("out", "oe", "inp", "pc", "phase", "x", "y", "isr", "osr",
                             "isr_count", "osr_count", "dl", "txl", "rxl")}
    rx_words = []
    start = s.cycle
    h.wr(0x00, 1)                                  # enable engine 0
    prev_out = 0
    error = None
    done, execute = [], s._execute

    def executed(e, old, en, *rest):
        execute(e, old, en, *rest)
        if not en.stalled:
            done.append((s.cycle, old.pc))
    s._execute = executed
    try:
        for c in range(n):
            if tx and not s.tx[0].full:            # host keeps the TX FIFO topped up
                s.host_tx_push(0, int(tx.pop(0)) & 0xFFFF_FFFF)
            elif s.rx[0].q:                        # and drains RX, one op per cycle
                rx_words.append(s.host_rx_pop(0))
            e = s.eng[0]
            trace["pc"].append(e.pc)
            trace["phase"].append(2 if e.delay_cnt else (1 if e.stalled else 0))
            trace["x"].append(e.x)
            trace["y"].append(e.y)
            trace["isr"].append(e.isr)
            trace["osr"].append(e.osr)
            trace["isr_count"].append(e.isr_count)
            trace["osr_count"].append(e.osr_count)
            trace["dl"].append((e.dl - s.cycle) & 0xFFFF_FFFF)
            trace["txl"].append(s.tx[0].level)
            trace["rxl"].append(s.rx[0].level)
            ui, uio, v = _drive(s, stim, 0, c, prev_out)
            trace["inp"].append(v)
            o = s.step(ui_in=ui, uio_in=uio)
            out = s.out_q & ((1 << NGPIO) - 1)
            trace["out"].append(out)
            trace["oe"].append(s.oe_q & ((1 << NGPIO) - 1))
            prev_out = out
    except AssertionError as exc:
        error = f"cycle {s.cycle - start}: {exc}"
    timing = _timing(prog, done)
    return {"ok": error is None, "error": error, "cycles": len(trace["pc"]),
            "clk_hz": CLK_HZ, "words": prog.words, "lines": prog.lines,
            "origin": prog.origin, "labels": prog.labels, "trace": trace,
            "rx": rx_words, "stats": s.stats, "timing": timing}


def _timing(prog, done) -> list[dict]:
    """The `.timing` limits (R38): what any path can take, from the assembler, and what
    this run took. `done` lists (cycle, pc) of every completed instruction."""
    out = []
    for b in prog.bounds:
        r = dict(frm=b.frm, to=b.to, min=b.min, max=b.max, lo=b.lo, hi=b.hi, ok=b.ok, error=b.error)
        seen, start = [], None
        if not b.error:
            a, z = prog.labels[b.frm], prog.labels[b.to]
            inside = Analysis(prog, **prog.assume).segment(a, z)
            for c, pc in done:
                if pc == z and start is not None:
                    seen.append(c - start)
                start = c if pc == a else start if pc in inside and pc != z else None
        out.append(dict(r, count=len(seen), seen_min=min(seen, default=None), seen_max=max(seen, default=None)))
    return out


def run_record_replay(cfg: dict) -> dict:
    """R37 scenario: drive the edge list onto GPIO0..n-1, record on engine 0,
    replay on engine 1 onto GPIO2.., and return both edge lists."""
    n_pins = int(cfg.get("n_pins", 2))
    edges = [(int(t), int(v)) for t, v in cfg.get("edges", [])]
    try:
        ins, outs = record_replay(edges, n_pins=n_pins)
    except AssertionError as exc:
        return {"ok": False, "error": str(exc)}
    same, err = replay_error(ins, outs)
    off = (outs[0][0] - ins[0][0]) if ins and outs else 0
    return {"ok": True, "scenario": "record_replay", "n_pins": n_pins, "in_edges": ins,
            "out_edges": outs, "same": same, "max_error": err, "offset": off,
            "clk_hz": CLK_HZ}


def run_json(cfg_json: str) -> str:
    return json.dumps(run(json.loads(cfg_json)))
