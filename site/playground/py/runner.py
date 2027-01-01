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
DEVICES); they answer on the pins and report what they received. "picture" is up to 120
strings of 160 '#' or '.', put in data memory for vga_pixels. "trace": [first, last]
limits the register trace of a long run to those clks.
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
from protocols.video_peers import HEIGHT, VgaMonitor, pack  # noqa: E402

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


def _watch(s: System, n_engines: int, first: int = 0, last: int = 1 << 32) -> list[list]:
    """Per engine, the (cycle, pc) of every instruction it completes in cycles first to last."""
    done, execute = [[] for _ in range(n_engines)], s._execute

    def executed(e, old, en, *rest):
        execute(e, old, en, *rest)
        if not en.stalled and e < n_engines and first <= s.cycle < last:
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
    "vga": (lambda d: VgaMonitor(d["hsync"], d["vsync"], d["video"]),
            lambda m: {"text": f"{min(len(m.lines), HEIGHT)} of {HEIGHT} lines", "errors": m.errors}),
}


class ConfigError(Exception):
    def __init__(self, text, engine=None):
        super().__init__(text)
        self.engine = engine


class Engines:
    """Up to four programs at once, one per engine, with a device on each set of wires.
    Call advance() until it returns True, then result(). The page does this in small steps
    so that it can draw a VGA picture while the chip scans it out."""

    def __init__(self, cfg: dict):
        engines = cfg["engines"]
        if not 1 <= len(engines) <= 4:
            raise ConfigError("the chip has four engines")
        self.progs = []
        for e, c in enumerate(engines):
            try:
                p = _assemble(c, origin=64 * e)
                if p.origin != 64 * e or len(p.words) > 64:
                    raise AsmError("the program must fit the engine's 64-word bank")
                self.progs.append(p)
            except AsmError as exc:
                raise ConfigError(f"{c.get('title', f'engine {e}')}: {exc}", e) from exc
        self.s = s = System()
        h = Host(s)
        owner = {}
        try:
            if "picture" in cfg:                       # both DMEM banks to the engine that draws it
                e = int(cfg.get("picture_engine", 1))
                h.wr(0x0B, e | e << 2)
                for a, w in enumerate(pack(cfg["picture"])[:1024]):
                    s.host_write_dmem(a, w)
                    s.step()
            for e, (c, p) in enumerate(zip(engines, self.progs)):
                _setup(h, e, c, p)
                for g in c.get("own", []):
                    assert g not in owner, f"GPIO{g} belongs to engines {owner.get(g)} and {e}"
                    owner[g] = e
            h.own(owner)
            self.devices = cfg.get("devices", [])
            self.models = [DEVICES[d["kind"]][0](d) for d in self.devices]
        except (AssertionError, KeyError) as exc:
            raise ConfigError(f"configuration rejected: {exc}") from exc
        self.total = max(1, min(int(cfg.get("cycles", 12000)), 2_000_000))
        self.first, self.last = cfg.get("trace", [0, min(self.total, 50_000)])   # registers: this window only
        self.tx, self.rx = [list(c.get("tx", [])) for c in engines], [[] for _ in engines]
        self.traces, self.pins = [{f: [] for f in TRACE} for _ in engines], []
        self.n, self.error, self.levels = 0, None, _resolve(s, {})
        h.wr(0x00, (1 << len(engines)) - 1)            # all engines start together
        self.done = _watch(s, len(engines), s.cycle + self.first, s.cycle + self.last)

    def advance(self, clks: int) -> bool:
        s, tx, k = self.s, self.tx, len(self.tx)
        levels, models = self.levels, self.models
        try:
            for c in range(self.n, min(self.n + clks, self.total)):
                e = c % k                              # one host access per clk, in turn
                if tx[e] and not s.tx[e].full:
                    s.host_tx_push(e, int(tx[e].pop(0)) & 0xFFFF_FFFF)
                elif s.rx[e].q:
                    self.rx[e].append(s.host_rx_pop(e))
                drive = {}
                for m in models:
                    drive.update(m.step(c, levels))
                levels = _resolve(s, drive)
                if not self.pins or self.pins[-1][1] != levels:
                    self.pins.append([c, levels])
                if self.first <= c < self.last:
                    for i, t in enumerate(self.traces):
                        _sample(t, s, i)
                s.step(ui_in=((levels >> 14) & 0x1F) << 3, uio_in=levels & 0xFF)
                self.n = c + 1
        except AssertionError as exc:
            self.error = f"cycle {self.n}: {exc}"
        self.levels = levels
        return self.error is not None or self.n >= self.total

    def picture(self, start: int) -> list[str] | None:
        """Lines `start` onward that the monitor has drawn, 640 pixels each as hex."""
        for m in self.models:
            if isinstance(m, VgaMonitor):
                return [f"{v:0160x}" for v in m.lines[start:]]
        return None

    def result(self) -> dict:
        """`pins` lists [clk, levels] at every change; `trace` covers clks first to last."""
        return {"ok": self.error is None, "error": self.error, "cycles": self.n, "clk_hz": CLK_HZ,
                "pins": self.pins, "first": self.first,
                "engines": [{"trace": t, "rx": r, **_program(p, d)}
                            for t, r, p, d in zip(self.traces, self.rx, self.progs, self.done)],
                "received": [dict(DEVICES[d["kind"]][1](m), title=d.get("title", d["kind"]))
                             for d, m in zip(self.devices, self.models)]}


def run_engines(cfg: dict) -> dict:
    try:
        r = Engines(cfg)
    except ConfigError as exc:
        out = {"ok": False, "error": str(exc)}
        return out if exc.engine is None else dict(out, engine=exc.engine)
    while not r.advance(100_000):
        pass
    return r.result()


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


_live = None


def start_json(cfg_json: str) -> str:
    """Begin a multi-engine run for the page; continue with step_json."""
    global _live
    try:
        _live = Engines(json.loads(cfg_json))
    except ConfigError as exc:
        return json.dumps({"error": str(exc), "engine": exc.engine})
    return json.dumps({"total": _live.total})


def step_json(clks: int, lines: int) -> str:
    """Run on for `clks`; return the picture lines the monitor drew after the first `lines`."""
    done = _live.advance(clks)
    return json.dumps({"done": done, "at": _live.n, "picture": _live.picture(lines)})


def result_json() -> str:
    return json.dumps(_live.result())
