"""Cycle-exact reference model (ISS) of protocol_emulator (R33).

The rules come from docs/spec.md, docs/isa.md (encoding and cycle model) and
docs/regmap.md. Section numbers in comments (§n) refer to docs/isa.md.

Independence: this is an instruction interpreter written from the semantics in
docs/isa.md. Each instruction is decoded into Python values and executed with
explicit if/else rules. The CRC uses the bit-serial rule of R13 literally, one
bit per loop iteration. The RTL instead does a single-cycle datapath with
unrolled CRC steps and muxes, so the two share no structure.

Exactness: all state is Python int, masked to its documented width after every
update (32 bits for X/Y/ISR/OSR/T/CRC, 8 for pc). Python ints never overflow,
so the only truncation is the explicit masking the spec requires.

Timing convention: `step()` models one clk cycle. Inputs given to step(c) are
the pad levels during cycle c, captured by the first synchronizer flop at the
edge that ends cycle c. The outputs step(c) returns are the flop values after
that edge, i.e. what the pins show during cycle c+1. An instruction "issued at
edge k" executes in cycle k (R10).

Host operations are transaction-level (R33). Call `host_*` before `step()` to
apply that operation in the coming cycle. Reads return start-of-cycle values;
writes land at the end of the cycle. uo_out[0] (MISO) is always 0 here.

Unspecified-input choice: output-only GPIO8-13 read as 0 unless LOOPBACK = 1.
They have no input pad.

Out-of-scope use (R7) and other preconditions raise AssertionError citing the
requirement.

Doctests (python3 -m doctest sw/iss/iss.py):

>>> crc_bits([(c >> i) & 1 for c in b"123456789" for i in range(8)],
...          poly=0xEDB88320, init=0xFFFFFFFF, width=32, msb=False) ^ 0xFFFFFFFF == 0xCBF43926
True
>>> crc_bits([(c >> i) & 1 for c in b"123456789" for i in range(8)],
...          poly=0xA001, init=0xFFFF, width=16, msb=False) ^ 0xFFFF == 0xB4C8
True
>>> crc_bits([(c >> (7 - i)) & 1 for c in b"123456789" for i in range(8)],
...          poly=0x4599, init=0, width=15, msb=True) == 0x059E
True
>>> crc_bits([(0x5A >> i) & 1 for i in range(8)], poly=1, init=0, width=1, msb=False)
0
>>> stuff_tx([0, 0, 0, 0, 0, 0], 5)
[0, 0, 0, 0, 0, 1, 0]
>>> destuff_rx([0, 0, 0, 0, 0, 1, 0], 5)
([0, 0, 0, 0, 0, 0], False)
>>> all(fn() == want for fn, want, why in DIRECTED)
True
"""
from __future__ import annotations

import os
import random
import sys
from collections import deque
from dataclasses import dataclass, field, fields, replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from asm.asm import (JMP_COND, assemble, encode_in, encode_irq, encode_jmp,  # noqa: E402
                     encode_mov, encode_out, encode_pull, encode_push, encode_set,
                     encode_wait, nop)

M32 = 0xFFFF_FFFF
NGPIO = 19
NENG = 4


def _m(n: int) -> int:
    return M32 if n >= 32 else (1 << n) - 1


def _thresh(v: int) -> int:
    return 32 if v == 0 or v >= 32 else v


def _bitrev32(v: int) -> int:
    return int(f"{v & M32:032b}"[::-1], 2)


def _rot32(v: int, base: int) -> int:
    """Rotate so GPIO `base` becomes bit 0 (IN window, pins wrap modulo 32)."""
    base %= 32
    v &= M32
    return ((v >> base) | (v << (32 - base))) & M32 if base else v


def _write_window(reg: int, base: int, count: int, val: int) -> int:
    for i in range(count):
        p = (base + i) % 32
        reg = (reg & ~(1 << p)) | (((val >> i) & 1) << p)
    return reg & M32


# ---------------------------------------------------------------- pure rules
def crc_step(crc: int, bit: int, poly: int, width: int, msb: bool) -> int:
    """One bit of R13. LSB rule: shift right. MSB rule: shift left. Masked to W."""
    mask = _m(width)
    if msb:
        fb = ((crc >> (width - 1)) & 1) ^ bit
        return ((crc << 1) ^ (poly if fb else 0)) & mask
    fb = (crc ^ bit) & 1
    return ((crc >> 1) ^ (poly if fb else 0)) & mask


def crc_bits(bits, poly, init, width, msb) -> int:
    c = init & _m(width)
    for b in bits:
        c = crc_step(c, b, poly, width, msb)
    return c


def _run_next(run: int, last: int, b: int, ones: bool) -> int:
    if ones:
        return run + 1 if b else 0
    return run + 1 if (run and b == last) else 1


def stuff_tx(bits, n, ones=False):
    """R23 TX stuffing applied to a data-bit sequence; returns line bits."""
    assert ones or n >= 2, "R23: identical mode needs N >= 2 (N=1 stuffs forever)"
    out, run, last = [], 0, 0
    data = list(bits)
    i = 0
    while i < len(data):
        if run == n:
            s = 0 if ones else 1 - last
            out.append(s)
            last, run = s, (0 if ones else 1)
            continue
        b = data[i]
        out.append(b)
        run, last = _run_next(run, last, b, ones), b
        i += 1
    return out


def destuff_rx(line, n, ones=False):
    """R23 RX destuffing; returns (data bits, stufferr)."""
    data, run, last, err = [], 0, 0, False
    for b in line:
        if run == n:
            if (b == 1) if ones else (b == last):
                err = True
            last, run = b, ((1 if b else 0) if ones else 1)
            continue
        data.append(b)
        run, last = _run_next(run, last, b, ones), b
    return data, err


# ---------------------------------------------------------------- decode
@dataclass(frozen=True)
class Instr:
    op: int
    delay: int
    side: int
    args: int

    @staticmethod
    def decode(w: int) -> "Instr":
        assert 0 <= w <= M32, "R8: instruction is 32 bits"
        return Instr(w >> 29, (w >> 24) & 31, (w >> 19) & 31, w & 0x7FFFF)

    def f(self, hi: int, lo: int) -> int:
        return (self.args >> lo) & _m(hi - lo + 1)


_USED = {0: (0xF << 15) | 0xFF, 1: (1 << 18) | (7 << 15) | (1 << 14) | 31,
         2: (7 << 16) | 31, 3: (0xF << 15) | 31, 4: 0xF << 15,
         5: (0xF << 15) | (3 << 13) | (0xF << 9), 6: (3 << 17) | 7, 7: (7 << 16) | 0xFFFF}


def check_encoding(w: int) -> None:
    """R7, isa.md §2: reserved encodings and set unused bits are illegal."""
    i = Instr.decode(w)
    assert i.args & ~_USED[i.op] == 0, f"R7: unused argument bits set in {w:#010x}"
    if i.op == 0:
        assert i.f(18, 15) <= 13, "R7: reserved JMP condition"
    elif i.op == 1:
        src = i.f(17, 15)
        assert src <= 6, "R7: reserved WAIT source"
        if src in (3, 4, 5, 6):
            assert i.f(18, 18) == 1, "R7: wait deadline/pattern/change needs polarity 1"
        if src in (3, 5):
            assert i.f(14, 14) == 0, "R7: wait deadline cannot take a timeout"
    elif i.op == 3:
        assert i.f(18, 15) <= 9, "R7: reserved OUT dest"
    elif i.op == 4:
        if i.f(15, 15):
            assert i.f(18, 18) == 0, "R7: ifnotempty is for PUSH only"
            assert i.f(17, 17) == 0, "R7: iffull and ifnotempty together"
    elif i.op == 5:
        assert i.f(18, 15) <= 11 and i.f(14, 13) <= 2 and i.f(12, 9) <= 10, \
            "R7: reserved MOV dest/op/src"
    elif i.op == 6:
        assert i.f(18, 17) <= 2, "R7: reserved IRQ mode"
    elif i.op == 7:
        assert i.f(18, 16) <= 4, "R7: reserved SET dest"
        if i.f(18, 16) not in (1, 2):
            assert i.f(15, 8) == 0, "R7: SET data wider than 8 bits for pins/pindirs/stuff"


# ---------------------------------------------------------------- state
@dataclass
class Fifo:
    q: deque = field(default_factory=deque)
    depth: int = 4

    @property
    def level(self) -> int:
        return len(self.q)

    @property
    def full(self) -> bool:
        return len(self.q) >= self.depth

    @property
    def empty(self) -> bool:
        return not self.q


@dataclass
class Cfg:
    """Engine config registers (docs/regmap.md), raw 32-bit values."""
    clkdiv: int = 0x0001_0000
    execctrl: int = 0x0000_FF00
    shiftctrl: int = 0x0000_000C
    pinctrl: int = 0
    crccfg: int = 0
    crcpoly: int = 0
    stuffctrl: int = 5
    patmask: int = 0
    patval: int = 0
    period: int = 0              # R12: [23:8] INT, [7:0] FRAC

    def g(self, reg: str, hi: int, lo: int) -> int:
        return (getattr(self, reg) >> lo) & _m(hi - lo + 1)


