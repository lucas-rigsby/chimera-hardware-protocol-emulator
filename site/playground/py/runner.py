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

Several engines at once: {"engines": [...], "cycles": 12000, "devices": [...]}. Each
entry of `engines` is a config as above with a "title"; entry e runs on engine e from
its own 64-word bank. `devices` are the parts on the other end of the wires (see
DEVICES); they answer on the pins and report what they received.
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
from proto.bench import I2CTarget, Peer, engine_regs  # noqa: E402
from protocols.industrial_peers import DshotEsc  # noqa: E402
from protocols.serial_peers import UartSink      # noqa: E402

CLK_HZ = 50_000_000
NGPIO = 19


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


TRACE = ("pc", "phase", "x", "y", "isr", "osr", "isr_count", "osr_count", "dl", "txl", "rxl")


def _assemble(cfg: dict, origin: int = 0):
    settings = dict(clkdiv=float(cfg.get("clkdiv", 1.0)), fast=False)   # the page has no fast mode
    if "period" in cfg:
        settings["period"] = float(cfg["period"])
    return assemble(cfg["source"], origin=origin, settings=settings, reject=False)


def _setup(h: Host, e: int, cfg: dict, prog):
    r = engine_regs(cfg)
    h.load(e, prog, execctrl=r["execctrl"], shiftctrl=r["shiftctrl"],
           pinctrl=r["pinctrl"], clkdiv=r["clkdiv"])
    if "period" in r:
        h.wr(ENG_BASE(e) + 12, r["period"])
    h.wr(ENG_BASE(e) + 10, int(cfg.get("patmask", 0)))
    h.wr(ENG_BASE(e) + 11, int(cfg.get("patval", 0)))
    h.wr(ENG_BASE(e) + 6, int(cfg.get("crccfg", 0)))
    h.wr(ENG_BASE(e) + 7, int(cfg.get("crcpoly", 0)))


def _sample(t: dict, s: System, n: int):
    e = s.eng[n]
    for k, v in zip(TRACE, (e.pc, 2 if e.delay_cnt else (1 if e.stalled else 0), e.x, e.y, e.isr,
                            e.osr, e.isr_count, e.osr_count, (e.dl - s.cycle) & 0xFFFF_FFFF,
                            s.tx[n].level, s.rx[n].level)):
        t[k].append(v)


def _watch(s: System, n_engines: int) -> list[list]:
    """Per engine, the (cycle, pc) of every instruction it completes from now on."""
    done, execute = [[] for _ in range(n_engines)], s._execute

    def executed(e, old, en, *rest):
        execute(e, old, en, *rest)
        if not en.stalled and e < n_engines:
            done[e].append((s.cycle, old.pc))
    s._execute = executed
    return done


def _program(prog, done) -> dict:
    return {"words": prog.words, "lines": prog.lines, "origin": prog.origin,
            "labels": prog.labels, "timing": _timing(prog, done)}


def run(cfg: dict) -> dict:
    if cfg.get("scenario") == "record_replay":
        return run_record_replay(cfg)
    if "engines" in cfg:
        return run_engines(cfg)
    try:
        prog = _assemble(cfg)
    except AsmError as exc:
        return {"ok": False, "error": str(exc)}
    s = System()
    h = Host(s)
    try:
        _setup(h, 0, cfg, prog)
        if cfg.get("own"):
            h.own({g: 0 for g in cfg["own"]})
        tx = list(cfg.get("tx", []))
    except AssertionError as exc:
        return {"ok": False, "error": f"configuration rejected: {exc}"}
    stim = cfg.get("stimulus", [])
    n = max(1, min(int(cfg.get("cycles", 20000)), 200_000))
    trace = {k: [] for k in ("out", "oe", "inp") + TRACE}
    rx_words = []
    start = s.cycle
    h.wr(0x00, 1)                                  # enable engine 0
    prev_out = 0
    error = None
    done = _watch(s, 1)
    try:
        for c in range(n):
            if tx and not s.tx[0].full:            # host keeps the TX FIFO topped up
                s.host_tx_push(0, int(tx.pop(0)) & 0xFFFF_FFFF)
            elif s.rx[0].q:                        # and drains RX, one op per cycle
                rx_words.append(s.host_rx_pop(0))
            _sample(trace, s, 0)
            ui, uio, v = _drive(s, stim, 0, c, prev_out)
            trace["inp"].append(v)
            s.step(ui_in=ui, uio_in=uio)
            out = s.out_q & ((1 << NGPIO) - 1)
            trace["out"].append(out)
            trace["oe"].append(s.oe_q & ((1 << NGPIO) - 1))
            prev_out = out
    except AssertionError as exc:
        error = f"cycle {s.cycle - start}: {exc}"
    return {"ok": error is None, "error": error, "cycles": len(trace["pc"]),
            "clk_hz": CLK_HZ, "trace": trace, "rx": rx_words, "stats": s.stats,
            **_program(prog, done[0])}


