"""Peer models and a fast-forward bench for the IR and media corpus.

IR remotes and HDMI-CEC run at millisecond bit times: one NEC frame is 108 ms,
5.4 M clks. The ISS costs about 30 us per clk in Python, so `FastBench` skips
stretches of clks that cannot change anything. A stretch is skipped only when
all of these hold:

- the host has nothing to push or pop;
- engine 0 is the only enabled engine, runs at CLKDIV 1.0, has no delay or
  pending EXEC, and has been stalled on a WAIT for at least one cycle;
- the resolved pin levels and both synchronizer flops have been equal for
  two cycles;
- every peer declares a horizon (the first clk >= now at which it could
  change its drive or needs to look at the pins), and the skip stops two clks
  before it;
- for a WAIT that can complete on its deadline (deadline, deadline+, or the
  timeout bit), the skip stops two clks before D is reached.

During such a stretch the ISS would re-issue the same stalled WAIT every clk,
with the same side-set, and nothing else. The skip advances CYCLE and the
`stall` (and `sideset`) statistics by the same amount, so the end state is
the one the plain bench reaches. `test_media.py` checks that bit for bit
against `proto.bench.Bench` on whole runs (levels, RX words, ISS state, stats).

Peers here are written from the protocol standards, not from the firmware.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from iss.iss import M32, NGPIO, Instr  # noqa: E402
from proto.bench import CLK_HZ, G, Bench, Capture, Peer  # noqa: E402

FOREVER = 1 << 62


def us(t: float) -> int:
    """Microseconds to clks at 50 MHz."""
    return round(t * CLK_HZ / 1e6)


# ---------------------------------------------------------------- fast bench
class FastBench(Bench):
    """`Bench` with exact fast-forward over idle stalls (see module docstring).

    Capture.levels[g] is a bytearray (indexable like the plain bench's lists).
    `fast=False` runs every clk, for the equivalence check.
    """

    def __init__(self, cfg: dict, fast: bool = True):
        super().__init__(cfg)
        self.fast = fast
        self.skipped = 0
        self.stable = 0

    def _horizon(self, c: int, levels: int) -> int:
        h = FOREVER
        for p in self.peers:
            fn = getattr(p, "horizon", None)
            if fn is None:
                return c                      # a peer that cannot promise anything
            h = min(h, fn(c, levels))
        return h

    def _skippable(self, levels: int, prev: int, prev2: int):
        """Clks that may be skipped from now on the engine side, or 0."""
        s = self.sys
        if self.tx and not s.tx[0].full:
            return 0
        if s.rx[0].q:
            return 0
        if levels != prev or prev != prev2 or self.stable < 9:    # interleave: the engine
            return 0                                              # looks once per slot
        pad = (levels & 0xFF) | (((levels >> 14) & 0x1F) << 14)
        if s.sync1 != pad or s.sync2 != pad or s.loopback:
            return 0
        if any(en.enabled for en in s.eng[1:]) or s._ops or s.bank_busy:
            return 0
        en = s.eng[0]
        if not en.enabled or not en.stalled or en.delay_cnt or en.exec_pending:
            return 0
        if en.cfg.clkdiv != 0x0001_0000:
            return 0
        ins = Instr.decode(s.imem[en.pc])
        if ins.op == 4 and ins.f(18, 16) == 0b101 and not self.tx and s.tx[0].empty:
            return FOREVER                    # blocking PULL, and the host has no more words
        if ins.op != 1:
            return 0
        src, tmo = ins.f(17, 15), ins.f(14, 14)
        if src == 2:                          # irq: only this engine runs, but keep it simple
            return 0
        if src in (3, 5) or tmo:
            left = (en.dl - s.cycle) & M32
            if left >= 1 << 31:               # already reached: it completes now
                return 0
            return max(0, left - 8)
        return FOREVER

    def run(self, cycles: int, capture=None) -> Capture:
        s = self.sys
        cap = Capture()
        gpios = list(capture or range(NGPIO))
        cap.levels = {g: bytearray() for g in gpios}
        self.host.wr(0x00, 1)
        drive: dict = {}
        levels = prev = prev2 = self.resolve(drive)
        c = 0
        while c < cycles:
            if self.fast:
                k = min(self._skippable(levels, prev, prev2), cycles - c)
                if k > 2:
                    k = min(k, self._horizon(c, levels) - c - 2)
                k &= ~3                       # keep the interleave phase
                if k > 2:
                    for g in gpios:
                        cap.levels[g].extend(bytes([(levels >> g) & 1]) * k)
                    en = s.eng[0]
                    ins = Instr.decode(s.imem[en.pc])
                    s.cycle = (s.cycle + k) & M32
                    s.stats["stall"] = s.stats.get("stall", 0) + k // G
                    s.stats[f"op{ins.op}"] = s.stats.get(f"op{ins.op}", 0) + k // G
                    side_n = en.cfg.g("execctrl", 23, 21)
                    if side_n and (not en.cfg.g("execctrl", 24, 24) or ins.side & 16):
                        s.stats["sideset"] = s.stats.get("sideset", 0) + k // G
                    self.skipped += k
                    c += k
                    continue
            if self.tx and not s.tx[0].full:
                s.host_tx_push(0, int(self.tx.pop(0)) & 0xFFFF_FFFF)
            elif s.rx[0].q:
                cap.rx.append(s.host_rx_pop(0))
            drive = {}
            for p in self.peers:
                drive.update({g: (v & drive.get(g, 1)) for g, v in p.step(c, levels).items()})
            prev2, prev = prev, levels
            levels = self.resolve(drive)
            self.stable = self.stable + 1 if levels == prev else 0
            for g in gpios:
                cap.levels[g].append((levels >> g) & 1)
            s.step(ui_in=((levels >> 14) & 0x1F) << 3, uio_in=levels & 0xFF)
            c += 1
        cap.cycles = cycles
        cap.stats = dict(s.stats)
        return cap


def iss_state(b: Bench) -> dict:
    """Everything architectural in the ISS, for the fast/plain equivalence check."""
    s = b.sys
    en = s.eng[0]
    return dict(cycle=s.cycle, pc=en.pc, x=en.x, y=en.y, isr=en.isr, osr=en.osr, dl=en.dl,
                pacc=en.pacc, stamp=en.stamp, snap=en.snap, timeout=en.timeout,
                isr_count=en.isr_count, osr_count=en.osr_count, out=s.out_q, oe=s.oe_q,
                sync=(s.sync1, s.sync2), tx=list(s.tx[0].q), rx=list(s.rx[0].q))


# ---------------------------------------------------------------- helpers
class _Edges:
    """Edge tracker on one pin. With inv=1 the pin is inverted first, so an
    active-high line reads like the active-low one the decoders are written for."""

    def __init__(self, pin: int, idle: int = 1, inv: int = 0):
        self.pin, self.prev, self.inv = pin, idle, inv

    def edge(self, levels: int):
        v = ((levels >> self.pin) & 1) ^ self.inv
        e = None if v == self.prev else ("rise" if v else "fall")
        self.prev = v
        return v, e


class Waveform(Peer):
    """Drives a precomputed list of (start_clk, level) segments on one pin.
    Push-pull from the peer's side; the pin is released (idle) outside them."""

    def __init__(self, pin: int, segments: list[tuple[int, int]], idle: int = 1):
        self.pin, self.seg, self.idle = pin, sorted(segments), idle
        self.pins = (pin,)
        self.i = 0

    def _level(self, c: int) -> int:
        while self.i + 1 < len(self.seg) and self.seg[self.i + 1][0] <= c:
            self.i += 1
        if not self.seg or c < self.seg[0][0]:
            return self.idle
        return self.seg[self.i][1]

    def step(self, cycle, levels):
        return {self.pin: self._level(cycle)}

    def horizon(self, c, levels):
        for t, _ in self.seg:
            if t >= c:
                return t
        return FOREVER


# ---------------------------------------------------------------- NEC IR
NEC_UNIT = 562.5    # us


def nec_frame_bits(addr: int, cmd: int) -> int:
    """Classic NEC: address, ~address, command, ~command, each LSB first."""
    return (addr & 0xFF) | (~addr & 0xFF) << 8 | (cmd & 0xFF) << 16 | (~cmd & 0xFF) << 24


def nec_waveform(frames, start_us: float = 1000.0, active_low: bool = True,
                 scale: float = 1.0):
    """Demodulated NEC segments (the output of an IR receiver module).

    frames: a list of 32-bit frame words, or None for a repeat code. Frames
    start every 108 ms as the NEC standard requires. scale > 1 runs the whole
    waveform that many times faster (for the plain-bench equivalence check)."""
    on, off = (0, 1) if active_low else (1, 0)
    segs = []

    def us(t):                                   # noqa: F811 (scaled clks)
        return round(t / scale * CLK_HZ / 1e6)

    for k, f in enumerate(frames):
        t = start_us + k * 108_000.0
        segs.append((us(t), on))
        t += 16 * NEC_UNIT                       # 9 ms AGC burst
        segs.append((us(t), off))
        if f is None:
            t += 4 * NEC_UNIT                    # 2.25 ms space: repeat code
        else:
            t += 8 * NEC_UNIT                    # 4.5 ms space
            for i in range(32):
                segs.append((us(t), on))
                t += NEC_UNIT
                segs.append((us(t), off))
                t += (3 if (f >> i) & 1 else 1) * NEC_UNIT
        segs.append((us(t), on))                 # final 562.5 us burst
        t += NEC_UNIT
        segs.append((us(t), off))
    return segs


class NecReceiver(Peer):
    """NEC receiver as a real IR decoder chip would do it: measures mark and
    space widths of the demodulated signal (active low, or active high for an
    LED drive line) on edges, with +/-15%
    tolerance, and records ("frame", word) or ("repeat",). Purely edge driven."""

    TOL = 0.15

    def __init__(self, pin: int, active_low: bool = True, carrier_hz: float | None = None):
        self.e = _Edges(pin, inv=int(not active_low))
        self.pins = ()
        self.fall = self.rise = None
        self.state, self.bits, self.n = "idle", 0, 0
        # carrier_hz: the pin carries the modulated LED drive (active high);
        # demodulate like an IR receiver module: active while carrier rising
        # edges keep coming, released 1.5 carrier periods after the last one.
        self.carrier = None if carrier_hz is None else 1.5 * CLK_HZ / carrier_hz
        self.raw_prev = 0
        self.last_rise = None
        self.got: list = []
        self.errors: list = []

    def _is(self, width_clk, units):
        want = us(units * NEC_UNIT)
        return abs(width_clk - want) <= self.TOL * want

    def _demod(self, cycle, levels):
        raw = (levels >> self.e.pin) & 1
        if raw and not self.raw_prev:
            self.last_rise = cycle
        self.raw_prev = raw
        active = self.last_rise is not None and cycle - self.last_rise <= self.carrier
        v = 0 if active else 1                       # active low, like a receiver module
        e = None if v == self.e.prev else ("rise" if v else "fall")
        self.e.prev = v
        return v, e

    def step(self, cycle, levels):
        v, e = self._demod(cycle, levels) if self.carrier else self.e.edge(levels)
        if e == "fall":
            if self.rise is not None and self.fall is not None:
                space = cycle - self.rise
                if self.state == "lead":
                    if self._is(space, 8):
                        self.state, self.bits, self.n = "data", 0, 0
                    elif self._is(space, 4):
                        self.state = "repeat"
                    else:
                        self.state = "idle"
                elif self.state == "data":
                    if self._is(space, 1) or self._is(space, 3):
                        self.bits |= int(self._is(space, 3)) << self.n
                        self.n += 1
                        if self.n == 32:
                            self.state = "stop"
                    else:
                        self.errors.append(("space", cycle, space))
                        self.state = "idle"
            self.fall = cycle
        elif e == "rise" and self.fall is not None:
            mark = cycle - self.fall
            if self._is(mark, 16):
                self.state = "lead"
            elif self.state == "stop" and self._is(mark, 1):
                self.got.append(("frame", self.bits))
                self.state = "idle"
            elif self.state == "repeat" and self._is(mark, 1):
                self.got.append(("repeat",))
                self.state = "idle"
            elif self.state == "data" and not self._is(mark, 1):
                self.errors.append(("mark", cycle, mark))
                self.state = "idle"
            self.rise = cycle
        return {}

    def horizon(self, c, levels):
        if self.carrier and self.e.prev == 0:        # demodulator still active
            return self.last_rise + int(self.carrier) + 1
        return FOREVER


# ---------------------------------------------------------------- RC-5
RC5_HALF = 889.0    # us


def rc5_word(addr: int, cmd: int, toggle: int, extended: bool = False) -> int:
    """14-bit RC-5 frame, MSB first: S1, S2 (~C6 in RC-5X), T, A4..A0, C5..C0."""
    s2 = (~cmd >> 6) & 1 if extended else 1
    return 1 << 13 | s2 << 12 | (toggle & 1) << 11 | (addr & 31) << 6 | (cmd & 63)


class Rc5Receiver(Peer):
    """RC-5 Manchester decoder on the demodulated (active-low) line: classifies
    each interval between edges as one or two half-bits (+/-25%), and recovers
    bits at mid-bit transitions (mark in the second half = 1). Edge driven."""

    def __init__(self, pin: int, active_low: bool = True):
        self.e = _Edges(pin, inv=int(not active_low))
        self.pins = ()
        self.last = None
        self.halves: list[int] = []         # active(1)/inactive(0) per half-bit
        self.got: list[int] = []
        self.errors: list = []

    def _flush(self):
        h = self.halves
        if len(h) % 2:
            h.append(0)                      # final inactive half after a 0 bit... or idle
        bits, ok = [], True
        for i in range(0, len(h), 2):
            if (h[i], h[i + 1]) == (0, 1):
                bits.append(1)
            elif (h[i], h[i + 1]) == (1, 0):
                bits.append(0)
            else:
                ok = False
        if ok and len(bits) == 14:
            self.got.append(int("".join(map(str, bits)), 2))
        elif h:
            self.errors.append(("frame", list(h)))
        self.halves = []

    def step(self, cycle, levels):
        v, e = self.e.edge(levels)
        half = us(RC5_HALF)
        if e is None:
            if self.halves and self.last is not None and cycle - self.last > 3 * half:
                self._flush()
            return {}
        active_before = 1 if v == 1 else 0        # the level that just ended (active low)
        if self.last is None or not self.halves and e == "fall":
            # frame start: the first mark begins mid-way through S1
            self.halves = [0]
        else:
            n = (cycle - self.last) / half
            if 0.75 <= n <= 1.25:
                self.halves += [active_before]
            elif 1.75 <= n <= 2.25:
                self.halves += [active_before] * 2
            elif self.halves:
                if len(self.halves) > 1:
                    self.errors.append(("interval", cycle, n))
                self.halves = [0] if e == "fall" else []
        self.last = cycle
        return {}

    def horizon(self, c, levels):
        if self.halves and self.last is not None:
            return self.last + 3 * us(RC5_HALF) + 1
        return FOREVER


# ---------------------------------------------------------------- I2S
class I2SReceiver(Peer):
    """I2S (Philips) receiver: samples SD on BCLK rising; the word for a
    channel starts one BCLK after WS changes, MSB first. Records
    (channel, word, nbits) where channel 0 = left (WS low)."""

    def __init__(self, bclk: int, ws: int, sd: int):
        self.bclk, self.ws, self.sd = bclk, ws, sd
        self.pins = ()
        self.prev_bclk = 0
        self.prev_ws = 1          # as if a right word came before: WS low starts left
        self.cur_ch = None
        self.word = self.n = 0
        self.got: list[tuple[int, int, int]] = []

    def step(self, cycle, levels):
        b, w, d = (levels >> self.bclk) & 1, (levels >> self.ws) & 1, (levels >> self.sd) & 1
        if b and not self.prev_bclk:
            # this bit belongs to the channel selected by WS one BCLK ago
            if self.cur_ch is not None:
                self.word, self.n = (self.word << 1) | d, self.n + 1
            if w != self.prev_ws:
                if self.cur_ch is not None:
                    self.got.append((self.cur_ch, self.word, self.n))
                self.cur_ch, self.word, self.n = w, 0, 0
            self.prev_ws = w
        self.prev_bclk = b
        return {}


# ---------------------------------------------------------------- UART / MIDI
class UartSink(Peer):
    """8N1 receiver: start-bit edge, samples at bit centers, checks the stop bit."""

    def __init__(self, pin: int, baud: int):
        self.pin, self.bit = pin, CLK_HZ / baud
        self.pins = ()
        self.t0 = None
        self.k = 0
        self.byte = 0
        self.got: list[int] = []
        self.errors: list = []
        self.prev = 1

    def _next_sample(self):
        return self.t0 + round((self.k + 0.5) * self.bit)

    def step(self, cycle, levels):
        v = (levels >> self.pin) & 1
        if self.t0 is None:
            if self.prev and not v:
                self.t0, self.k, self.byte = cycle, 0, 0
        elif cycle == self._next_sample():
            if self.k == 0 and v:
                self.t0 = None                      # glitch, not a start bit
            elif 1 <= self.k <= 8:
                self.byte |= v << (self.k - 1)
            elif self.k == 9:
                (self.got if v else self.errors).append(self.byte)
                self.t0 = None
            self.k += 1
        self.prev = v
        return {}

    def horizon(self, c, levels):
        return FOREVER if self.t0 is None else self._next_sample()


def midi_parse(data: list[int]) -> list[tuple]:
    """Channel voice messages from a MIDI byte stream (running status honored)."""
    out, status, args = [], None, []
    sizes = {0x80: 2, 0x90: 2, 0xA0: 2, 0xB0: 2, 0xC0: 1, 0xD0: 1, 0xE0: 2}
    for b in data:
        if b & 0x80:
            status, args = b, []
            continue
        if status is None:
            continue
        args.append(b)
        if len(args) == sizes[status & 0xF0]:
            kind = status & 0xF0
            if kind == 0x90 and args[1] == 0:
                kind = 0x80                         # Note On with velocity 0 is Note Off
            out.append((kind, status & 0x0F, *args))
            args = []
    return out


# ---------------------------------------------------------------- HDMI-CEC
# CEC 1.4 bit timing (ms): nominal, and the follower's acceptance windows.
CEC_START_LOW, CEC_START_TOTAL = 3.7, 4.5
CEC_ZERO_LOW, CEC_ONE_LOW, CEC_BIT = 1.5, 0.6, 2.4
CEC_ACK_LOW = 1.5


class CecFollower(Peer):
    """CEC follower at logical address `addr` (open drain: only pulls low).

    Classifies each low pulse by its width (start 3.5-3.9 ms, 0 1.3-1.7 ms,
    1 0.4-0.8 ms) and checks the bit period (2.05-2.75 ms falling edge to
    falling edge). Each block is 8 data bits MSB first, EOM, then the ACK
    slot, in which it pulls the line low for 1.5 ms from the initiator's
    falling edge when the frame is addressed to it (directly addressed: low
    = ACK). Records frames as lists of bytes and the EOM bits it saw.
    """

    def __init__(self, pin: int, addr: int, ack: bool = True, scale: float = 1.0):
        self.pin, self.addr, self.ack, self.scale = pin, addr, ack, scale
        self.pins = (pin,)
        self.e = _Edges(pin)
        self.fall = None
        self.state = "idle"
        self.bits: list[int] = []
        self.blocks: list[int] = []
        self.eoms: list[int] = []
        self.frames: list[list[int]] = []
        self.errors: list = []
        self.drive_until = None
        self.addressed = False

    def _ms(self, clks):
        return clks * 1000.0 / CLK_HZ * self.scale

    def _end_frame(self):
        if self.blocks:
            self.frames.append(self.blocks)
        self.blocks, self.bits, self.state = [], [], "idle"

    def step(self, cycle, levels):
        v, e = self.e.edge(levels)
        if e == "fall":
            if self.drive_until is None and self.fall is not None and self.state == "bits" \
                    and self.bits:
                period = self._ms(cycle - self.fall)
                if not 2.05 <= period <= 2.75:
                    self.errors.append(("period", cycle, period))
                    self._end_frame()
            self.fall = cycle
            # the ACK slot is the 10th bit of a block; the header's destination
            # nibble decides whether this follower is addressed
            if self.state == "bits" and len(self.bits) == 9 and not self.blocks:
                self.addressed = (int("".join(map(str, self.bits[:8])), 2) & 0x0F) == self.addr
            if self.state == "bits" and len(self.bits) == 9 and self.addressed and self.ack:
                self.drive_until = cycle + us(CEC_ACK_LOW * 1000 / self.scale)
        elif e == "rise" and self.fall is not None:
            low = self._ms(cycle - self.fall)
            if 3.5 <= low <= 3.9:
                if self.state == "bits":
                    self._end_frame()
                self.state, self.bits, self.blocks = "bits", [], []
                self.addressed = False
            elif self.state == "bits":
                if 0.4 <= low <= 0.8:
                    bit = 1
                elif 1.3 <= low <= 1.7:
                    bit = 0
                else:
                    self.errors.append(("low", cycle, low))
                    self._end_frame()
                    bit = None
                if bit is not None:
                    self.bits.append(bit)
                    if len(self.bits) == 10:            # data, EOM, ACK
                        byte = int("".join(map(str, self.bits[:8])), 2)
                        eom = self.bits[8]
                        self.blocks.append(byte)
                        self.eoms.append(eom)
                        self.bits = []
                        if eom or not self.addressed:
                            self._end_frame()
        drive = {}
        if self.drive_until is not None:
            if cycle < self.drive_until:
                drive = {self.pin: 0}
            else:
                self.drive_until = None
        return drive

    def horizon(self, c, levels):
        return self.drive_until if self.drive_until is not None else FOREVER