# Clks per engine turn (R9): 4. ISS_SLOT=2 is a study aid, not the chip.
SLOT = int(os.environ.get('ISS_SLOT', '4'))
# Fast mode (register 0x0A bit 1): only engines 0 and 1 run, each every 2nd clk.
# ISS_FAST=1 makes it the reset value, to run the protocol tests in it.
FAST_RV = int(os.environ.get('ISS_FAST', '0'))
SLOT_CLKS = 2 if FAST_RV else SLOT     # engine turn at reset: pin edges fall on this grid


@dataclass
class Engine:
    enabled: bool = False
    pc: int = 0
    x: int = 0
    y: int = 0
    isr: int = 0
    osr: int = 0
    isr_count: int = 0
    osr_count: int = 32          # regmap: empty after reset
    dl: int = 0                  # R12 deadline D
    pacc: int = 0                # R12 PERIOD fraction accumulator
    stamp: int = 0               # R35
    snap: int = 0                # R35
    mstamp: int = 0              # R35: CYCLE when the pattern last started to match
    mprev: bool = False          # R35: pattern matched in the previous enabled cycle
    dptr: int = 0                # R36
    dend: bool = False           # R36
    dmem_fresh: bool = False     # R36: DPTR written / DMEM pushed this cycle
    crc: int = 0
    delay_cnt: int = 0
    stalled: bool = False
    irq_wait_armed: bool = False
    exec_word: int = 0
    exec_pending: bool = False
    exec_from_host: bool = False
    step_pending: bool = False
    timeout: bool = False
    stufferr: bool = False
    stuffed: bool = False        # isa §8: last stuffing-unit IN/OUT was a stuff bit
    stuff_en: int = 0           # bit0 TX, bit1 RX (SET STUFF)
    tx_run: int = 0
    tx_last: int = 0
    rx_run: int = 0
    rx_last: int = 0
    pin_out: int = 0
    pin_oe: int = 0
    div_cnt: int = 1 if FAST_RV else SLOT - 1      # clks until the next slot is due, plus SLOT-1
    div_acc: int = 0
    cfg: Cfg = field(default_factory=Cfg)


@dataclass
class Sample:
    """What an engine reads in the clk before its commit clk (isa §3)."""
    fetch_ok: bool = False
    word: int | None = None
    tx_empty: bool = True
    tx_head: int = 0
    tx_level: int = 0
    rx_level: int = 0
    dmem_word: int | None = None
    dmem_busy: bool = False
    mstamp: int = 0


class _Cycle:
    """Effects collected during one cycle, applied together at the clock edge."""

    def __init__(self):
        self.pushes: list = []
        self.pops: list = []
        self.irq_set = 0
        self.irq_clr = 0
        self.rxovf = 0
        self.reg_writes: list = []
        self.bank_busy = 0
        self.dmem_writes: list = []
        self.dmem_busy = 0