# ------------------------------------------------------------------ several engines
class Ws2812Strip(Peer):
    """A chain of WS2812 LEDs: a high time over 0.6 us is a 1, 24 bits (G, R, B) a color."""

    def __init__(self, pin):
        self.pin, self.prev, self.rise, self.bits, self.colors = pin, 0, 0, "", []

    def step(self, cycle, levels):
        v = levels >> self.pin & 1
        if v and not self.prev:
            self.rise = cycle
        elif self.prev and not v:
            self.bits += "01"[cycle - self.rise > 30]
            if len(self.bits) == 24:
                g, r, b = (int(self.bits[i:i + 8], 2) for i in (0, 8, 16))
                self.colors.append(f"#{r:02x}{g:02x}{b:02x}")
                self.bits = ""
        self.prev = v
        return {}


def _dshot_report(esc: DshotEsc) -> dict:
    return {"text": ", ".join(str(f >> 5) for f in esc.frames), "errors": esc.errors}


# kind -> (model from its config, what the model received)
DEVICES = {
    "uart": (lambda d: UartSink(d["pin"], d["baud"]),
             lambda m: {"text": bytes(m.bytes).decode("latin-1"),
                        "errors": ["framing error"] * m.framing_errors}),
    "ws2812": (lambda d: Ws2812Strip(d["pin"]), lambda m: {"colors": m.colors, "errors": []}),
    "dshot": (lambda d: DshotEsc(d["pin"], d["rate"]), _dshot_report),
    "i2c": (lambda d: I2CTarget(d["scl"], d["sda"], d["address"]),
            lambda m: {"text": " ".join(f"{b:02x}" for t in m.transactions for b in t), "errors": []}),
}


def run_engines(cfg: dict) -> dict:
    """Up to four programs at once, one per engine, with a device on each set of wires."""
    engines = cfg["engines"]
    if not 1 <= len(engines) <= 4:
        return {"ok": False, "error": "the chip has four engines"}
    progs = []
    for e, c in enumerate(engines):
        try:
            p = _assemble(c, origin=64 * e)
            if p.origin != 64 * e or len(p.words) > 64:
                raise AsmError("the program must fit the engine's 64-word bank")
            progs.append(p)
        except AsmError as exc:
            return {"ok": False, "error": f"{c.get('title', f'engine {e}')}: {exc}", "engine": e}
    s = System()
    h = Host(s)
    owner = {}
    try:
        for e, (c, p) in enumerate(zip(engines, progs)):
            _setup(h, e, c, p)
            for g in c.get("own", []):
                assert g not in owner, f"GPIO{g} belongs to engines {owner.get(g)} and {e}"
                owner[g] = e
        h.own(owner)
        models = [DEVICES[d["kind"]][0](d) for d in cfg.get("devices", [])]
    except (AssertionError, KeyError) as exc:
        return {"ok": False, "error": f"configuration rejected: {exc}"}
    n, k = max(1, min(int(cfg.get("cycles", 12000)), 50_000)), len(engines)
    tx, rx = [list(c.get("tx", [])) for c in engines], [[] for _ in engines]
    traces, pins = [{f: [] for f in TRACE} for _ in engines], []
    start, error, levels = s.cycle, None, _resolve(s, {})
    h.wr(0x00, (1 << k) - 1)                       # all engines start in the same clk
    done = _watch(s, k)
    try:
        for c in range(n):
            e = c % k                              # one host access per clk, in turn
            if tx[e] and not s.tx[e].full:
                s.host_tx_push(e, int(tx[e].pop(0)) & 0xFFFF_FFFF)
            elif s.rx[e].q:
                rx[e].append(s.host_rx_pop(e))
            drive = {}
            for m in models:
                drive.update(m.step(c, levels))
            levels = _resolve(s, drive)
            pins.append(levels)
            for i, t in enumerate(traces):
                _sample(t, s, i)
            s.step(ui_in=((levels >> 14) & 0x1F) << 3, uio_in=levels & 0xFF)
    except AssertionError as exc:
        error = f"cycle {s.cycle - start}: {exc}"
    return {"ok": error is None, "error": error, "cycles": len(pins), "clk_hz": CLK_HZ, "pins": pins,
            "engines": [{"trace": t, "rx": r, **_program(p, d)}
                        for t, r, p, d in zip(traces, rx, progs, done)],
            "received": [dict(DEVICES[d["kind"]][1](m), title=d.get("title", d["kind"]))
                         for d, m in zip(cfg.get("devices", []), models)]}


def _resolve(s: System, drive: dict) -> int:
    """Pin levels with pull-ups: every driver of a pin, chip or device, can pull it low."""
    on = s.oe_q | 0x3F00                           # uo_out (GPIO8-13) is always driven
    lv = ~on | s.out_q
    for g, v in drive.items():
        if not v:
            lv &= ~(1 << g)
    return lv & ((1 << NGPIO) - 1)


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
