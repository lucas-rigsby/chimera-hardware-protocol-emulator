"""Peer models for the protocols added after `rtl-freeze` (R34): a Modbus RTU
server, a DShot ESC and an HD44780 character LCD.

Each model is written from the published protocol, not from the firmware. It
sees only the pad levels and reports what it received and every rule broken.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from proto.bench import CLK_HZ, Peer  # noqa: E402

NS = 1e9 / CLK_HZ


def modbus_crc(data) -> int:
    """CRC-16/MODBUS by long division, bit at a time, from the serial-line spec."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


class ModbusServer(Peer):
    """RS-485 server: function 0x03 (read holding registers), 0x06 (write one),
    exception replies, broadcast (address 0) without a reply. A request ends
    after 3.5 characters of silence (1750 us above 19 200 baud)."""

    def __init__(self, txd, de, rxd, baud, address, regs, *, corrupt=0, baud_error=0.0):
        self.txd, self.de, self.rxd, self.address = txd, de, rxd, address
        self.bit = CLK_HZ / baud
        self.tx_bit = self.bit / (1 + baud_error)
        self.t35 = 1750e-6 * CLK_HZ if baud > 19_200 else 3.5 * 11 * self.bit
        self.regs, self.corrupt = dict(regs), corrupt
        self.requests, self.replies, self.errors = [], [], []
        self.buf, self.t0, self.shift, self.k = [], None, 0, 0
        self.prev, self.last_end = 1, None
        self.reply, self.reply_t0 = None, 0

    def answer(self, f):
        if len(f) < 4 or modbus_crc(f[:-2]) != f[-2] | f[-1] << 8:
            self.errors.append(f"bad request {bytes(f).hex()}")
            return None
        addr, func, a = f[0], f[1], f[2] << 8 | f[3]
        val = f[4] << 8 | f[5] if len(f) >= 8 else 0
        if addr not in (0, self.address):
            return None
        if func == 6:
            self.regs[a] = val
            out = f[:-2]
        elif func == 3 and all(a + i in self.regs for i in range(val)):
            words = [self.regs[a + i] for i in range(val)]
            out = [addr, 3, 2 * val] + [b for w in words for b in (w >> 8, w & 0xFF)]
        else:
            out = [addr, func | 0x80, 2 if func == 3 else 1]
        crc = modbus_crc(out)
        return None if addr == 0 else out + [crc & 0xFF, crc >> 8]

    def step(self, cycle, levels):
        txd, de = levels >> self.txd & 1, levels >> self.de & 1
        line = txd if de else 1                          # biased bus when nobody drives
        if self.t0 is None:
            if self.prev and not line:
                if self.reply is not None:
                    self.errors.append("client drives during the reply")
                if self.last_end and cycle - self.last_end > 1.5 * 11 * self.bit and self.buf:
                    self.errors.append("gap over 1.5 characters inside the request")
                self.t0, self.shift, self.k = cycle, 0, 0
            elif self.buf and cycle - self.last_end >= self.t35:
                self.requests.append(self.buf)
                self.reply, self.buf = self.answer(self.buf), []
                self.reply_t0 = cycle
                if self.reply:
                    if de:
                        self.errors.append("DE still high at the reply")
                    self.replies.append(list(self.reply))
                    if self.corrupt:
                        self.reply[-3] ^= self.corrupt
        elif cycle - self.t0 >= (self.k + 0.5) * self.bit:   # middle of bit k
            if not de:
                self.errors.append("DE dropped inside a character")
            if self.k == 0 and line or self.k in (9, 10) and not line:
                self.errors.append(f"framing: bit {self.k}")
            if 1 <= self.k <= 8:
                self.shift |= line << (self.k - 1)
            self.k += 1
            if self.k == 11:                             # start, 8 data, 2 stop
                self.buf.append(self.shift)
                self.last_end = self.t0 + 11 * self.bit
                self.t0 = None
        self.prev = line
        if self.reply:
            i, t = divmod(cycle - self.reply_t0, 11 * self.tx_bit)
            if i >= len(self.reply):
                self.reply = None
                return {self.rxd: 1}
            k = int(t // self.tx_bit)
            byte = self.reply[int(i)]
            return {self.rxd: 0 if k == 0 else byte >> (k - 1) & 1 if k <= 8 else 1}
        self.reply = None
        return {self.rxd: 1}


class DshotEsc(Peer):
    """ESC input: measures each pulse. A high time of 3/8 bit is 0 and 6/8 is 1,
    each within 1/16 bit; the bit period must hold within 1/16 bit. More than two
    bit times of low end a frame, which must have 16 bits and a good checksum."""

    def __init__(self, pin, rate):
        self.pin, self.bit = pin, CLK_HZ / rate
        self.frames, self.errors, self.high_times, self.gaps = [], [], [], []
        self.prev, self.rise, self.fall, self.bits = 0, None, None, []

    def step(self, cycle, levels):
        v, tol = levels >> self.pin & 1, self.bit / 16
        if v and not self.prev:
            if self.bits and abs(cycle - self.rise - self.bit) > tol:
                self.errors.append(f"bit period {cycle - self.rise}")
            if self.fall is not None and not self.bits:
                self.gaps.append(cycle - self.fall)
            self.rise = cycle
        elif not v and self.prev and self.rise is not None:
            h, self.fall = cycle - self.rise, cycle
            self.high_times.append(h)
            one = h > self.bit * 9 / 16
            if abs(h - self.bit * (6 if one else 3) / 8) > tol:
                self.errors.append(f"high time {h}")
            self.bits.append(int(one))
        elif not v and self.bits and cycle - self.fall > 2 * self.bit:
            f = int("".join(map(str, self.bits)), 2)
            if len(self.bits) != 16:
                self.errors.append(f"{len(self.bits)} bits in a frame")
            elif (f >> 4 ^ f >> 8 ^ f >> 12 ^ f) & 0xF:
                self.errors.append(f"checksum of {f:04x}")
            self.frames.append(f)
            self.bits = []
        self.prev = v
        return {}


class Hd44780(Peer):
    """HD44780U: 8-bit bus after power-on (D0-D3 not connected), 4-bit after a
    function set with DL = 0. Write and read cycles are checked against the
    2.7-4.5 V AC limits. Busy: 37 us per instruction, 1.52 ms for clear and home,
    4.1 ms and 100 us after the first two reset nibbles."""

    def __init__(self, d4, rs, rw, e, *, four_bit=False):
        self.d4, self.rs, self.rw, self.e = d4, rs, rw, e
        self.four_bit, self.have_hi, self.hi = four_bit, False, 0
        self.ddram, self.ac, self.cg = [0x20] * 0x80, 0, False
        self.busy_until, self.resets, self.polls = 0, 0, 0
        self.instructions, self.errors = [], []
        self.prev, self.rise, self.changed = None, -10**6, -10**6
        self.ctl_changed, self.fall, self.out = -10**6, -10**6, 0
        self.driving = False

    def need(self, name, clks, ns):
        if clks * NS < ns:
            self.errors.append(f"{name} {clks * NS:.0f} ns, minimum {ns} ns")

    def execute(self, cycle, rs, v):
        if cycle < self.busy_until:
            self.errors.append(f"write {v:02x} while busy")
        wait = 37e-6
        if rs:
            if not self.cg:
                self.ddram[self.ac] = v
            self.ac = self.ac + 1 & 0x7F
        else:
            self.instructions.append(v)
            if v & 0x80:
                self.ac, self.cg = v & 0x7F, False
            elif v & 0x40:
                self.cg = True
            elif v & 0x20:
                self.four_bit = not v & 0x10
                if v & 0x10:
                    self.resets += 1
                    wait = {1: 4.1e-3, 2: 100e-6}.get(self.resets, 37e-6)
            elif v in (1, 2, 3):
                self.ac, self.cg, wait = 0, False, 1.52e-3
                if v == 1:
                    self.ddram = [0x20] * 0x80
        self.busy_until = cycle + wait * CLK_HZ

    def step(self, cycle, levels):
        data = levels >> self.d4 & 0xF
        rs, rw, e = (levels >> p & 1 for p in (self.rs, self.rw, self.e))
        if self.prev is None:
            self.prev = (data, rs, rw, e)
        pd, prs, prw, pe = self.prev
        if (rs, rw) != (prs, prw):
            if e or pe:
                self.errors.append("RS or RW changes with E high")
            self.need("address hold", cycle - self.fall, 20)
            self.ctl_changed = cycle
        if data != pd and not prw:
            self.need("data hold", cycle - self.fall, 10)
            self.changed = cycle
        if e and not pe:
            self.need("address setup", cycle - self.ctl_changed, 60)
            self.need("E cycle", cycle - self.rise, 1000)
            self.rise = cycle
            if rw:
                self.driving = True
                if not self.have_hi:
                    self.polls += 1
        elif pe and not e:
            self.fall = cycle
            self.need("E high", cycle - self.rise, 450)
            if not rw:
                self.need("data setup", cycle - self.changed, 195)
            four = self.four_bit                   # as it was before this cycle
            if not rw and (self.have_hi or not four):
                self.execute(cycle, rs, self.hi << 4 | pd if four else pd << 4)
            self.have_hi, self.hi = four and not self.have_hi, pd
        self.prev = (data, rs, rw, e)
        if e and rw and (cycle - self.rise) * NS >= 360:       # tDDR
            status = (cycle < self.busy_until) << 7 | self.ac
            self.out = status & 0xF if self.have_hi else status >> 4
        elif e and rw:
            self.out = 0                                       # not valid yet: looks ready
        if not e and cycle - self.fall >= 1:
            self.driving = False
        return {self.d4 + i: self.out >> i & 1 for i in range(4)} if self.driving else {}

    def text(self, addr, n):
        return "".join(map(chr, self.ddram[addr:addr + n]))
