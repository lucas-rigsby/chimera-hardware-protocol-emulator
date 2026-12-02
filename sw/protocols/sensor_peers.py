"""Peer device models for the sensor and bus protocols (test_sensors.py).

Each model follows its protocol's standard, not our firmware: timing comes from
the datasheet or the standard and is checked on the resolved pin levels the bench
gives every clk. Times are in clks at 50 MHz (US = 50 clks per microsecond).

  OneWireDevice    1-Wire slave with a 64-bit ROM ID (Read ROM 0x33)
  WiegandReceiver  Wiegand access-control panel input (D0/D1)
  Eeprom93C46      Microwire serial EEPROM, x16 organization (64 x 16 bits)
  SentReceiver     SAE J2716 SENT decoder (no sigrok decoder exists)
  Sdi12Datalogger  SDI-12 recorder: break, command, response checker
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from proto.bench import CLK_HZ, Peer  # noqa: E402

US = CLK_HZ // 1_000_000


def bit(levels: int, g: int) -> int:
    return (levels >> g) & 1


# ------------------------------------------------------------------ 1-Wire
def crc8_maxim(data: bytes) -> int:
    """Dallas/Maxim CRC-8 (x^8 + x^5 + x^4 + 1), as in Maxim app note 27."""
    crc = 0
    for byte in data:
        for _ in range(8):
            mix = (crc ^ byte) & 1
            crc >>= 1
            if mix:
                crc ^= 0x8C
            byte >>= 1
    return crc


def onewire_rom(family: int, serial: int, bad_crc: bool = False) -> bytes:
    """The 8 ROM bytes in wire order: family, serial (LSB first), CRC."""
    body = bytes([family]) + serial.to_bytes(6, "little")
    crc = crc8_maxim(body) ^ (0x01 if bad_crc else 0)
    return body + bytes([crc])


class OneWireDevice(Peer):
    """Standard-speed 1-Wire slave (DS18B20-like timing, Maxim AN126 / datasheet):

    - a low pulse >= 480 us is a reset; the device waits 30 us after the rising
      edge, then pulls low 120 us (presence, allowed 15-60 / 60-240 us);
    - every other falling edge starts a time slot: the device samples DQ 30 us
      after it (window 15-60 us) or, when sending a 0, holds DQ low for 30 us;
    - ROM commands: 0x33 Read ROM sends the 64-bit ROM LSB first. Others are
      recorded and ignored.
    """

    RESET_MIN = 480 * US
    PRESENCE_WAIT, PRESENCE_LOW = 30 * US, 120 * US
    SAMPLE_AT, HOLD_ZERO = 30 * US, 30 * US

    def __init__(self, pin: int, rom: bytes):
        self.pin, self.rom = pin, rom
        self.pins = (pin,)
        self.prev = 1
        self.fall = None
        self.drive_from = self.drive_until = -1
        self.sample_at = None
        self.state = "idle"
        self.shift = self.nbits = 0
        self.tx_bits: list[int] = []
        self.commands: list[int] = []
        self.resets = 0
        self.rom_bits_sent = 0

    def _driving(self, c):
        return self.drive_from <= c < self.drive_until

    def step(self, cycle, levels):
        dq = bit(levels, self.pin)
        own = self._driving(cycle - 1)             # the level we see is our own pull
        if self.prev and not dq and not own:        # falling edge by the master
            self.fall = cycle
            if self.state == "rom_cmd" or self.state == "idle":
                self.sample_at = cycle + self.SAMPLE_AT
            elif self.state == "send":
                b = self.tx_bits.pop(0)
                self.rom_bits_sent += 1
                if b == 0:
                    self.drive_from, self.drive_until = cycle, cycle + self.HOLD_ZERO
                if not self.tx_bits:
                    self.state = "idle"
        if not self.prev and dq and self.fall is not None and not own:   # rising edge
            if cycle - self.fall >= self.RESET_MIN:
                self.resets += 1
                self.state, self.shift, self.nbits = "rom_cmd", 0, 0
                self.sample_at = None
                self.drive_from = cycle + self.PRESENCE_WAIT
                self.drive_until = self.drive_from + self.PRESENCE_LOW
            self.fall = None
        if self.sample_at is not None and cycle == self.sample_at:
            self.sample_at = None
            if self.state == "rom_cmd":
                self.shift |= dq << self.nbits
                self.nbits += 1
                if self.nbits == 8:
                    self.commands.append(self.shift)
                    if self.shift == 0x33:
                        self.tx_bits = [(b >> i) & 1 for b in self.rom for i in range(8)]
                        self.state = "send"
                    else:
                        self.state = "idle"
        self.prev = dq
        return {self.pin: 0} if self._driving(cycle) else {}


# ------------------------------------------------------------------ Wiegand
class WiegandReceiver(Peer):
    """Wiegand panel input: a falling edge on D0 is a 0 bit, on D1 a 1 bit. A
    frame ends after 10 ms with no pulse (the panel's inter-frame timeout).
    Records pulse widths and bit intervals so the test can check the
    Wiegand timing (pulse 20-100 us, interval 200 us - 20 ms)."""

    FRAME_GAP = 10_000 * US

    def __init__(self, d0: int, d1: int):
        self.d0, self.d1 = d0, d1
        self.prev = (1, 1)
        self.cur: list[int] = []
        self.frames: list[list[int]] = []
        self.widths: list[int] = []
        self.starts: list[int] = []
        self.low_since = None
        self.both_low = False
        self.last = None

    def step(self, cycle, levels):
        d0, d1 = bit(levels, self.d0), bit(levels, self.d1)
        if not d0 and not d1:
            self.both_low = True
        for line, val in ((0, d0), (1, d1)):
            if self.prev[line] and not val:
                self.cur.append(line)
                self.starts.append(cycle)
                self.low_since = cycle
                self.last = cycle
            if not self.prev[line] and val and self.low_since is not None:
                self.widths.append(cycle - self.low_since)
                self.low_since = None
        if self.cur and self.last is not None and cycle - self.last > self.FRAME_GAP:
            self.flush()
        self.prev = (d0, d1)
        return {}

    def flush(self):
        if self.cur:
            self.frames.append(self.cur)
            self.cur = []

    @staticmethod
    def parity_ok(frame: list[int]) -> bool:
        """26-bit format: bit 1 even parity over bits 2-13, bit 26 odd over 14-25."""
        return len(frame) == 26 and sum(frame[0:13]) % 2 == 0 and sum(frame[13:26]) % 2 == 1


# ------------------------------------------------------------------ Microwire
class Eeprom93C46(Peer):
    """93C46 serial EEPROM, x16 (ORG = 1): 64 words, 6-bit addresses.

    Per the 93C46 datasheets (Microchip 93LC46B, Atmel AT93C46):
    - CS high, then the first DI = 1 sampled on an SK rise is the start bit;
      then a 2-bit opcode and 6 address bits, sampled on SK rises;
    - READ (10): after the A0 rise DO drives a dummy 0, then D15..D0, each
      changed after an SK rise; further clocks read the next address;
    - EWEN (00 11xxxx) / EWDS (00 00xxxx) enable / disable writes; at power-up
      writes are disabled;
    - WRITE (01 + 16 data bits): the self-timed write starts when CS falls,
      and lasts `t_wc` clks; meanwhile, with CS high, DO shows busy (0) and then
      ready (1) until the next start bit or CS low;
    - DO is high impedance while CS is low.
    """

    def __init__(self, cs, sk, di, do, words=None, t_wc=200 * US):
        self.cs, self.sk, self.di, self.do = cs, sk, di, do
        self.mem = list(words or [0xFFFF] * 64)
        self.t_wc = t_wc
        self.prev_cs = self.prev_sk = 0
        self.state = "deselected"
        self.write_en = False
        self.busy_until = -1
        self.show_status = False
        self.pending = None
        self.out = None
        self.log: list[tuple] = []

    def step(self, cycle, levels):
        cs, sk, di = bit(levels, self.cs), bit(levels, self.sk), bit(levels, self.di)
        if cs and not self.prev_cs:
            self.state, self.n, self.cmd = "start", 0, 0
            self.out = None
        if not cs and self.prev_cs:
            if self.state == "wready" and self.write_en:
                addr, data = self.pending
                self.busy_until = cycle + self.t_wc
                self.show_status = True
                self.mem[addr] = data
                self.log.append(("WRITE", addr, data))
            self.state, self.out = "deselected", None
        if cs and sk and not self.prev_sk:                 # SK rise: sample DI
            if self.state == "start":
                if di:
                    self.state, self.n, self.cmd = "cmd", 0, 0
                    self.show_status = False
            elif self.state == "cmd":
                self.cmd = self.cmd << 1 | di
                self.n += 1
                if self.n == 8:
                    op, addr = self.cmd >> 6, self.cmd & 0x3F
                    if op == 2:
                        self.state, self.addr, self.k = "read", addr, -1
                        self.out = 0                      # dummy zero
                        self.log.append(("READ", addr))
                    elif op == 1:
                        self.state, self.addr, self.n, self.data = "wdata", addr, 0, 0
                    elif op == 0 and addr >> 4 == 3:
                        self.write_en = True
                        self.state = "done"
                        self.log.append(("EWEN",))
                    elif op == 0 and addr >> 4 == 0:
                        self.write_en = False
                        self.state = "done"
                        self.log.append(("EWDS",))
                    else:
                        self.state = "done"               # ERASE/ERAL/WRAL: not modeled
            elif self.state == "read":
                self.k += 1
                if self.k == 16:                          # sequential read
                    self.addr, self.k = (self.addr + 1) & 0x3F, 0
                self.out = (self.mem[self.addr] >> (15 - self.k)) & 1
            elif self.state == "wdata":
                self.data = self.data << 1 | di
                self.n += 1
                if self.n == 16:
                    self.state = "wready"
                    self.pending = (self.addr, self.data)
        self.prev_cs, self.prev_sk = cs, sk
        if cs and self.state == "start" and self.show_status:
            return {self.do: 0 if cycle < self.busy_until else 1}
        if cs and self.out is not None:
            return {self.do: self.out}
        return {}


# ------------------------------------------------------------------ SENT
CRC4_TABLE = [0, 13, 7, 10, 14, 3, 9, 4, 1, 12, 6, 11, 15, 2, 8, 5]


def sent_crc4(nibbles) -> int:
    """SAE J2716 (JAN2010) recommended CRC-4: table method from the standard's
    appendix, seed 5, over the data nibbles, then one extra zero nibble."""
    c = 5
    for n in nibbles:
        c = n ^ CRC4_TABLE[c]
    return CRC4_TABLE[c]


class SentReceiver(Peer):
    """SENT receiver (ECU side). Listens to falling edges only, as J2716 does:
    each nibble is falling edge to falling edge. The clock tick is learned from
    each sync pulse (56 ticks; accepted if the tick is within +/-25 % of the
    nominal 3 us, then nibbles must be 12-27 ticks), and every pulse's low time
    must be >= 4 ticks. Frames: sync, status, six data nibbles, CRC, then a
    pause pulse (12-768 ticks) or the next sync."""

    def __init__(self, pin: int, tick_us: float = 3.0, n_data: int = 6):
        self.pin, self.nominal, self.n_data = pin, tick_us * US, n_data
        self.prev = 1
        self.edges: list[int] = []
        self.rises: list[int] = []
        self.frames: list[dict] = []
        self.errors: list[str] = []

    def step(self, cycle, levels):
        v = bit(levels, self.pin)
        if self.prev and not v:
            self.edges.append(cycle)
        if not self.prev and v:
            self.rises.append(cycle)
        self.prev = v
        return {}

    def decode(self):
        e = self.edges
        i = 0
        while i + 1 < len(e):
            d = e[i + 1] - e[i]
            tick = d / 56
            if abs(tick - self.nominal) > 0.25 * self.nominal:
                i += 1
                continue
            need = 1 + self.n_data + 1
            if i + 1 + need >= len(e):
                break
            vals = []
            for k in range(need):
                ticks = (e[i + 2 + k] - e[i + 1 + k]) / tick
                v = round(ticks) - 12
                if abs(ticks - round(ticks)) > 0.25 or not 0 <= v <= 15:
                    self.errors.append(f"nibble {k} of frame at {e[i]}: {ticks:.2f} ticks")
                vals.append(v)
            status, data, crc = vals[0], vals[1:-1], vals[-1]
            frame = dict(start=e[i], tick=tick, status=status, data=data, crc=crc,
                         crc_ok=crc == sent_crc4(data))
            # low time of every pulse in the frame >= 4 ticks
            for f in e[i:i + 2 + need]:
                r = next((r for r in self.rises if r > f), None)
                if r is not None and (r - f) < 4 * tick - 1:
                    self.errors.append(f"pulse at {f}: low {(r - f) / tick:.2f} ticks")
            nxt = i + 1 + need
            if nxt + 1 < len(e):
                pause = (e[nxt + 1] - e[nxt]) / tick
                frame["pause"] = round(pause)
            self.frames.append(frame)
            i = nxt
        return self.frames


# ------------------------------------------------------------------ SDI-12
SDI_BIT = CLK_HZ / 1200


def sdi12_frame(ch: int) -> list[int]:
    """Line levels (1 = spacing/high) for one 7E1 character, inverted logic."""
    data = [(ch >> i) & 1 for i in range(7)]
    par = sum(data) & 1
    return [1] + [1 - b for b in data] + [1 - par] + [0]


class Sdi12Datalogger(Peer):
    """SDI-12 v1.4 data recorder, the referee for the sensor firmware.

    It drives the line (tri-state) for: a break of `break_ms` spacing (>= 12 ms),
    marking for `mark_ms` (>= 8.33 ms), then the command characters back to back;
    then it releases the line (the bus pulls it to marking).

    It then receives the sensor's response with its own UART (inverted 7E1,
    sampled at bit centers from each start edge) and checks parity and stop
    bits. It records when the response began relative to the end of the
    command's last stop bit (SDI-12: the sensor marks >= 8.33 ms, then starts
    within 15 ms).
    """

    def __init__(self, pin: int, command: str, start=1000, break_ms=12.2, mark_ms=8.5):
        self.pin = pin
        self.pins = (pin,)
        self.wave: list[tuple[int, int]] = []          # (from clk, level)
        t = float(start)
        self.wave.append((int(t), 1))
        t += break_ms * 1000 * US
        self.wave.append((int(t), 0))
        t += mark_ms * 1000 * US
        for ch in command.encode():
            for lv in sdi12_frame(ch):
                self.wave.append((int(round(t)), lv))
                t += SDI_BIT
        self.release_at = int(round(t))                # end of the last stop bit
        self.cmd_end = self.release_at
        self.rx: list[tuple[int, int, bool]] = []      # (start clk, char, ok)
        self.prev = 0
        self.wi = 0
        self.rx_start = None

    def step(self, cycle, levels):
        v = bit(levels, self.pin)
        drive = None
        if cycle < self.release_at:
            while self.wi + 1 < len(self.wave) and self.wave[self.wi + 1][0] <= cycle:
                self.wi += 1
            if self.wave[self.wi][0] <= cycle:
                drive = self.wave[self.wi][1]
        elif self.rx_start is None:
            if v and not self.prev:
                self.rx_start, self.samples = cycle, []
        if self.rx_start is not None:
            k = len(self.samples)
            if cycle == self.rx_start + int(round((k + 0.5) * SDI_BIT)):
                self.samples.append(v)
                if len(self.samples) == 10:
                    s = self.samples
                    data = [1 - b for b in s[1:8]]
                    ch = sum(b << i for i, b in enumerate(data))
                    ok = s[0] == 1 and (sum(data) + (1 - s[8])) % 2 == 0 and s[9] == 0
                    self.rx.append((self.rx_start, ch, ok))
                    self.rx_start = None
        self.prev = v
        return {} if drive is None else {self.pin: drive}

    @property
    def text(self) -> str:
        return "".join(chr(c) for _, c, _ in self.rx)
