"""PS/2 peer models (R30, R31), written from the PS/2 standard, not from the
firmware.

Both models are open drain: they only ever pull CLK or DATA low (drive 0) or
release them. The device always generates the clock.

Frame: start 0, D0..D7 (LSB first), odd parity, stop 1.
- Device to host: the device changes DATA while CLK is high. The host reads it
  on the CLK falling edge.
- Host to device: the host inhibits (CLK low >= 100 us), pulls DATA low
  (request-to-send) and releases CLK. The device clocks 11 times. The host
  changes DATA after each falling edge, and the device reads it while CLK is high.
  After the stop bit the device pulls DATA low (ACK) for clock 11.

Each model is a generator stepped once per clk. `self.lv` holds the bus levels
of the previous clk (the bench's 1-clk reaction time).
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from proto.bench import CLK_HZ, Peer  # noqa: E402

US = CLK_HZ // 1_000_000          # clks per microsecond


def odd_parity(byte: int) -> int:
    return 1 ^ (bin(byte & 0xFF).count("1") & 1)


def frame_bits(byte: int, parity: int | None = None, stop: int = 1) -> list[int]:
    p = odd_parity(byte) if parity is None else parity
    return [0] + [(byte >> i) & 1 for i in range(8)] + [p, stop]


class _GenPeer(Peer):
    def __init__(self, clk: int, data: int):
        self.clk, self.data = clk, data
        self.pins = (clk, data)
        self.lv = (1 << clk) | (1 << data)
        self.cycle = 0
        self._gen = self.run()

    @property
    def c(self) -> int:
        return (self.lv >> self.clk) & 1

    @property
    def d(self) -> int:
        return (self.lv >> self.data) & 1

    def drive(self, clk_low=False, data_low=False) -> dict:
        out = {}
        if clk_low:
            out[self.clk] = 0
        if data_low:
            out[self.data] = 0
        return out

    def hold(self, n, drv):
        for _ in range(int(n)):
            yield drv

    def step(self, cycle, levels):
        self.cycle, self.lv = cycle, levels
        self.monitor()
        return next(self._gen)

    def monitor(self):
        pass

    def run(self):
        while True:
            yield {}


class PS2HostModel(_GenPeer):
    """PS/2 host (peer for the R30 device firmware).

    script: list of (cycle, action, args...):
      ("send", byte[, parity]): inhibit 120 us, request-to-send, clock out the
          byte on the device's clock, and read the ACK at the 11th falling edge.
      ("inhibit", clks): hold CLK low for that long.
      ("inhibit_at_fall", n, delay, clks): once the device has made n falling
          edges of a frame, wait `delay` clks, then hold CLK low for `clks`.

    Observed device-to-host frames go in `frames` as (byte, parity_ok,
    start_ok, stop_ok). Partial frames thrown away (inhibit, or a gap of more
    than 150 us) are counted in `aborted`. Device clock periods (fall to fall
    within a frame) go in `periods`. Sends go in `sends` as (byte, acked).
    """

    def __init__(self, clk, data, script=()):
        self.script = sorted(script, key=lambda a: a[0])
        self.frames, self.sends, self.periods = [], [], []
        self.aborted = 0
        self.inhibits = []                 # (start, end) cycles of host inhibits
        self.busy = False
        self.bits, self.last_fall, self.prev_c = [], None, 1
        super().__init__(clk, data)

    # passive receiver: device-to-host frames
    def monitor(self):
        c = self.c
        fell = self.prev_c == 1 and c == 0
        self.prev_c = c
        if not fell or self.busy:
            return
        now = self.cycle
        if self.bits and now - self.last_fall > 150 * US:
            self.aborted += 1
            self.bits = []
        if self.bits:
            self.periods.append(now - self.last_fall)
        self.last_fall = now
        self.bits.append(self.d)
        if len(self.bits) == 11:
            b = self.bits
            byte = sum(v << i for i, v in enumerate(b[1:9]))
            self.frames.append((byte, b[9] == odd_parity(byte), b[0] == 0, b[10] == 1))
            self.bits = []

    def _drop_partial(self):
        if self.bits:
            self.aborted += 1
            self.bits = []

    def run(self):
        while True:
            if self.script and self.cycle >= self.script[0][0]:
                act = self.script.pop(0)
                if act[1] == "send":
                    yield from self._send(*act[2:])
                elif act[1] == "inhibit":
                    yield from self._inhibit(act[2])
                elif act[1] == "inhibit_at_fall":
                    n, delay, clks = act[2:]
                    while len(self.bits) < n:
                        yield {}
                    yield from self.hold(delay, {})
                    yield from self._inhibit(clks)
                continue
            yield {}

    def _inhibit(self, clks):
        self.busy = True
        self._drop_partial()
        start = self.cycle
        yield from self.hold(clks, self.drive(clk_low=True))
        self.inhibits.append((start, self.cycle))
        self.busy = False

    def _send(self, byte, parity=None):
        self.busy = True
        self._drop_partial()
        yield from self.hold(120 * US, self.drive(clk_low=True))        # inhibit
        yield from self.hold(10 * US, self.drive(clk_low=True, data_low=True))
        bits = frame_bits(byte, parity)[1:]            # D0..D7, parity, stop
        drv = self.drive(data_low=True)                # start bit until fall 1
        prev, falls, last, t0 = 1, 0, None, self.cycle
        acked = None
        while acked is None:
            yield drv
            c = self.c
            if prev == 1 and c == 0:
                falls += 1
                if last is not None:
                    self.periods.append(self.cycle - last)
                last = self.cycle
                if falls <= 10:
                    drv = self.drive(data_low=not bits[falls - 1])
                else:
                    acked = self.d == 0                # ACK bit at the 11th fall
            prev = c
            if self.cycle - t0 > 20_000 * US:          # device never answered
                acked = False
        while not (self.c and self.d):                 # device releases the bus
            yield {}
        self.sends.append((byte, acked))
        self.prev_c = self.c
        self.busy = False


class PS2KeyboardModel(_GenPeer):
    """PS/2 keyboard (peer for the R31 host firmware).

    It clocks at `freq` Hz. Data changes a quarter bit before each falling edge.
    `queue` holds (cycle, byte, parity, stop) frames to send; parity None is
    correct odd parity. A frame starts once the bus has been idle 50 us. If the
    host holds CLK low when the keyboard releases it (before clock 11), it
    aborts and resends the byte later.

    On a host request-to-send it clocks the frame in, reads each bit while CLK
    is high, and ACKs if parity and stop are good (and `ack` is True).
    `replies` maps a received byte to bytes queued in answer (0xFF -> FA, AA).
    Records: `sent`, `received` (byte, parity_ok, acked), `aborts`,
    `inhibit_lows` (CLK low time before each request-to-send).
    """

    def __init__(self, clk, data, freq=12_500, queue=(), ack=True, replies=None):
        self.half = CLK_HZ / freq / 2
        self.q4 = self.half / 2
        self.queue = [(f[0], f[1], f[2] if len(f) > 2 else None, f[3] if len(f) > 3 else 1)
                      for f in queue]
        self.ack = ack
        self.replies = {0xFF: [0xFA, 0xAA]} if replies is None else replies
        self.sent, self.received, self.inhibit_lows = [], [], []
        self.aborts = 0
        self.low_since, self.last_low, self.prev_c = None, 0, 1
        super().__init__(clk, data)

    def monitor(self):
        c = self.c
        if self.prev_c == 1 and c == 0:
            self.low_since = self.cycle
        if self.prev_c == 0 and c == 1 and self.low_since is not None:
            self.last_low = self.cycle - self.low_since
        self.prev_c = c

    def run(self):
        idle_since = 0
        while True:
            if self.c and not self.d:                          # request-to-send
                self.inhibit_lows.append(self.last_low)
                yield from self._receive()
                idle_since = self.cycle
                continue
            if not (self.c and self.d):
                idle_since = self.cycle
            if (self.queue and self.cycle >= self.queue[0][0]
                    and self.cycle - idle_since >= 50 * US):
                ok = yield from self._transmit(*self.queue[0][1:])
                if ok:
                    self.sent.append(self.queue.pop(0)[1])
                else:
                    self.aborts += 1
                idle_since = self.cycle
                continue
            yield {}

    def _transmit(self, byte, parity, stop):
        h, q = self.half, self.q4
        for k, b in enumerate(frame_bits(byte, parity, stop)):
            low = not b
            yield from self.hold(q, self.drive(data_low=low))                 # setup
            yield from self.hold(h, self.drive(clk_low=True, data_low=low))   # CLK low
            yield from self.hold(q, self.drive(data_low=low))                 # CLK high
            if not self.c and k < 10:                                         # inhibit
                return False
        yield from self.hold(q, {})
        return True

    def _receive(self):
        h, q = self.half, self.q4
        yield from self.hold(10 * US, {})
        bits = []
        for k in range(10):                     # clocks 1-10: D0..D7, parity, stop
            yield from self.hold(h, self.drive(clk_low=True))
            yield from self.hold(q, {})
            bits.append(self.d)
            good = k == 9 and bits[9] == 1 and bits[8] == odd_parity(
                sum(v << i for i, v in enumerate(bits[:8])))
            ack = good and self.ack
            yield from self.hold(q, self.drive(data_low=ack))
        yield from self.hold(h, self.drive(clk_low=True, data_low=ack))      # clock 11
        yield from self.hold(q, {})
        byte = sum(v << i for i, v in enumerate(bits[:8]))
        self.received.append((byte, bits[8] == odd_parity(byte), ack))
        if ack:
            for r in self.replies.get(byte, []):
                self.queue.append((0, r, None, 1))