class System:
    """Whole-chip cycle model: 4 engines, IMEM, FIFOs, IRQ, GPIO, host registers."""

    def __init__(self):
        self.reset()

    # ------------------------------------------------------------ reset (R1)
    def reset(self):
        self.imem: list[int | None] = [None] * 256        # R1: IMEM not reset
        self.eng = [Engine() for _ in range(NENG)]
        self.tx = [Fifo() for _ in range(NENG)]
        self.rx = [Fifo() for _ in range(NENG)]
        self.samp = [Sample() for _ in range(NENG)]
        self.fast = self.fast_req = FAST_RV
        self._late: list = []
        self.txovf = self.rxunf = self.rxovf = 0
        self.irq_flags = self.irq_mask = self.rxie = self.txie = 0
        self.cycle = 0
        self.gpio_own = [0] * NGPIO
        self.imem_map = 0xE4
        self.chain = 0
        self.loopback = 0
        self.sync1 = self.sync2 = 0
        self.out_q = self.oe_q = 0
        self.host_irq_q = 0
        self.bank_busy = 0      # banks the host used last cycle -> fetch_ok = 0 now
        self.dmem: list[int | None] = [None] * 1024       # R36: DMEM not reset
        self.dmem_map = 0x4
        self.dmem_busy = 0      # DMEM banks the host used last cycle
        self._ops: list = []
        self.stats: dict[str, int] = {}

    def _stat(self, k: str):
        self.stats[k] = self.stats.get(k, 0) + 1

    def bank_owner(self, b: int) -> int:
        return (self.imem_map >> (2 * b)) & 3

    def dmem_owner(self, b: int) -> int:
        return (self.dmem_map >> (2 * b)) & 3

    def dmem_region(self, e: int) -> list[int]:
        """R36: the engine's DMEM words, owned banks in address order."""
        return [a for b in range(2) if self.dmem_owner(b) == e
                for a in range(512 * b, 512 * b + 512)]

    def _dptr_next(self, e: int, dptr: int) -> tuple[int, bool]:
        """R36: advance DPTR; wrap to the region start and set DEND past its end."""
        region = self.dmem_region(e)
        i = region.index(dptr)
        return (region[0], True) if i + 1 == len(region) else (region[i + 1], False)

    def host_write_dmem(self, addr: int, word: int):
        assert 0 <= addr < 1024 and 0 <= word <= M32
        assert not self.eng[self.dmem_owner(addr >> 9)].enabled, \
            "R7: DMEM write to a bank of an enabled engine"
        self._ops.append(("wdmem", addr, word))

    def host_read_dmem(self, addr: int):
        assert not self.eng[self.dmem_owner(addr >> 9)].enabled, \
            "R7: DMEM read of a bank of an enabled engine"
        self._ops.append(("rdmem", addr, 0))
        return self.dmem[addr]

    def _push_target(self, e: int) -> Fifo:
        return self.tx[(e + 1) % NENG] if (self.chain >> e) & 1 else self.rx[e]

    def outputs(self) -> dict:
        return dict(uo_out=((self.out_q >> 8) & 0x3F) << 2 | self.host_irq_q << 1,
                    uio_out=self.out_q & 0xFF, uio_oe=self.oe_q & 0xFF)

    # ------------------------------------------------------------ host ops
    def host_write_reg(self, addr: int, value: int):
        self._ops.append(("wreg", addr, value & M32))

    def host_read_reg(self, addr: int) -> int:
        return self._read_reg(addr)

    def host_write_imem(self, addr: int, word: int):
        assert 0 <= addr <= 255 and 0 <= word <= M32
        assert not self.eng[self.bank_owner(addr >> 6)].enabled, \
            "R7: IMEM write to a bank an enabled engine fetches from"
        self._ops.append(("wimem", addr, word))

    def host_read_imem(self, addr: int):
        assert not self.eng[self.bank_owner(addr >> 6)].enabled, \
            "R7: IMEM read of a bank an enabled engine fetches from"
        self._ops.append(("rimem", addr, 0))
        return self.imem[addr]

    def host_tx_push(self, e: int, word: int):
        assert not (self.chain >> ((e - 1) % NENG)) & 1, "R7: TX_PUSH into a chained FIFO"
        self._ops.append(("push", e, word & M32))

    def host_rx_pop(self, e: int) -> int:
        assert not (self.chain >> e) & 1, "R7: RX_POP from a chained source"
        self._ops.append(("pop", e, 0))
        return self.rx[e].q[0] if self.rx[e].q else 0

    def _read_reg(self, a: int) -> int:
        if a == 0x00:
            return sum(int(en.enabled) << i for i, en in enumerate(self.eng))
        if a == 0x01:
            return self.txovf | self.rxunf << 4 | self.rxovf << 8
        if a == 0x02:
            return sum((self.tx[e].level | self.rx[e].level << 4) << (8 * e) for e in range(NENG))
        if a == 0x03:
            return self.irq_flags | self.irq_mask << 8 | self.rxie << 16 | self.txie << 20
        if a == 0x04:
            return self.cycle
        if a == 0x05:
            return self.sync2
        if a in (0x06, 0x07):
            lo, hi = (0, 10) if a == 0x06 else (10, NGPIO)
            return sum(self.gpio_own[i] << (3 * (i - lo)) for i in range(lo, hi))
        if a == 0x08:
            return self.imem_map
        if a == 0x09:
            return self.chain
        if a == 0x0A:
            return self.loopback | self.fast_req << 1
        if a == 0x0B:
            return self.dmem_map
        if 0x10 <= a < 0x50:
            e, k = (a - 0x10) >> 4, (a - 0x10) & 15
            en, c = self.eng[e], self.eng[e].cfg
            return {0: c.clkdiv, 1: c.execctrl, 2: c.shiftctrl, 3: c.pinctrl, 4: en.pc,
                    6: c.crccfg, 7: c.crcpoly, 8: en.crc, 9: c.stuffctrl, 10: c.patmask,
                    11: c.patval, 12: c.period, 13: en.dptr, 14: en.mstamp}.get(k, 0)
        if 0x50 <= a < 0x70:
            e, k = (a - 0x50) >> 3, (a - 0x50) & 7
            en = self.eng[e]
            if k == 5:
                phase = 2 if en.delay_cnt else (1 if en.stalled else 0)
                return (en.isr_count | en.osr_count << 6 | phase << 12 | en.delay_cnt << 14
                        | en.timeout << 19 | en.stufferr << 20 | en.tx_run << 21
                        | en.rx_run << 25 | en.exec_pending << 29 | en.enabled << 30
                        | en.dend << 31)
            return {0: en.x, 1: en.y, 2: en.isr, 3: en.osr, 4: en.dl, 6: en.stamp,
                    7: en.snap}.get(k, 0)
        return 0

    # ------------------------------------------------------------ one clock
    def step(self, ui_in: int = 0, uio_in: int = 0) -> dict:
        """Advance one clk cycle; see the module docstring for timing."""
        cx = _Cycle()
        gpio = self.sync2
        # R6: HOST_IRQ is the registered OR of start-of-cycle sources.
        irq_next = int(bool((self.irq_flags & self.irq_mask) or any(
            ((self.rxie >> i) & 1 and not self.rx[i].empty)
            or ((self.txie >> i) & 1 and not self.tx[i].full) for i in range(NENG))))
        # Turns (isa §3): engine e commits in cycles with CYCLE % SLOT == e % SLOT and
        # samples in the clk before. The match stamp runs every clk for every engine.
        due = [self._due(e, self.cycle) for e in range(NENG)]
        fast_next = self.fast_req if self.cycle & 3 == 3 else self.fast   # changes on a full round
        new = [self._eval_engine(e, gpio, cx) if due[e]
               else self._sample(e) if self._due(e, self.cycle + 1)
               else replace(self.eng[e], dmem_fresh=False)
               for e in range(NENG)]
        for e, old in enumerate(self.eng):
            if old.enabled:                  # R35 match stamp: rising edge of the pattern match
                m = (gpio & old.cfg.patmask) == old.cfg.patval
                if m and not old.mprev:
                    new[e].mstamp = self.cycle
                new[e].mprev = m
        # host operations (FIFO full/empty from start of cycle)
        imem_w = []
        for kind, a, v in self._ops:
            if kind == "wreg":
                cx.reg_writes.append((a, v))
            elif kind in ("wimem", "rimem"):
                cx.bank_busy |= 1 << (a >> 6)
                if kind == "wimem":
                    imem_w.append((a, v))
            elif kind == "push":
                if self.tx[a].full:
                    self.txovf |= 1 << a                     # R4
                else:
                    cx.pushes.append((self.tx[a], v))
            elif kind == "pop":
                if self.rx[a].empty:
                    self.rxunf |= 1 << a                     # R4
                else:
                    cx.pops.append(self.rx[a])
            elif kind in ("wdmem", "rdmem"):                 # R36 host access
                cx.dmem_busy |= 1 << (a >> 9)
                if kind == "wdmem":
                    cx.dmem_writes.append((a, v))
        # GPIO input synchronizers; loopback is the wired-AND of registered
        # engine pin state (R27, same latency as pads).
        if self.loopback:
            pad = 0
            for i in range(NGPIO):
                bit = 1
                for en in self.eng:
                    if (en.pin_oe >> i) & 1:
                        bit &= (en.pin_out >> i) & 1
                pad |= bit << i
        else:
            pad = (uio_in & 0xFF) | ((ui_in >> 3) & 0x1F) << 14
        # output flops: start-of-cycle owner selects the engine's next pin state
        out = oe = 0
        for i in range(NGPIO):
            o = self.gpio_own[i]
            if 1 <= o <= 4:
                out |= ((new[o - 1].pin_out >> i) & 1) << i
                oe |= ((new[o - 1].pin_oe >> i) & 1) << i
        # ---- clock edge: commit everything
        for f in cx.pops:
            f.q.popleft()
        for f, w in cx.pushes:
            f.q.append(w)
        for a, v in imem_w:
            self.imem[a] = v
        for a, v in cx.dmem_writes:
            self.dmem[a] = v
        self.eng = new
        self.sync2, self.sync1 = self.sync1, pad
        self.out_q, self.oe_q, self.host_irq_q = out, oe, irq_next
        late = [x for x in self._late if due[x[0]]]
        self._late = [x for x in self._late if not due[x[0]]]
        for e, a, v in late:                                 # held for the commit clk
            self._commit_engine(e, a, v)
        for a, v in cx.reg_writes:                           # host wins (isa §3.8)
            self._commit_reg(a, v)
            # engine state changes only in the engine's own commit cycle
            for e in self._engines_written(a):
                if self.fast and e > 1:
                    continue                                 # parked: the write is dropped
                if due[e]:
                    assert not any(x[0] == e for x in late), "R2: engine writes need SLOT clks between them"
                    self._commit_engine(e, a, v)
                else:
                    assert not any(x[0] == e for x in self._late), "R2: engine writes need SLOT clks between them"
                    self._late.append((e, a, v))
        self.rxovf |= cx.rxovf                               # sticky set wins over W1C
        self.irq_flags = ((self.irq_flags & ~cx.irq_clr) | cx.irq_set) & 0xFF   # set wins
        self.bank_busy = cx.bank_busy
        self.dmem_busy = cx.dmem_busy
        self.fast = fast_next
        self.cycle = (self.cycle + 1) & M32
        self._ops = []
        return self.outputs()

    def _due(self, e: int, cycle: int) -> bool:
        """Engine e commits in this cycle."""
        return cycle & 1 == e if self.fast else cycle % SLOT == e % SLOT

    # ------------------------------------------------------------ register writes
    @staticmethod
    def _engines_written(a: int) -> list[int]:
        """Engines whose own state (not config) a register write changes."""
        if a == 0x00:
            return list(range(NENG))
        if 0x10 <= a < 0x50 and (a & 15) in (4, 5, 8, 13):   # PC, INSTR, CRCVAL, DPTR
            return [(a - 0x10) >> 4]
        return []

    def _commit_engine(self, e: int, a: int, v: int):
        en = self.eng[e]
        k = a & 15
        if a == 0x00:
            en.enabled = bool((v >> e) & 1)
            if (v >> (4 + e)) & 1:                           # RESTART
                en.pc = en.cfg.g("execctrl", 7, 0)
                en.isr = en.osr = en.isr_count = en.delay_cnt = 0
                en.osr_count = 32
                en.stalled = en.irq_wait_armed = False
                en.exec_pending = en.exec_from_host = False
                en.tx_run = en.rx_run = 0
            if (v >> (8 + e)) & 1:                           # DIVSYNC
                en.div_cnt, en.div_acc = (1 if self.fast else SLOT - 1), 0
            if (v >> (12 + e)) & 1:                          # STEP (R26)
                assert not en.enabled, "R26: STEP applies to a disabled engine"
                en.step_pending = True
        elif k == 4:
            en.pc = v & 0xFF                                 # host jump (isa §6)
        elif k == 5:
            check_encoding(v)                                # INSTR (isa §3)
            en.exec_word, en.exec_pending, en.exec_from_host = v, True, True
        elif k == 8:
            en.crc = v & _m(en.cfg.g("crccfg", 4, 0) + 1)
        else:
            en.dptr, en.dend, en.dmem_fresh = v & 0x3FF, False, True

    def _commit_reg(self, a: int, v: int):
        if a == 0x01:
            self.txovf &= ~v & 0xF
            self.rxunf &= ~(v >> 4) & 0xF
            self.rxovf &= ~(v >> 8) & 0xF
        elif a == 0x03:
            self.irq_flags &= ~v & 0xFF
            self.irq_mask, self.rxie, self.txie = (v >> 8) & 0xFF, (v >> 16) & 0xF, (v >> 20) & 0xF
        elif a in (0x06, 0x07):
            lo, hi = (0, 10) if a == 0x06 else (10, NGPIO)
            for i in range(lo, hi):
                self.gpio_own[i] = (v >> (3 * (i - lo))) & 7
        elif a == 0x08:
            for b in range(4):
                old, new = self.bank_owner(b), (v >> (2 * b)) & 3
                assert old == new or not (self.eng[old].enabled or self.eng[new].enabled), \
                    "R7: IMEM_MAP change on a bank an enabled engine uses"
            self.imem_map = v & 0xFF
        elif a == 0x09:
            self.chain = v & 0xF
        elif a == 0x0A:
            self.loopback, self.fast_req = v & 1, (v >> 1) & 1
        elif a == 0x0B:
            for b in range(2):
                old, new = self.dmem_owner(b), (v >> (2 * b)) & 3
                assert old == new or not (self.eng[old].enabled or self.eng[new].enabled), \
                    "R7: DMEM_MAP change involving an enabled engine"
            self.dmem_map = v & 0xF
        elif 0x10 <= a < 0x50:
            e, k = (a - 0x10) >> 4, (a - 0x10) & 15
            en, c = self.eng[e], self.eng[e].cfg
            if k in (4, 5):
                return
            if k >= 14:                                      # reserved (regmap)
                return
            assert not en.enabled, "R7: engine config write while enabled"
            if k == 0:
                c.clkdiv = v & 0xFFFF_FF00
            elif k == 1:
                assert ((v >> 21) & 7) <= (4 if (v >> 24) & 1 else 5), "R8: side-set count"
                c.execctrl = v & 0x7FFF_FFFF
            elif k == 2:
                assert not ((v >> 16) & 1 and (v >> 17) & 1), "R7: both FIFO joins set"
                if ((v ^ c.shiftctrl) >> 16) & 3:
                    assert self.tx[e].empty and self.rx[e].empty, \
                        "R7: FIFO join change while the FIFOs hold data"
                    jt, jr = (v >> 16) & 1, (v >> 17) & 1
                    self.tx[e].depth = 8 if jt else (0 if jr else 4)
                    self.rx[e].depth = 8 if jr else (0 if jt else 4)
                c.shiftctrl = v & 0xFFFFF
            elif k == 3:
                assert ((v >> 16) & 0xF) <= 8 and ((v >> 5) & 0x3F) <= 32, "R8: pin counts"
                c.pinctrl = v & 0x3FFF_FFFF
            elif k == 6:
                assert (v >> 6) & 3 != 3, "R7: reserved CRC source"
                c.crccfg = v & 0xFF
            elif k == 7:
                c.crcpoly = v
            elif k == 9:
                assert 1 <= (v & 0xF) <= 8, "R23: stuff run length 1-8"
                assert (v >> 4) & 1 or (v & 0xF) >= 2, \
                    "R23: identical mode needs N >= 2 (N=1 stuffs forever)"
                c.stuffctrl = v & 0x1F
            elif k == 10:
                c.patmask = v & 0x7FFFF          # one bit per GPIO (regmap)
            elif k == 11:
                c.patval = v & 0x7FFFF
            elif k == 12:
                c.period = v & 0xFFFFFF          # R12: 16.8 fixed point

    # ------------------------------------------------------------ engine
    def _slot(self, en: Engine) -> bool:
        """isa.md §3.1: divider slot this cycle (updates en's divider state)."""
        if not en.enabled:
            return False
        T = 2 if self.fast else SLOT
        if en.div_cnt > T - 1:
            en.div_cnt -= T
            return False
        n, frac = (en.cfg.clkdiv >> 16) or 65536, (en.cfg.clkdiv >> 8) & 0xFF
        if n < T:                                            # CLKDIV < T: every turn
            n, frac, en.div_acc, en.div_cnt = T, 0, 0, T - 1
        acc = en.div_acc + frac
        en.div_acc = acc & 0xFF
        en.div_cnt += n - T + (acc >> 8)
        return True

    def _sample(self, e: int) -> Engine:
        """The clk before engine e commits: read the instruction word, the FIFO
        status and head, the DMEM word and the match stamp. No state changes."""
        en = self.eng[e]
        bank = en.pc >> 6
        tx = self.tx[e]
        self.samp[e] = Sample(
            fetch_ok=self.bank_owner(bank) == e and not (self.bank_busy >> bank) & 1,
            word=self.imem[en.pc], tx_empty=tx.empty, tx_head=tx.q[0] if tx.q else 0,
            tx_level=tx.level, rx_level=self.rx[e].level, dmem_word=self.dmem[en.dptr],
            dmem_busy=bool((self.dmem_busy >> (en.dptr >> 9)) & 1), mstamp=en.mstamp)
        return replace(en)

    def _eval_engine(self, e: int, gpio: int, cx: _Cycle) -> Engine:
        old = self.eng[e]
        en = replace(old)
        bank = old.pc >> 6
        if old.enabled:
            assert self.bank_owner(bank) == e, f"R7: engine {e} pc {old.pc} outside its banks"
        fetch_ok = self.samp[e].fetch_ok
        slot = self._slot(en)
        host_issue = not old.enabled and (old.step_pending or (old.exec_pending and old.exec_from_host))
        en.dmem_fresh = False            # R36: only events of this cycle count next cycle
        if (slot or host_issue) and fetch_ok:
            if host_issue:
                en.step_pending = False
            if old.delay_cnt > 0:
                en.delay_cnt = old.delay_cnt - 1
                self._stat("delay_slot")
            else:
                self._execute(e, old, en, gpio, cx, host_issue)
        return en

    def _execute(self, e, old: Engine, en: Engine, gpio: int, cx: _Cycle, host_issue: bool):
        """Issue one instruction (isa §3.4-§3.6). Mutates `en`."""
        cyc = self.cycle
        reached = ((cyc - old.dl) & M32) < (1 << 31)                 # R12
        c = old.cfg
        from_exec = old.exec_pending
        if from_exec:
            w = old.exec_word
        else:
            w = self.samp[e].word
            assert w is not None, f"R1: engine {e} fetched undefined IMEM[{old.pc}]"
        check_encoding(w)
        ins = Instr.decode(w)
        op = ins.op
        self._stat(f"op{op}")
        g = c.g
        in_right, out_right = g("shiftctrl", 2, 2), g("shiftctrl", 3, 3)
        push_th, pull_th = _thresh(g("shiftctrl", 9, 4)), _thresh(g("shiftctrl", 15, 10))
        out_base, out_cnt = g("pinctrl", 4, 0), g("pinctrl", 10, 5)
        set_base, set_cnt = g("pinctrl", 15, 11), g("pinctrl", 19, 16)
        in_base = g("pinctrl", 24, 20)
        crc_src, crc_w, crc_msb = g("crccfg", 7, 6), g("crccfg", 4, 0) + 1, bool(g("crccfg", 5, 5))
        st_n, st_ones = g("stuffctrl", 3, 0), bool(g("stuffctrl", 4, 4))
        txf, pushf = self.tx[e], self._push_target(e)
        sm = self.samp[e]
        pattern_ok = (gpio & c.patmask) == c.patval
        stall = False
        next_pc = None
        delay = ins.delay
        dmem_push = bool(g("shiftctrl", 18, 18))
        dmem_pull = bool(g("shiftctrl", 19, 19))
        dmem_w = []

        def dmem_check():
            region = self.dmem_region(e)
            assert region, f"R7: engine {e} uses DMEM but owns no bank"
            assert old.dptr in region, f"R7: engine {e} DPTR {old.dptr} outside its banks"

        def dmem_pull_ready() -> bool:
            """R36 read clk: a pull waits one clk after a DPTR write, own DMEM push,
            or host access to the bank in the previous cycle."""
            dmem_check()
            return not old.dmem_fresh and not sm.dmem_busy

        def dmem_pull_word() -> int:
            w = sm.dmem_word
            assert w is not None, f"R7: engine {e} pulled unwritten DMEM[{old.dptr}]"
            en.dptr, wrapped = self._dptr_next(e, old.dptr)
            en.dend = en.dend or wrapped
            self._stat("dmem_pull")
            return w

        def dmem_push_word(word: int):
            dmem_check()
            dmem_w.append((old.dptr, word))
            en.dptr, wrapped = self._dptr_next(e, old.dptr)
            en.dend = en.dend or wrapped
            en.dmem_fresh = True
            self._stat("dmem_push")

        def set_dptr(v: int):
            en.dptr, en.dend, en.dmem_fresh = v & 0x3FF, False, True

        def read_delta() -> int:
            en.stamp = cyc
            return (cyc - old.stamp) & M32
        pin_w, dir_w = [], []
        pushes, pops, irq_set, irq_clr, rxovf = [], [], 0, 0, 0

        def crc_feed(data, n, right):
            assert n <= 8, "R13/R7: at most 8 bits per IN/OUT while the CRC is enabled"
            for i in (range(n) if right else range(n - 1, -1, -1)):
                en.crc = crc_step(en.crc, (data >> i) & 1, c.crcpoly, crc_w, crc_msb)

        if op == 0:                                                  # JMP
            cond, addr = ins.f(18, 15), ins.f(7, 0)
            take = [True, old.x == 0, old.x != 0, old.y == 0, old.y != 0, old.x != old.y,
                    bool((gpio >> g("execctrl", 20, 16)) & 1), old.osr_count < pull_th,
                    pattern_ok, old.timeout, old.stufferr, old.dend, old.stuffed,
                    not (gpio >> g("execctrl", 20, 16)) & 1][cond]
            if cond == 2:
                en.x = (old.x - 1) & M32
            if cond == 4:
                en.y = (old.y - 1) & M32
            if take:
                next_pc = addr
                self._stat("jmp_taken")
        elif op == 1:                                                # WAIT
            pol, src, tmo, idx = ins.f(18, 18), ins.f(17, 15), ins.f(14, 14), ins.f(4, 0)
            if src == 0:
                ok = ((gpio >> idx) & 1) == pol
            elif src == 1:
                ok = ((gpio >> ((in_base + idx) % 32)) & 1) == pol
            elif src == 2:
                ok = ((self.irq_flags >> (idx & 7)) & 1) == pol
                if ok and pol:
                    irq_clr |= 1 << (idx & 7)
            elif src in (3, 5):                                      # R12 deadline
                ok = reached
                if ok and src == 5:                                  # wait deadline+
                    acc = old.pacc + (c.period & 0xFF)
                    en.pacc = acc & 0xFF
                    en.dl = (old.dl + (c.period >> 8) + (acc >> 8)) & M32
            elif src == 4:
                ok = pattern_ok
            else:                                                    # R35 change
                cur = gpio & c.patmask
                ok = cur != old.snap
                if ok:
                    en.snap = cur
            if ok:
                en.timeout = False
            elif tmo and reached:
                en.timeout = True
                self._stat("wait_timeout")
            else:
                stall = True
        elif op == 2:                                                # IN
            src, n = ins.f(18, 16), _n(ins.f(4, 0))
            if src == 6:
                data = cyc & _m(n)                                   # R35 time
            elif src == 7:
                data = read_delta() & _m(n)                          # R35 delta
            else:
                data = [_rot32(gpio, in_base), old.x, old.y, 0, old.isr, old.osr][src] & _m(n)
            discard = False
            if src == 0 and n == 1 and old.stuff_en & 2:             # R23 RX destuff
                b = data
                en.stuffed = old.rx_run == st_n                      # isa §8 STUFFED
                if old.rx_run == st_n:
                    discard = True
                    if (b == 1) if st_ones else (b == old.rx_last):
                        en.stufferr = True
                        self._stat("stufferr")
                    en.rx_last, en.rx_run = b, ((1 if b else 0) if st_ones else 1)
                    self._stat("rx_destuff")
                else:
                    en.rx_run, en.rx_last = _run_next(old.rx_run, old.rx_last, b, st_ones), b
            if not discard:
                if in_right:
                    isr = ((old.isr >> n) | (data << (32 - n))) & M32 if n < 32 else data
                else:
                    isr = ((old.isr << n) | data) & M32
                cnt = min(32, old.isr_count + n)
                if g("shiftctrl", 0, 0) and cnt >= push_th:          # autopush
                    if dmem_push:
                        dmem_push_word(isr)                          # R36: never stalls
                        self._stat("autopush")
                        isr, cnt = 0, 0
                    elif pushf.full:
                        stall = True
                    else:
                        pushes.append((pushf, isr))
                        self._stat("autopush")
                        isr, cnt = 0, 0
                if not stall:
                    en.isr, en.isr_count = isr, cnt
                    if crc_src == 1:
                        crc_feed(data, n, in_right)
        elif op == 3:                                                # OUT
            dest, n = ins.f(18, 15), _n(ins.f(4, 0))
            if dest == 0 and n == 1 and old.stuff_en & 1 and old.tx_run == st_n:
                s = 0 if st_ones else 1 - old.tx_last                # R23 TX stuff bit
                pin_w.append((out_base, out_cnt, s))
                en.tx_last, en.tx_run = s, (0 if st_ones else 1)
                en.stuffed = True                                    # isa §8 STUFFED
                self._stat("tx_stuff")
            else:
                osr, cnt = old.osr, old.osr_count
                if g("shiftctrl", 1, 1) and cnt >= pull_th:          # autopull
                    if dmem_pull:
                        if dmem_pull_ready():                        # R36
                            osr, cnt = dmem_pull_word(), 0
                            self._stat("autopull")
                        else:
                            stall = True
                            self._stat("dmem_read_clk")
                    elif sm.tx_empty:
                        stall = True
                    else:
                        osr, cnt = sm.tx_head, 0
                        pops.append(txf)
                        self._stat("autopull")
                if not stall:
                    if out_right:
                        data, osr = osr & _m(n), (osr >> n if n < 32 else 0)
                    else:
                        data, osr = (osr >> (32 - n)) & _m(n), ((osr << n) & M32 if n < 32 else 0)
                    en.osr, en.osr_count = osr, min(32, cnt + n)
                    if crc_src == 2:
                        crc_feed(data, n, out_right)
                    if dest == 0:
                        pin_w.append((out_base, out_cnt, data))
                        if n == 1 and old.stuff_en & 1:
                            en.tx_run, en.tx_last = _run_next(old.tx_run, old.tx_last, data, st_ones), data
                            en.stuffed = False                       # isa §8 STUFFED
                    elif dest == 1:
                        en.x = data
                    elif dest == 2:
                        en.y = data
                    elif dest == 4:
                        dir_w.append((out_base, out_cnt, data))
                    elif dest == 5:
                        next_pc = data & 0xFF
                    elif dest == 6:
                        en.isr, en.isr_count = data, n
                    elif dest == 7:
                        en.dl = (cyc + 1 + data) & M32               # R12 arm (v4: from next cycle)
                    elif dest == 8:
                        en.dl = (old.dl + data) & M32                # R12 accumulate
                    elif dest == 9:
                        set_dptr(data)                               # R36
        elif op == 4:                                                # PUSH / PULL
            is_pull, cond, block = ins.f(18, 18), ins.f(17, 17), ins.f(16, 16)
            nonempty = ins.f(15, 15)                                 # v4 push ifnotempty
            if not is_pull:
                if not (cond and old.isr_count < push_th) and not (nonempty and old.isr_count == 0):
                    if dmem_push:                                    # R36: never stalls
                        dmem_push_word(old.isr)
                        en.isr, en.isr_count = 0, 0
                    elif pushf.full:
                        if block:
                            stall = True
                        else:
                            rxovf |= 1 << e                          # isa §7: dropped
                            en.isr, en.isr_count = 0, 0
                            self._stat("push_drop")
                    else:
                        pushes.append((pushf, old.isr))
                        en.isr, en.isr_count = 0, 0
                        self._stat("push")
            elif not (cond and old.osr_count < pull_th):
                if dmem_pull:                                        # R36
                    if dmem_pull_ready():
                        en.osr, en.osr_count = dmem_pull_word(), 0
                    else:
                        stall = True
                        self._stat("dmem_read_clk")
                elif sm.tx_empty:
                    if block:
                        stall = True
                    else:
                        en.osr, en.osr_count = old.x, 0
                else:
                    en.osr, en.osr_count = sm.tx_head, 0
                    pops.append(txf)
                    self._stat("pull")
        elif op == 5:                                                # MOV
            dest, mop, src = ins.f(18, 15), ins.f(14, 13), ins.f(12, 9)
            if src == 4:
                lvl = sm.rx_level if g("execctrl", 26, 26) else sm.tx_level
                v = M32 if lvl < g("execctrl", 30, 27) else 0
            elif src == 8:
                v = cyc                                              # R35 time
            elif src == 9:
                v = read_delta()
            elif src == 10:
                v = (cyc - sm.mstamp) & M32                         # R35 since                                     # R35 delta
            else:
                v = {0: _rot32(gpio, in_base), 1: old.x, 2: old.y, 3: 0, 5: old.isr,
                     6: old.osr, 7: old.crc}[src]
            v = (~v & M32) if mop == 1 else (_bitrev32(v) if mop == 2 else v)
            if dest == 0:
                pin_w.append((out_base, out_cnt, v))
            elif dest == 1:
                en.x = v
            elif dest == 2:
                en.y = v
            elif dest == 3:
                dir_w.append((out_base, out_cnt, v))
            elif dest == 4:
                check_encoding(v)
                en.exec_word, en.exec_pending, en.exec_from_host = v, True, False
                delay = 0                                            # isa §3: own delay ignored
                self._stat("exec")
            elif dest == 5:
                next_pc = v & 0xFF
            elif dest == 6:
                en.isr, en.isr_count = v, 0
            elif dest == 7:
                en.osr, en.osr_count = v, 0
            elif dest == 8:
                en.crc = v & _m(crc_w)
            elif dest == 9:
                en.dl = (cyc + 1 + v) & M32                          # R12 arm (v4: from next cycle)
            elif dest == 10:
                en.dl = (old.dl + v) & M32                           # R12 accumulate
            elif dest == 11:
                set_dptr(v)                                          # R36
        elif op == 6:                                                # IRQ
            mode, idx = ins.f(18, 17), ins.f(2, 0)
            if mode == 0:
                irq_set |= 1 << idx
            elif mode == 1:
                irq_clr |= 1 << idx
            elif not old.irq_wait_armed:
                irq_set |= 1 << idx                                  # first issue sets
                en.irq_wait_armed = True
                stall = True
            elif (self.irq_flags >> idx) & 1:
                stall = True
            else:
                en.irq_wait_armed = False
        else:                                                        # SET
            dest, data = ins.f(18, 16), ins.f(15, 0)                 # v4: 16 bits for x/y
            if dest == 0:
                pin_w.append((set_base, set_cnt, data))
            elif dest == 1:
                en.x = data
            elif dest == 2:
                en.y = data
            elif dest == 3:
                dir_w.append((set_base, set_cnt, data))
            else:
                en.stuff_en = data & 3
                if data & 4:
                    en.tx_run = en.rx_run = 0
                    en.stufferr = en.stuffed = False

        # side-set (§4): applied at issue, even when the instruction stalls
        side_n, side_opt = g("execctrl", 23, 21), g("execctrl", 24, 24)
        side = None
        if side_n and (not side_opt or ins.side & 16):
            side = ins.side & _m(side_n)

        if stall:
            # Nothing but side-set, IRQ-wait arming and its first set takes effect.
            # isa §7: the R35 match stamp runs "stalled or not", so it is kept too.
            keep = dict(div_cnt=en.div_cnt, div_acc=en.div_acc, step_pending=en.step_pending,
                        irq_wait_armed=en.irq_wait_armed, mstamp=en.mstamp, mprev=en.mprev)
            for f in fields(Engine):
                if f.name != "cfg":
                    setattr(en, f.name, getattr(old, f.name))
            for k, val in keep.items():
                setattr(en, k, val)
            en.dmem_fresh = False              # a stalled instruction caused no DMEM event
            if host_issue and from_exec:
                en.exec_from_host = False      # disabled engine: one attempt only (isa §3.2)
            en.stalled = True
            cx.irq_set |= irq_set
            self._stat("stall")
        else:
            for base, cnt, val in pin_w:
                en.pin_out = _write_window(en.pin_out, base, cnt, val)
            for base, cnt, val in dir_w:
                en.pin_oe = _write_window(en.pin_oe, base, cnt, val)
            cx.pushes += pushes
            cx.pops += pops
            cx.dmem_writes += dmem_w
            cx.irq_set |= irq_set
            cx.irq_clr |= irq_clr
            cx.rxovf |= rxovf
            en.stalled = False
            en.delay_cnt = delay
            new_exec = op == 5 and ins.f(18, 15) == 4
            if from_exec and not new_exec:
                en.exec_pending = en.exec_from_host = False
            if next_pc is not None:
                en.pc = next_pc
            elif from_exec:
                en.pc = old.pc                                       # §6: no advance
            elif old.pc == g("execctrl", 15, 8):
                en.pc = g("execctrl", 7, 0)
                self._stat("wrap")
            else:
                en.pc = (old.pc + 1) & 0xFF
        if side is not None:
            sb = g("pinctrl", 29, 25)
            if g("execctrl", 25, 25):
                en.pin_oe = _write_window(en.pin_oe, sb, side_n, side)
            else:
                en.pin_out = _write_window(en.pin_out, sb, side_n, side)
            self._stat("sideset")


