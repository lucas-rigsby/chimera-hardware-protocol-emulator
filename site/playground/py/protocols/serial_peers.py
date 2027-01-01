"""Peer device models for the serial family (R15-R19).

Each model follows the protocol standard, not the firmware: it sees only the
resolved pad levels (one clk late, like `proto/bench.py`'s peers) and drives
its own pins. sigrok is the referee in every test; these models are the "other
end of the bus" and report what they saw.

Open-drain models only ever drive 0 (release = omit the pin). Push-pull models
drive both levels.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from proto.bench import CLK_HZ, Peer  # noqa: E402,F401


def bit(levels: int, g: int) -> int:
    return (levels >> g) & 1


# ---------------------------------------------------------------- UART
class UartFrames(Peer):
    """8N1 transmitter with an exact (float) baud rate and per-frame stop level.

    frames: list of (byte, stop_level). stop_level 0 makes a framing error
    (the line is held low for the stop bit, then returns high).
    Bit k of frame i starts at start + i*frame_clks + k*clks (rounded down to
    the clk), so a baud mismatch accumulates across the frame like a real
    oscillator offset.
    """

    def __init__(self, pin, frames, baud, start=200, gap_bits=1.0):
        self.pin, self.frames, self.baud, self.start = pin, list(frames), baud, start
        self.clks = CLK_HZ / baud
        self.frame_clks = (10 + gap_bits) * self.clks
        self.pins = (pin,)

    def level_at(self, cycle):
        t = cycle - self.start
        if t < 0:
            return 1
        i = int(t // self.frame_clks)
        if i >= len(self.frames):
            return 1
        k = int((t - i * self.frame_clks) // self.clks)
        byte, stop = self.frames[i]
        if k == 0:
            return 0
        if k <= 8:
            return (byte >> (k - 1)) & 1
        if k == 9:
            return stop
        return 1

    def step(self, cycle, levels):
        return {self.pin: self.level_at(cycle)}


class UartSink(Peer):
    """8N1 receiver that samples at mid-bit of its own nominal baud rate."""

    def __init__(self, pin, baud):
        self.pin, self.clks = pin, CLK_HZ / baud
        self.state, self.t0 = "idle", 0
        self.prev = 1
        self.bytes: list[int] = []
        self.framing_errors = 0

    def step(self, cycle, levels):
        lv = bit(levels, self.pin)
        c = cycle - 1                      # levels are the previous clk's
        if self.state == "idle":
            if self.prev == 1 and lv == 0:
                self.state, self.t0, self.k, self.val = "rx", c, 0, 0
        else:
            centre = self.t0 + (self.k + 1.5) * self.clks
            if c >= centre:
                if self.k < 8:
                    self.val |= lv << self.k
                else:
                    if lv:
                        self.bytes.append(self.val)
                    else:
                        self.framing_errors += 1
                    self.state = "idle"
                self.k += 1
        self.prev = lv
        return {}


# ---------------------------------------------------------------- SPI
class SpiTargetModel(Peer):
    """SPI target, any mode, any word size, CS# framed (active low), MSB first.

    Samples MOSI on the sampling edge and drives MISO on the shift edge (and,
    for CPHA = 0, as soon as CS# falls). Reaction is the bench's 1 clk (20 ns,
    the R16 device output delay). MISO is released while CS# is high.
    received: every word; frames: words grouped by CS# assertion.
    """

    def __init__(self, sck, mosi, miso, cs, cpol, cpha, bits, reply):
        self.sck, self.mosi, self.miso, self.cs = sck, mosi, miso, cs
        self.cpol, self.cpha, self.bits = cpol, cpha, bits
        self.reply = list(reply)
        self.prev_sck, self.prev_cs = cpol, 1
        self.received: list[int] = []
        self.frames: list[list[int]] = []
        self.out, self.k, self.word = 1, -1, 0
        self.shift = self.n = 0

    def _shift_out(self):
        if self.k < 0:
            self.word, self.k = (self.reply.pop(0) if self.reply else 0), self.bits - 1
        self.out = (self.word >> self.k) & 1
        self.k -= 1

    def step(self, cycle, levels):
        sck, cs = bit(levels, self.sck), bit(levels, self.cs)
        if self.prev_cs and not cs:                         # CS# falls: new frame
            self.frames.append([])
            # a word preloaded at the last trailing edge but never clocked is kept
            if not (self.k == self.bits - 2 and self.n == 0):
                self.k = -1
            else:
                self.k = self.bits - 1
            self.shift, self.n = 0, 0
            if self.cpha == 0:
                self._shift_out()
        elif not cs and sck != self.prev_sck:
            leading = sck != self.cpol
            if leading == (self.cpha == 0):                 # sampling edge
                self.shift = (self.shift << 1) | bit(levels, self.mosi)
                self.n += 1
                if self.n == self.bits:
                    self.received.append(self.shift)
                    self.frames[-1].append(self.shift)
                    self.shift = self.n = 0
            else:                                           # shift edge
                self._shift_out()
        self.prev_sck, self.prev_cs = sck, cs
        return {} if cs else {self.miso: self.out}


class SpiControllerModel(Peer):
    """SPI controller (push-pull SCK, MOSI, CS#) for testing an engine target.

    frames: list of frames, each a list of `bits`-bit words sent MSB first under
    one CS# assertion, at `sck_hz`. MOSI changes `mosi_delay` clks after
    its shift edge (or CS# fall). CS# lead (fall to first edge) and lag (last
    edge to rise) are one SCK half period; frames are `gap_half` half periods
    apart. MISO is sampled on the sampling edge from the pad level of the clk
    before the edge. `miso_setup` records, for every sampling edge, how many
    clks MISO had been stable at the pad, so a test can check R17's 20 ns.
    """

    def __init__(self, sck, mosi, miso, cs, cpol, cpha, bits, frames, sck_hz, start=100,
                 gap_half=4, mosi_delay=3, cs_lead=None):
        self.sck, self.mosi, self.miso, self.cs = sck, mosi, miso, cs
        self.bits = bits
        self.pins = (sck, mosi, cs)
        half = CLK_HZ / sck_hz / 2
        ev = []                                   # (half-period time, cs, sck, mosi, sample)
        h = 0
        for words in frames:
            bits_ = [(w >> k) & 1 for w in words for k in range(bits - 1, -1, -1)]
            ev.append((h, 0, cpol, bits_[0] if cpha == 0 else None, False))
            h += (cs_lead / half - 1) if cs_lead else 0   # CS# fall to first edge, clks
            for i, b in enumerate(bits_):
                lead, trail = h + 1 + 2 * i, h + 2 + 2 * i
                nxt = bits_[i + 1] if i + 1 < len(bits_) else None
                if cpha == 0:
                    ev.append((lead, 0, 1 - cpol, None, True))
                    ev.append((trail, 0, cpol, nxt, False))
                else:
                    ev.append((lead, 0, 1 - cpol, b, False))
                    ev.append((trail, 0, cpol, None, True))
            h += 2 * len(bits_) + 1
            ev.append((h, 1, cpol, None, False))
            h += gap_half
        # MOSI changes `mosi_delay` clks after its shift edge (controller
        # output delay), so a target that samples on the wrong edge reads the
        # wrong bit instead of racing the edge.
        sched = []
        for t, cs_, sck_, mosi_, smp in ev:
            c = start + round(t * half)
            sched.append((c, 0, cs_, sck_, None, smp))
            if mosi_ is not None:
                sched.append((c + mosi_delay, 1, None, None, mosi_, False))
        self.sched = [x[:1] + x[2:] for x in sorted(sched, key=lambda x: (x[0], x[1]))]
        self.end = self.sched[-1][0]
        self.state = dict(cs=1, sck=cpol, mosi=0)
        self.idx = 0
        self.received: list[int] = []
        self.miso_setup: list[int] = []
        self._miso_prev, self._miso_since = None, 0
        self.shift = self.n = 0

    def step(self, cycle, levels):
        m = bit(levels, self.miso)
        if m != self._miso_prev:
            self._miso_prev, self._miso_since = m, cycle - 1
        while self.idx < len(self.sched) and self.sched[self.idx][0] <= cycle:
            _, cs_, sck_, mosi_, smp = self.sched[self.idx]
            self.idx += 1
            if cs_ is not None:
                self.state["cs"], self.state["sck"] = cs_, sck_
            if mosi_ is not None:
                self.state["mosi"] = mosi_
            if smp:
                self.miso_setup.append(cycle - self._miso_since)
                self.shift = (self.shift << 1) | m
                self.n += 1
                if self.n == self.bits:
                    self.received.append(self.shift)
                    self.shift = self.n = 0
        s = self.state
        return {self.cs: s["cs"], self.sck: s["sck"], self.mosi: s["mosi"]}


# ---------------------------------------------------------------- I2C
class I2CTargetModel(Peer):
    """I2C target (7-bit address), standard-conformant, open drain.

    - ACKs its own address only; write bytes are recorded and ACKed.
    - Reads return bytes from `read_data`; the controller's ACK/NACK ends a read.
    - Handles repeated START (a START seen in any state restarts addressing).
    - `stretch` clks: after the ACK clock of every byte (and the address), the
      target holds SCL low that long before letting the controller continue.
    transactions: list of (rw, [bytes]) per addressed transfer, closed by
    STOP or repeated START.
    """

    def __init__(self, scl, sda, address, read_data=(), stretch=0):
        self.scl, self.sda, self.addr = scl, sda, address
        self.read_data = list(read_data)
        self.stretch = stretch
        self.prev_scl = self.prev_sda = 1
        self.state = "idle"
        self.phase = "bits"
        self.n = self.shift = 0
        self.sda_out = 1
        self.hold_until = -1
        self.stretched_clks = 0
        self.transactions: list[tuple] = []
        self.cur = None
        self.read_acks: list[int] = []

    def _close(self):
        if self.cur is not None:
            self.transactions.append(self.cur)
        self.cur = None

    def _load(self):
        self.byte = self.read_data.pop(0) if self.read_data else 0xFF
        self.k = 7
        self.sda_out = (self.byte >> 7) & 1

    def step(self, cycle, levels):
        scl, sda = bit(levels, self.scl), bit(levels, self.sda)
        if scl and self.prev_scl and self.prev_sda and not sda:         # (repeated) START
            self._close()
            self.state, self.phase, self.n, self.shift, self.sda_out = "addr", "bits", 0, 0, 1
        elif scl and self.prev_scl and not self.prev_sda and sda:       # STOP
            self._close()
            self.state, self.sda_out = "idle", 1
        elif scl and not self.prev_scl:                                 # SCL rises
            if self.state in ("addr", "wdata") and self.phase == "bits":
                self.shift = (self.shift << 1) | sda
                self.n += 1
            elif self.state == "rdata" and self.phase == "bits":
                self.n += 1
            elif self.state == "rdata" and self.phase == "ackin":
                self.ack_in = sda
                self.read_acks.append(sda)
        elif not scl and self.prev_scl:                                 # SCL falls
            if self.state in ("addr", "wdata") and self.phase == "bits" and self.n == 8:
                byte = self.shift & 0xFF
                if self.state == "addr":
                    if byte >> 1 == self.addr:
                        self.rw = byte & 1
                        self.cur = ("r" if self.rw else "w", [])
                        self.sda_out, self.phase = 0, "ack"
                    else:
                        self.state = "ignore"
                else:
                    self.cur[1].append(byte)
                    self.sda_out, self.phase = 0, "ack"
            elif self.phase == "ack":                                   # end of our ACK clock
                self.sda_out, self.n, self.shift, self.phase = 1, 0, 0, "bits"
                self.hold_until = cycle + self.stretch
                if self.state == "addr":
                    self.state = "rdata" if self.rw else "wdata"
                if self.state == "rdata":
                    self._load()
            elif self.state == "rdata" and self.phase == "bits":
                if self.n == 8:
                    self.cur[1].append(self.byte)
                    self.sda_out, self.phase = 1, "ackin"
                else:
                    self.k -= 1
                    self.sda_out = (self.byte >> self.k) & 1
            elif self.state == "rdata" and self.phase == "ackin":
                if self.ack_in == 0:
                    self.n, self.phase = 0, "bits"
                    self.hold_until = cycle + self.stretch
                    self._load()
                else:
                    self.state, self.sda_out = "ignore", 1
        self.prev_scl, self.prev_sda = scl, sda
        drive = {}
        if self.sda_out == 0:
            drive[self.sda] = 0
        if cycle < self.hold_until:
            drive[self.scl] = 0
            self.stretched_clks += 1
        return drive


class I2CControllerModel(Peer):
    """I2C controller (open drain) for testing an engine target.

    script: list of ops, run in order:
      ("start",) | ("stop",) | ("write", byte) | ("read", ack_bit)
    ("start",) mid-transfer is a repeated START. Honors clock stretching: after
    releasing SCL it waits until SCL is seen high, then times the high phase.
    Records the ACK bit of every write and the byte of every read, and how many
    clks the target stretched SCL in total.
    """

    def __init__(self, scl, sda, script, hz=100_000, start=200):
        self.scl, self.sda = scl, sda
        self.ops = list(script)
        q = CLK_HZ / hz / 4                       # quarter bit
        if hz > 100_000:                          # fast mode: tLOW >= 1.3 us
            self.t_low, self.t_high = int(q * 2.2), int(q * 1.8)
        else:
            self.t_low, self.t_high = int(q * 2), int(q * 2)
        self.q = int(q)
        self.wake = start
        self.sda_o, self.scl_o = 1, 1
        self.acks: list[int] = []
        self.reads: list[int] = []
        self.stretched = 0
        self.gen = self._run()
        self.finished = False

    # each yield returns ("delay", n) or ("scl_high",)
    def _clock(self, sda_bit):
        """One bit: SCL is low on entry. Returns the SDA level sampled."""
        yield ("delay", self.t_low // 2)
        self.sda_o = sda_bit
        yield ("delay", self.t_low - self.t_low // 2)
        self.scl_o = 1
        yield ("scl_high",)
        yield ("delay", self.t_high // 2)
        self.sampled = self.lv_sda
        yield ("delay", self.t_high - self.t_high // 2)
        self.scl_o = 0

    def _run(self):
        mid = False
        for op in self.ops:
            if op[0] == "start":
                if mid:                                   # repeated START, SCL low
                    yield ("delay", self.q)
                    self.sda_o = 1
                    yield ("delay", self.q)
                    self.scl_o = 1
                    yield ("scl_high",)
                    yield ("delay", self.t_high)
                self.sda_o = 0
                yield ("delay", self.t_high)
                self.scl_o = 0
                mid = True
            elif op[0] == "stop":
                yield ("delay", self.q)
                self.sda_o = 0
                yield ("delay", self.q)
                self.scl_o = 1
                yield ("scl_high",)
                yield ("delay", self.t_high)
                self.sda_o = 1
                yield ("delay", 2 * self.t_low)
                mid = False
            elif op[0] == "write":
                for k in range(7, -1, -1):
                    yield from self._clock((op[1] >> k) & 1)
                yield from self._clock(1)
                self.acks.append(self.sampled)
            elif op[0] == "read":
                v = 0
                for _ in range(8):
                    yield from self._clock(1)
                    v = (v << 1) | self.sampled
                self.reads.append(v)
                yield from self._clock(op[1])
        self.finished = True

    def step(self, cycle, levels):
        self.lv_sda = bit(levels, self.sda)
        while not self.finished and cycle >= self.wake:
            if getattr(self, "_need_high", False):
                if not bit(levels, self.scl):
                    self.stretched += 1
                    break
                self._need_high = False
            try:
                y = next(self.gen)
            except StopIteration:
                self.finished = True
                break
            if y[0] == "delay":
                self.wake = cycle + max(1, y[1])
            else:
                self._need_high = True
                self.wake = cycle + 1
        drive = {}
        if not self.sda_o:
            drive[self.sda] = 0
        if not self.scl_o:
            drive[self.scl] = 0
        return drive
