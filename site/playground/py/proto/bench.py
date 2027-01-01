"""Protocol bench: run firmware on the cycle-exact ISS against peer device models,
and capture the resolved pin levels every clk for independent decoding.

Pin resolution (open-drain friendly): each GPIO level is the wired-AND of every
driver that is enabled on it (the engine when its OE is 1, and any peer drive),
and the pin's idle level (default pull-up 1) when nobody drives. That models
I2C/PS/2/1-Wire buses, and push-pull outputs too (a push-pull engine output
driving 1 is just an enabled driver of 1).

Timing: peers see the pad levels of the previous clk and set their drive for the
next one. That is a 1-clk (20 ns) device reaction time, well inside every
claimed protocol's timing.

Usage:
    b = Bench(cfg)                       # same cfg dict as the playground runner
    b.add_peer(SomeModel(...))
    cap = b.run(cycles)                  # cap.levels[g] -> per-clk 0/1 list
    ann = decode(cap, "uart", {"rx": 8}, {"baudrate": 115200}, "rx-data")
"""
from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from asm.asm import assemble  # noqa: E402
from iss.iss import ENG_BASE, SLOT_CLKS, Host, System  # noqa: E402

CLK_HZ = 50_000_000
G = SLOT_CLKS                      # R9: pin edges fall on this grid (2 or 4 clks)
NGPIO = 19


def fixed(v: float, int_bits: int) -> tuple[int, int]:
    whole = int(v)
    frac = int(round((v - whole) * 256))
    if frac == 256:
        whole, frac = whole + 1, 0
    assert 0 <= whole < (1 << int_bits), "value out of range"
    return whole, frac


def engine_regs(cfg: dict) -> dict:
    """Register values for one engine from a playground-style cfg dict."""
    pins, sh = cfg.get("pins", {}), cfg.get("shift", {})
    ci, cf = fixed(float(cfg.get("clkdiv", 1.0)), 16)
    regs = dict(
        shiftctrl=(int(bool(sh.get("autopush"))) | int(bool(sh.get("autopull"))) << 1
                   | int(sh.get("in_right", True)) << 2 | int(sh.get("out_right", True)) << 3
                   | (int(sh.get("push_thresh", 32)) & 63) << 4
                   | (int(sh.get("pull_thresh", 32)) & 63) << 10
                   | int(bool(sh.get("join_tx"))) << 16 | int(bool(sh.get("join_rx"))) << 17
                   | int(bool(sh.get("dmem_push"))) << 18 | int(bool(sh.get("dmem_pull"))) << 19),
        pinctrl=(int(pins.get("out_base", 0)) | int(pins.get("out_count", 0)) << 5
                 | int(pins.get("set_base", 0)) << 11 | int(pins.get("set_count", 0)) << 16
                 | int(pins.get("in_base", 0)) << 20 | int(pins.get("side_base", 0)) << 25),
        execctrl=int(pins.get("jmp_pin", 0)) << 16,
        clkdiv=ci << 16 | cf << 8,
    )
    if "period" in cfg:
        pi, pf = fixed(float(cfg["period"]), 16)        # R12: 16.8
        regs["period"] = pi << 8 | pf
    return regs


class Peer:
    """A device model. Override step(); return {gpio: level} for pins it drives
    low/high this clk (omit a pin to release it)."""
    pins: tuple = ()

    def step(self, cycle: int, levels: int) -> dict:
        return {}


@dataclass
class Capture:
    levels: dict = field(default_factory=dict)     # gpio -> list of 0/1 per clk
    rx: list = field(default_factory=list)         # words the host popped from RX FIFO
    cycles: int = 0
    stats: dict = field(default_factory=dict)


class Bench:
    def __init__(self, cfg: dict, engine: int = 0):
        assert engine == 0, "bench drives engine 0; multi-engine benches set up the System directly"
        self.cfg = cfg
        self.prog = assemble(cfg["source"]) if "source" in cfg else cfg["program"]
        self.sys = System()
        self.host = Host(self.sys)
        self.fast_mode = bool(cfg.get("fast_mode"))        # R9 fast mode: 2-clk turns
        if self.fast_mode:
            self.host.fast_mode()
        self.peers: list[Peer] = []
        self.idle = {g: 1 for g in range(NGPIO)}           # pull-ups
        for g, v in cfg.get("idle", {}).items():
            self.idle[int(g)] = int(v)
        r = engine_regs(cfg)
        self.host.load(0, self.prog, execctrl=r["execctrl"], shiftctrl=r["shiftctrl"],
                       pinctrl=r["pinctrl"], clkdiv=r["clkdiv"])
        if "period" in r:
            self.host.wr(ENG_BASE(0) + 12, r["period"])
        self.host.wr(ENG_BASE(0) + 10, int(cfg.get("patmask", 0)))
        self.host.wr(ENG_BASE(0) + 11, int(cfg.get("patval", 0)))
        if cfg.get("own"):
            self.host.own({g: 0 for g in cfg["own"]})
        self.tx = list(cfg.get("tx", []))

    def add_peer(self, peer: Peer) -> "Bench":
        self.peers.append(peer)
        return self

    def resolve(self, peer_drive: dict) -> int:
        s = self.sys
        lv = 0
        for g in range(NGPIO):
            bit = None
            if (s.oe_q >> g) & 1 or 8 <= g <= 13:         # uo_out pins are always driven
                bit = (s.out_q >> g) & 1
            if g in peer_drive:
                bit = peer_drive[g] if bit is None else (bit & peer_drive[g])
            lv |= (self.idle[g] if bit is None else bit) << g
        return lv

    def run(self, cycles: int, capture=None) -> Capture:
        s = self.sys
        cap = Capture()
        gpios = capture or range(NGPIO)
        cap.levels = {g: [] for g in gpios}
        self.host.wr(0x00, 1 | self.fast_mode << 8)         # DIVSYNC after a mode change
        drive: dict = {}
        levels = self.resolve(drive)
        for c in range(cycles):
            if self.tx and not s.tx[0].full:
                s.host_tx_push(0, int(self.tx.pop(0)) & 0xFFFF_FFFF)
            elif s.rx[0].q:
                cap.rx.append(s.host_rx_pop(0))
            drive = {}
            for p in self.peers:
                drive.update({g: (v & drive.get(g, 1)) for g, v in p.step(c, levels).items()})
            levels = self.resolve(drive)
            for g in gpios:
                cap.levels[g].append((levels >> g) & 1)
            s.step(ui_in=((levels >> 14) & 0x1F) << 3, uio_in=levels & 0xFF)
        cap.cycles = cycles
        cap.stats = dict(s.stats)
        return cap