def _n(v5: int) -> int:
    return v5 if v5 else 32


# ---------------------------------------------------------------- host helpers
ENG_BASE = lambda e: 0x10 + 16 * e          # noqa: E731
DBG_BASE = lambda e: 0x50 + 8 * e           # noqa: E731


class Host:
    """Transaction helper: one host operation per cycle, like the SPI link."""

    def __init__(self, sysm: System):
        self.s = sysm

    def wr(self, addr, value):
        self.s.host_write_reg(addr, value)
        for _ in range(2 if self.s.fast else SLOT):   # engine writes: one turn apart (R2)
            self.s.step()

    def fast_mode(self):
        """Fast mode on, with every engine disabled (R9)."""
        self.wr(0x0A, 2)
        for _ in range(4):
            self.s.step()
        assert self.s.fast

    def rd(self, addr) -> int:
        v = self.s.host_read_reg(addr)
        self.s.step()
        return v

    def load(self, e: int, prog, *, base=None, execctrl=0, shiftctrl=0x0C, pinctrl=0,
             clkdiv=0x0001_0000):
        base = prog.origin if base is None else base
        for i, w in enumerate(prog.words):
            self.s.host_write_imem(base + i, w)
            self.s.step()
        ec = (prog.wrap_bottom | prog.wrap_top << 8 | prog.side_count << 21
              | int(prog.side_opt) << 24 | int(prog.side_pindir) << 25 | execctrl)
        self.wr(ENG_BASE(e) + 1, ec)
        self.wr(ENG_BASE(e) + 2, shiftctrl)
        self.wr(ENG_BASE(e) + 3, pinctrl)
        self.wr(ENG_BASE(e) + 0, clkdiv)
        self.wr(ENG_BASE(e) + 4, prog.origin)

    def own(self, pins: dict):
        """pins: {gpio: engine}."""
        w0 = w1 = 0
        for p, e in pins.items():
            if p < 10:
                w0 |= (e + 1) << (3 * p)
            else:
                w1 |= (e + 1) << (3 * (p - 10))
        self.wr(0x06, w0)
        self.wr(0x07, w1)


# ---------------------------------------------------------------- stimulus
_SAFE_COND = [c for c in JMP_COND]


def rand_word(rng: random.Random, prog_lo=0, prog_hi=31, side_bits=0, allow_pc=False,
              allow_block=True, allow_exec=False, stuff_bias=False) -> int:
    """One legal instruction. Jumps stay in [prog_lo, prog_hi]. WAITs on pins and
    GPIOs carry a timeout, so random programs cannot hang forever (except
    blocking FIFO ops when allow_block). stuff_bias makes 1-bit pin shifts and
    `set stuff, 3` common, so the R23 stuffing paths are exercised."""
    d = rng.choice([0, 0, 0, rng.randrange(32)])
    s = rng.randrange(32) & (0x1F if side_bits else 0)
    if stuff_bias and rng.random() < 0.5:
        r = rng.random()
        if r < 0.1:
            return encode_set("stuff", 3, 0, s)
        if r < 0.2:
            return encode_jmp("stuffed", rng.randint(prog_lo, prog_hi), 0, s)   # v4
        if r < 0.55:
            return encode_out("pins", 1, 0, s)
        return encode_in("pins", 1, 0, s)
    k = rng.randrange(9)
    if k == 0:
        return encode_jmp(rng.choice(_SAFE_COND), rng.randint(prog_lo, prog_hi), d, s)
    if k == 1:
        src = rng.choice(["gpio", "pin", "irq", "deadline", "deadline+", "pattern", "change"])
        if src in ("deadline", "deadline+"):
            return encode_wait(1, src, 0, False, d, s)
        if src in ("pattern", "change"):
            return encode_wait(1, src, 0, True, d, s)
        return encode_wait(rng.randrange(2), src, rng.randrange(8 if src == "irq" else 32),
                           True, d, s)
    if k == 2:
        return encode_in(rng.choice(["pins", "x", "y", "null", "isr", "osr", "time", "delta"]),
                         rng.choice([1, 1, 8, rng.randint(1, 32), 32]), d, s)
    if k == 3:
        dests = ["pins", "x", "y", "null", "pindirs", "isr", "deadline", "deadline+"]
        dests += ["pc"] if allow_pc else []
        dest = rng.choice(dests)
        # deadlines use short widths so random programs do not wait ~2^31 clks
        n = rng.randint(1, 10) if dest.startswith("deadline") else \
            rng.choice([1, 1, 8, rng.randint(1, 32), 32])
        return encode_out(dest, n, d, s)
    if k == 4:
        blk = allow_block and rng.random() < 0.3
        if rng.random() < 0.5:
            q = rng.randrange(3)                                     # none, iffull, ifnotempty (v4)
            return encode_push(q == 1, blk, d, s, ifnotempty=q == 2)
        return encode_pull(rng.random() < 0.5, blk, d, s)
    if k == 5:
        dests = ["pins", "x", "y", "pindirs", "isr", "osr", "crc", "deadline+"]
        dests += (["pc"] if allow_pc else []) + (["exec"] if allow_exec else [])
        return encode_mov(rng.choice(dests), rng.choice(["pins", "x", "y", "null", "status",
                                                         "isr", "osr", "crc", "time", "delta"]),
                          rng.choice(["", "~", "::"]), d, s)
    if k == 6:
        return encode_irq(rng.choice(["set", "clear"]), rng.randrange(8), d, s)
    if k == 7:
        dest = rng.choice(["pins", "x", "y", "pindirs", "stuff"])
        return encode_set(dest, rng.randrange(0x10000 if dest in ("x", "y") else 256), d, s)
    return nop(d, s)