# ---------------------------------------------------------------- simple peers
class UartSource(Peer):
    """Drives 8N1 frames of `data` onto `pin` (independent of the engine)."""

    def __init__(self, pin, data, baud=115200, start=200, gap=0):
        self.pin, self.data, self.baud, self.start, self.gap = pin, list(data), baud, start, gap
        self.pins = (pin,)

    def step(self, cycle, levels):
        clks = CLK_HZ / self.baud
        t = cycle - self.start
        frame = 10 * clks + self.gap
        i = int(t // frame) if t >= 0 else -1
        if t < 0 or i >= len(self.data):
            return {self.pin: 1}
        k = int((t - i * frame) // clks)
        return {self.pin: 0 if k == 0 else ((self.data[i] >> (k - 1)) & 1 if k <= 8 else 1)}


class SpiTarget(Peer):
    """SPI mode 0 target: samples MOSI on SCK rise, shifts MISO on SCK fall, MSB
    first, replying with `reply` bytes. No chip select (always selected)."""

    def __init__(self, sck, mosi, miso, reply):
        self.sck, self.mosi, self.miso = sck, mosi, miso
        self.reply = list(reply)
        self.prev_sck = 0
        self.bit = 7
        self.cur = self.reply.pop(0) if self.reply else 0
        self.received, self.shift, self.nbits = [], 0, 0

    def step(self, cycle, levels):
        sck = (levels >> self.sck) & 1
        if sck and not self.prev_sck:                     # rising: sample MOSI
            self.shift = (self.shift << 1) | ((levels >> self.mosi) & 1)
            self.nbits += 1
            if self.nbits == 8:
                self.received.append(self.shift & 0xFF)
                self.shift, self.nbits = 0, 0
        if not sck and self.prev_sck:                     # falling: next MISO bit
            self.bit -= 1
            if self.bit < 0:
                self.bit = 7
                self.cur = self.reply.pop(0) if self.reply else 0
        self.prev_sck = sck
        return {self.miso: (self.cur >> self.bit) & 1}


class I2CTarget(Peer):
    """I2C target with a 7-bit address: ACKs its address and every written byte,
    records written bytes. Open drain: it only ever pulls SDA low."""

    def __init__(self, scl, sda, address):
        self.scl, self.sda, self.addr = scl, sda, address
        self.prev_scl = self.prev_sda = 1
        self.state = "idle"
        self.shift = self.nbits = 0
        self.ack_drive = False
        self.selected = False
        self.written: list[int] = []
        self.transactions: list[list[int]] = []

    def step(self, cycle, levels):
        scl, sda = (levels >> self.scl) & 1, (levels >> self.sda) & 1
        if scl and self.prev_scl and self.prev_sda and not sda:          # START
            self.state, self.shift, self.nbits, self.ack_drive = "addr", 0, 0, False
            self.cur = []
        elif scl and self.prev_scl and not self.prev_sda and sda:        # STOP
            if self.state != "idle" and self.selected:
                self.transactions.append(self.cur)
            self.state, self.selected, self.ack_drive = "idle", False, False
        elif scl and not self.prev_scl and self.state in ("addr", "data"):  # SCL rise: sample
            if self.nbits < 8:
                self.shift = (self.shift << 1) | sda
                self.nbits += 1
        elif not scl and self.prev_scl and self.state in ("addr", "data"):  # SCL fall
            if self.ack_drive:                                            # end of ACK clock
                self.ack_drive = False
                self.shift, self.nbits = 0, 0
            elif self.nbits == 8:
                byte = self.shift & 0xFF
                if self.state == "addr":
                    self.selected = (byte >> 1) == self.addr and not (byte & 1)
                    self.state = "data" if self.selected else "idle"
                    self.ack_drive = self.selected
                else:
                    self.cur.append(byte)
                    self.written.append(byte)
                    self.ack_drive = True
        self.prev_scl, self.prev_sda = scl, sda
        return {self.sda: 0} if self.ack_drive else {}