def rand_engine_cfg(rng: random.Random, prog_lo: int, prog_hi: int) -> dict:
    """Legal engine configuration (docs/regmap.md). CRC limited to n <= 8 by
    leaving CRC off; crc programs come from DIRECTED and the CRC generator."""
    side_opt = rng.random() < 0.5
    side_n = rng.randint(0, 4 if side_opt else 5)
    lo = rng.randint(prog_lo, prog_hi)
    hi = rng.randint(lo, prog_hi)
    return dict(
        clkdiv=rng.choice([1 << 16, 1 << 16, (rng.randint(1, 5) << 16) | (rng.randrange(256) << 8)]),
        execctrl=lo | hi << 8 | rng.randrange(32) << 16 | side_n << 21 | int(side_opt) << 24
        | rng.randrange(2) << 25 | rng.randrange(2) << 26 | rng.randrange(16) << 27,
        shiftctrl=rng.randrange(16) | rng.randint(0, 32) << 4 | rng.randint(0, 32) << 10,
        pinctrl=rng.randrange(32) | rng.randint(0, 32) << 5 | rng.randrange(32) << 11
        | rng.randint(0, 8) << 16 | rng.randrange(32) << 20 | rng.randrange(32) << 25,
        stuffctrl=(lambda ones: rng.randint(1 if ones else 2, 8) | ones << 4)(rng.randrange(2)),
        patmask=rng.getrandbits(19), patval=rng.getrandbits(19))


def boundary_engine_cfgs() -> list[dict]:
    """Configs at every threshold edge: thresholds 1/32, max pin counts,
    wrap top=bottom, max side-set, stuff N 1/8, slowest-practical divider."""
    return [
        dict(shiftctrl=0x0F | 1 << 4 | 1 << 10, note="autopush/pull threshold 1"),
        dict(shiftctrl=0x0F | 32 << 4 | 32 << 10, note="threshold 32"),
        dict(shiftctrl=0x03, note="left shifts, threshold 0 means 32"),
        dict(pinctrl=31 | 32 << 5 | 31 << 11 | 8 << 16 | 31 << 20 | 31 << 25, note="windows wrap at 31"),
        dict(execctrl=5 << 21, note="side-set 5 bits mandatory"),
        dict(execctrl=4 << 21 | 1 << 24, note="side-set 4 bits optional"),
        dict(stuffctrl=2, note="stuff N=2 identical (smallest legal)"),
        dict(stuffctrl=1 | 16, note="stuff N=1 ones"), dict(stuffctrl=8 | 16, note="stuff N=8 ones"),
        dict(clkdiv=0xFFFF_FF00, note="max divider 65535+255/256"),
        dict(clkdiv=0x0001_FF00, note="1+255/256: alternating 1/2 clk slots"),
    ]


def rand_bits(rng: random.Random, n: int, p_one: float | None = None) -> list[int]:
    p = rng.random() if p_one is None else p_one
    return [int(rng.random() < p) for _ in range(n)]


PROGRAMS = Path(__file__).resolve().parents[1] / "programs"


def record_replay(changes, n_pins=2, tail=300, out_base=2):
    """R37 harness: drive `changes` [(cycle_offset, value), ...] onto GPIO0..n-1,
    record them with record.asm on engine 0 (both DMEM banks), then replay with
    replay.asm on engine 1 onto GPIO out_base.. . Returns (input edges, output
    edges) as [(cycle, value)]."""
    mask = (1 << n_pins) - 1
    s = System()
    h = Host(s)
    h.wr(0x0B, 0b0000)                                  # both DMEM banks -> engine 0
    rec = assemble((PROGRAMS / "record.asm").read_text())
    h.load(0, rec, shiftctrl=1 | 19 << 4 | 1 << 18)     # AUTOPUSH, IN left, thresh 19, DMEM_PUSH
    h.wr(ENG_BASE(0) + 10, mask)                        # PATMASK
    h.wr(ENG_BASE(0) + 13, 1)                           # DPTR: word 0 is the header
    h.wr(0x00, 1)
    for _ in range(10):                                 # let the prologue run
        s.step()
    t0, level, in_edges = s.cycle, 0, []
    todo = sorted(changes)
    end = t0 + (todo[-1][0] if todo else 0) + tail
    while s.cycle < end:
        while todo and s.cycle - t0 == todo[0][0]:
            level = todo.pop(0)[1] & mask
            in_edges.append((s.cycle, level))
        s.step(uio_in=level)
    h.wr(0x00, 0)
    words = h.rd(ENG_BASE(0) + 13) - 1
    assert words >= 2 and words % 2 == 0, "R37: recording must hold whole changes"
    s.host_write_dmem(0, words // 2 - 1)                # header: change count - 1
    s.step()
    h.wr(0x0B, 0b0101)                                  # both banks -> engine 1
    rp = assemble((PROGRAMS / "replay.asm").read_text(), origin=64)
    h.load(1, rp, shiftctrl=1 << 1 | 1 << 3 | 19 << 10 | 1 << 19,   # AUTOPULL, OUT right,
           pinctrl=out_base | n_pins << 5)                           # thresh 19, DMEM_PULL
    h.own({out_base + i: 1 for i in range(n_pins)})
    h.wr(ENG_BASE(1) + 13, 0)
    h.wr(0x00, 2)
    out_edges, prev = [], 0
    stop = s.cycle + (end - t0) + 100
    while s.cycle < stop:
        o = s.step()
        v = (o["uio_out"] >> out_base) & mask
        if v != prev:
            out_edges.append((s.cycle, v))
            prev = v
    return in_edges, out_edges


def replay_error(in_edges, out_edges):
    """(same value sequence?, max |offset error| in clks) for P14/R37."""
    if [v for _, v in in_edges] != [v for _, v in out_edges]:
        return False, None
    offs = [o - i for (i, _), (o, _) in zip(in_edges, out_edges)]
    return True, (max(offs) - min(offs)) if offs else 0


R37_K = 4 * SLOT_CLKS       # closest legal spacing: replay's 4-instruction loop


def rand_trace(rng: random.Random, n_changes: int, n_pins=2, k=R37_K, max_gap=3000):
    """Legal R37 stimulus: changes >= k clks apart, each a different value."""
    t, v, out = 0, 0, []
    for _ in range(n_changes):
        t += rng.choice([k, k + 1, rng.randint(k, 60), rng.randint(k, max_gap)])
        nv = v
        while nv == v:
            nv = rng.randrange(1 << n_pins)
        out.append((t, nv))
        v = nv
    return out


# ---------------------------------------------------------------- directed examples
def _sys_with(prog_text: str, e=0, **kw):
    s = System()
    h = Host(s)
    p = assemble(prog_text)
    h.load(e, p, **kw)
    return s, h, p


def ex_r8_jmp():
    """R8: X=3, `jmp x-- 0`-style loop taken 3 times, falls through, X=0xFFFFFFFF."""
    s, h, _ = _sys_with("set x, 3\nloop: jmp x--, loop\nend: jmp end")
    h.wr(0x00, 1)
    for _ in range(10 * SLOT_CLKS):
        s.step()
    return s.eng[0].x, s.eng[0].pc


def ex_r9_clkdiv():
    """R9: CLKDIV 434+7/256 -> 10 slot intervals span 4340 clks: each slot falls on
    the engine's first turn at or after its due clk, so the error never adds up."""
    s, h, _ = _sys_with("loop: jmp loop", clkdiv=434 << 16 | 7 << 8)
    h.wr(0x00, 1 | 1 << 8)
    slots = []
    for c in range(5000):
        before = s.eng[0].div_cnt
        s.step()
        if s.eng[0].div_cnt > before:             # reloaded: a slot in this cycle
            slots.append(c)
    return slots[10] - slots[0]


def ex_r10_loop():
    """R10: external loopback uio[0]->uio[1]; `set pins,1` then `wait 1 pin 0`
    (IN_BASE=1) releases exactly 4 clks after the set issues (3 clks through the
    pads and synchronizer, then the engine's next turn)."""
    s, h, _ = _sys_with("set pindirs, 1\nset pins, 1\nwait 1 pin 0\nend: jmp end",
                        pinctrl=1 << 16 | 1 << 20)
    h.own({0: 0})
    h.wr(0x00, 1)
    out = s.outputs()
    set_cycle = release = None
    for c in range(40):
        pc = s.eng[0].pc
        loop = (out["uio_out"] & 1) << 1
        out = s.step(uio_in=loop)
        if pc == 1 and s.eng[0].pc == 2:
            set_cycle = c
        if pc == 2 and s.eng[0].pc == 3:
            release = c
            break
    return release - set_cycle


def ex_r12_timer():
    """R12: out deadline (500) ; wait deadline ; set pins,1 -> pin rises 509 clks after
    OUT (505 in fast mode): D = CYCLE + 1 + 500, the wait releases on the first turn
    at or after D, the set issues one turn later and the pin follows 1 clk after."""
    s, h, _ = _sys_with("pull\nout deadline, 32\nwait 1 deadline\nset pins, 1\nend: jmp end",
                        pinctrl=8 << 11 | 1 << 16)
    h.own({8: 0})
    s.host_tx_push(0, 500)
    s.step()
    h.wr(0x00, 1)
    out_cycle = rise = None
    for c in range(700):
        pc = s.eng[0].pc
        o = s.step()
        if pc == 1 and s.eng[0].pc == 2:
            out_cycle = c
        if o["uo_out"] & 4 and rise is None:
            rise = c + 1          # pins show this value during the next cycle
            break
    return rise - out_cycle


def ex_r13_crc_engine():
    """R13: engine OUTs "123456789" LSB first through CRC-32 -> ~CRC = 0xCBF43926."""
    data = b"123456789"
    s, h, _ = _sys_with("loop: pull\nout null, 8\njmp loop", shiftctrl=0x0C)
    h.wr(ENG_BASE(0) + 6, 31 | 0 << 5 | 2 << 6)
    h.wr(ENG_BASE(0) + 7, 0xEDB88320)
    h.wr(ENG_BASE(0) + 8, 0xFFFFFFFF)
    h.wr(0x00, 1)
    for b in data:
        while s.tx[0].full:
            s.step()
        s.host_tx_push(0, b)
        s.step()
    for _ in range(40 * SLOT_CLKS):
        s.step()
    return s.eng[0].crc ^ 0xFFFFFFFF


def ex_r23_stuff_engine():
    """R23: N=5 identical, data 0,0,0,0,0,0 -> line 0,0,0,0,0,1,0 on GPIO8."""
    s, h, _ = _sys_with("set stuff, 5\nloop: out pins, 1\njmp loop", pinctrl=8 | 1 << 5,
                        shiftctrl=0x0C)
    h.own({8: 0})
    s.host_tx_push(0, 0)
    s.step()
    h.wr(0x00, 1)
    line = []
    for c in range(40 * SLOT_CLKS):
        pc = s.eng[0].pc
        o = s.step()
        if pc == 1 and s.eng[0].pc == 2:       # sample right after each OUT
            line.append((o["uo_out"] >> 2) & 1)
        if len(line) == 7:
            break
    return line


def ex_r24_timeout():
    """R24: `out deadline,32` (5000), then `wait pattern, timeout` with no match ->
    releases on the first turn at or after D = CYCLE + 1 + 5000, which is 5004 clks
    after the OUT (5002 in fast mode), with TIMEOUT=1."""
    s, h, _ = _sys_with("pull\nout deadline, 32\nwait 1 pattern, timeout\nend: jmp end")
    h.wr(ENG_BASE(0) + 10, 0b11)
    h.wr(ENG_BASE(0) + 11, 0b10)
    s.host_tx_push(0, 5000)
    s.step()
    h.wr(0x00, 1)
    out_c = done = None
    for c in range(6000):
        pc = s.eng[0].pc
        s.step()
        if pc == 1 and s.eng[0].pc == 2:
            out_c = c
        if pc == 2 and s.eng[0].pc == 3:
            done = c
            break
    return done - out_c, s.eng[0].timeout


def ex_r12_period():
    """R12: PERIOD 434+7/256 -> 1000 consecutive `wait deadline+` releases span
    434 027 clks to within one turn (drift-free 115 200-baud timing)."""
    s, h, _ = _sys_with("mov deadline, null\nloop: wait 1 deadline+\njmp loop")
    h.wr(ENG_BASE(0) + 12, 434 << 8 | 7)
    h.wr(0x00, 1)
    rel = []
    while len(rel) < 1001:
        pc = s.eng[0].pc
        s.step()
        if pc == 1 and s.eng[0].pc == 2:
            rel.append(s.cycle - 1)
    # v4: `mov deadline, null` arms D := CYCLE + 1, so even the first release
    # lands on its deadline and the span counts from rel[0].
    return rel[1000] - rel[0]


def ex_r35_delta():
    """R35: GPIO3 toggles at pad cycles 1000 and 1450; `wait change ; in delta,32 ;
    push` (PATMASK bit 3) pushes two deltas, the second 450 to within one turn (448;
    450 in fast mode). `since` is exact: see ex_r35_since."""
    s, h, _ = _sys_with("loop: wait 1 change\nin delta, 32\npush\njmp loop")
    h.wr(ENG_BASE(0) + 10, 1 << 3)
    h.wr(0x00, 1)
    t0 = s.cycle
    level = 0
    while s.cycle < t0 + 1600:
        if s.cycle - t0 in (1000, 1450):
            level ^= 1
        s.step(uio_in=level << 3)
    return [w for w in s.rx[0].q][1]


def ex_r35_since():
    """R35: PATMASK/PATVAL select GPIO3 = 1. GPIO3 rises at pad cycle 1000; the
    engine reads `mov x, since` 40 clks after it noticed, and CYCLE - X still
    dates the edge exactly: 1000 + 2 (synchronizer)."""
    s, h, _ = _sys_with("w: jmp pin, d\n jmp w\nd: nop [31]\n nop [8]\n mov x, since\n mov y, time\n"
                        "e: jmp e", execctrl=3 << 16)
    h.wr(ENG_BASE(0) + 10, 1 << 3)
    h.wr(ENG_BASE(0) + 11, 1 << 3)
    h.wr(0x00, 1)
    t0 = s.cycle
    while s.cycle < t0 + 1200:
        s.step(uio_in=(1 << 3) if s.cycle - t0 >= 1000 else 0)
    e = s.eng[0]
    return (e.y - SLOT_CLKS - e.x) - t0  # edge cycle; `mov y, time` runs 1 turn after `mov x, since`


def ex_r36_dmem():
    """R36: host writes 0x1234 to DMEM[5]; engine 0 (DPTR=5, DMEM_PULL) runs
    `pull` -> OSR = 0x1234, DPTR = 6."""
    s, h, _ = _sys_with("pull\nend: jmp end", shiftctrl=0x0C | 1 << 19)
    s.host_write_dmem(5, 0x1234)
    s.step()
    h.wr(ENG_BASE(0) + 13, 5)
    h.wr(0x00, 1)
    for _ in range(5):
        s.step()
    return s.eng[0].osr, h.rd(ENG_BASE(0) + 13)


def ex_r4_fifo():
    """R4: 5 pushes to an idle engine -> level 4, TXOVF set, order preserved."""
    s = System()
    h = Host(s)
    for w in range(5):
        s.host_tx_push(0, 0x100 + w)
        s.step()
    lvl = h.rd(0x02) & 0xF
    ovf = h.rd(0x01) & 1
    return lvl, ovf, list(s.tx[0].q)


def ex_r25_chain():
    """R25: engine 0 pushes 3 words that land in engine 1's TX FIFO."""
    s, h, _ = _sys_with("set x, 7\nmov isr, x\npush\nset x, 8\nmov isr, x\npush\n"
                        "set x, 9\nmov isr, x\npush\nend: jmp end")
    h.wr(0x09, 1)
    h.wr(0x00, 1)
    for _ in range(20 * SLOT_CLKS):
        s.step()
    return list(s.tx[1].q), s.rx[0].level


def ex_r26_step():
    """R26: `set x,5 ; jmp 0`, step once -> X=5, PC=1."""
    s, h, _ = _sys_with("set x, 5\njmp 0")
    h.wr(0x00, 1 << 12)
    for _ in range(SLOT_CLKS):
        s.step()
    return h.rd(DBG_BASE(0)), h.rd(ENG_BASE(0) + 4)


def ex_r27_wired_and():
    """R27: loopback; engine 0 drives GPIO0 low (oe=1), engine 1 releases ->
    every engine reads 0; with both released it reads 1."""
    s = System()
    h = Host(s)
    h.wr(0x0A, 1)
    p0 = assemble("set pindirs, 1\nset pins, 0\nend: jmp end")
    h.load(0, p0, pinctrl=1 << 16)
    for _ in range(5):
        s.step()
    released = (s.sync2 & 1)
    h.wr(0x00, 1)
    for _ in range(6):
        s.step()
    return released, s.sync2 & 1


def ex_r1_reset():
    """R1: after reset CTRL reads 0, uio_oe = 0, IMEM_MAP identity."""
    s = System()
    o = s.step()
    return s.host_read_reg(0x00), o["uio_oe"], s.host_read_reg(0x08)


def ex_r6_irq():
    """R6: `irq set 3` with IRQ_MASK=0x08 -> HOST_IRQ high within 2 cycles of
    the IRQ instruction, low within 2 cycles of the host W1C."""
    s, h, _ = _sys_with("irq set 3\nend: jmp end")
    h.wr(0x03, 0x08 << 8)
    h.wr(0x00, 1)
    while not s._due(0, s.cycle):                # to the clk the IRQ instruction commits in
        s.step()
    rise = None
    for c in range(1, 5):
        if s.step()["uo_out"] & 2:
            rise = c
            break
    s.host_write_reg(0x03, 0x08 << 8 | 0x08)
    s.step()
    fall = None
    for c in range(1, 5):
        if not s.step()["uo_out"] & 2:
            fall = c
            break
    return rise, fall


def ex_r3_banks():
    """R3: engine 0 owns banks 0-1 and runs a 100-word program across addr 64."""
    s = System()
    h = Host(s)
    h.wr(0x08, 0b11100000)              # banks 0,1 -> engine 0; 2 -> 2; 3 -> 3
    p = assemble("set x, 0\n" + "nop\n" * 98 + "end: jmp end")
    assert len(p.words) == 100
    h.load(0, p)
    h.wr(0x00, 1)
    for _ in range(120 * SLOT_CLKS):
        s.step()
    return s.eng[0].pc


def ex_r8_exec():
    """R8 MOV EXEC and R14 INSTR: `mov exec, osr` runs `set y, 9` from data;
    a host INSTR write of `set x, 6` on the disabled engine runs once."""
    s, h, _ = _sys_with("pull\nmov exec, osr\nend: jmp end")
    s.host_tx_push(0, encode_set("y", 9))
    s.step()
    h.wr(0x00, 1)
    for _ in range(8 * SLOT_CLKS):
        s.step()
    y, pc = s.eng[0].y, s.eng[0].pc
    h.wr(0x00, 0)
    h.wr(ENG_BASE(0) + 5, encode_set("x", 6))
    s.step()
    return y, pc, s.eng[0].x, s.eng[0].exec_pending


def ex_r37_record_replay():
    """R37: a trace with the closest legal spacing (K = 16 clks, 8 in fast mode), a
    20 000-clk gap, and both pins changing together replays with every edge at recorded
    time + a constant offset, to within one turn."""
    k = R37_K
    trace = [(10, 1), (10 + k, 3), (10 + 2 * k, 2), (60 + 2 * k, 0), (20060, 1), (20060 + k, 0)]
    same, err = replay_error(*record_replay(trace))
    return same, err < SLOT_CLKS


def _by_mode(normal, fast):
    """Expected value in normal mode and in fast mode (R9)."""
    return fast if FAST_RV else normal


# (callable, expected result, why)
DIRECTED = [
    (ex_r1_reset, (0, 0, 0xE4), "R1 reset values"),
    (ex_r3_banks, 99, "R3 program crosses bank boundary at 64"),
    (ex_r4_fifo, (4, 1, [0x100, 0x101, 0x102, 0x103]), "R4 FIFO overflow example"),
    (ex_r6_irq, (2, 1), "R6 HOST_IRQ: 1 clk after the flag changes"),
    (ex_r8_jmp, (0xFFFFFFFF, 2), "R8 jmp x-- example"),
    (ex_r8_exec, (9, 2, 6, False), "R8 MOV EXEC and R14 INSTR"),
    (ex_r9_clkdiv, 4340, "R9 115200-baud divider example"),
    (ex_r10_loop, 4, "R10 loopback example: 4 clks"),
    (ex_r12_timer, _by_mode(509, 505), "R12 deadline example: 509 clks"),
    (ex_r12_period, _by_mode(434024, 434026), "R12 drift-free PERIOD: 1000 periods = 434 027 clks"),
    (ex_r35_delta, _by_mode(448, 450), "R35 delta timestamp example"),
    (ex_r35_since, 1002, "R35 pattern-match stamp dates an edge seen while busy"),
    (ex_r36_dmem, (0x1234, 6), "R36 DMEM pull example"),
    (ex_r37_record_replay, (True, True), "R37 record and replay, exact to one turn"),
    (ex_r13_crc_engine, 0xCBF43926, "R13 CRC-32 check value through an engine"),
    (ex_r23_stuff_engine, [0, 0, 0, 0, 0, 1, 0], "R23 stuffing example on a pin"),
    (ex_r24_timeout, (_by_mode(5004, 5002), True), "R24 timeout example"),
    (ex_r25_chain, ([7, 8, 9], 0), "R25 chaining"),
    (ex_r26_step, (5, 1), "R26 STEP example"),
    (ex_r27_wired_and, (1, 0), "R27 wired-AND loopback"),
]


if __name__ == "__main__":
    for fn, want, why in DIRECTED:
        got = fn()
        print(f"{'PASS' if got == want else 'FAIL'}  {why}: got {got!r}, want {want!r}")
