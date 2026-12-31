"""Reference CAN nodes, transceiver/bus model and a LIN peer (R32 test bench).

Written from ISO 11898-1 (classical CAN) and LIN 2.x, independently of the
firmware in can_node/ and lin/. Nothing here reads the firmware.

Bus model: each node (and the chip) has a transceiver with a TXD->bus delay
and a bus->RXD delay; their sum is the loop delay (R32: 100-250 ns). The bus is
the wired-AND of every transceiver's delayed TXD (dominant 0 wins). Each
reference node runs its own bit clock with a configurable offset (R32: +-0.5 %),
in time quanta, with hard sync, resynchronization limited by SJW, bit stuffing,
CRC-15, arbitration, ACK, error flags and automatic retransmission.
"""
from __future__ import annotations

import math
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CLK_HZ = 50_000_000


# ---------------------------------------------------------------- frame bits
def crc15(bits) -> int:
    crc = 0
    for b in bits:
        top = (crc >> 14) & 1
        crc = (crc << 1) & 0x7FFF
        if top ^ b:
            crc ^= 0x4599
    return crc


def _bits(v: int, n: int) -> list[int]:
    return [(v >> (n - 1 - i)) & 1 for i in range(n)]


@dataclass(frozen=True)
class Frame:
    id: int
    data: bytes = b""
    ext: bool = False
    rtr: bool = False
    dlc: int | None = None

    @property
    def length(self) -> int:
        return len(self.data) if self.dlc is None else self.dlc

    def bits_to_data(self) -> list[int]:
        """SOF..end of data, unstuffed."""
        dlc = self.length
        if self.ext:
            b = [0] + _bits(self.id >> 18, 11) + [1, 1] + _bits(self.id & 0x3FFFF, 18)
            b += [int(self.rtr), 0, 0]
        else:
            b = [0] + _bits(self.id, 11) + [int(self.rtr), 0, 0]
        b += _bits(dlc, 4)
        if not self.rtr:
            for byte in self.data[:8]:
                b += _bits(byte, 8)
        return b

    def bits_to_crc(self) -> list[int]:
        b = self.bits_to_data()
        return b + _bits(crc15(b), 15)


def stuff(bits, n=5):
    out, run, last = [], 0, None
    for b in bits:
        out.append(b)
        run = run + 1 if b == last else 1
        last = b
        if run == n:
            out.append(1 - b)
            last, run = 1 - b, 1
    return out


def parse(bits) -> dict | None:
    """Unstuffed bits from SOF: the frame's fields once enough bits are known.
    Returns None until the length through the CRC is known."""
    if len(bits) < 19:
        return None
    ide = bits[13]
    if ide:
        if len(bits) < 39:
            return None
        rtr, dlc_at = bits[32], 35
        ident = int("".join(map(str, bits[1:12] + bits[14:32])), 2)
    else:
        rtr, dlc_at = bits[12], 15
        ident = int("".join(map(str, bits[1:12])), 2)
    dlc = int("".join(map(str, bits[dlc_at:dlc_at + 4])), 2)
    nbytes = 0 if rtr else min(dlc, 8)
    data_at = dlc_at + 4
    return dict(id=ident, ext=bool(ide), rtr=bool(rtr), dlc=dlc, data_at=data_at,
                nbytes=nbytes, crc_at=data_at + 8 * nbytes,
                total=data_at + 8 * nbytes + 15, arb_end=32 if ide else 12)


# ---------------------------------------------------------------- reference node
class CanNode:
    """ISO 11898-1 classical CAN controller, one clk step at a time.

    step(rx) takes this node's RXD level for the clk and returns its TXD level.
    """

    def __init__(self, name, bitrate, offset=0.0, sp=0.75, sjw=2, ntq=16,
                 tx=(), start=0, ack=True, inject=None):
        self.name = name
        self.tq = CLK_HZ / bitrate * (1 + offset) / ntq    # clks per time quantum
        self.ntq, self.sjw = ntq, sjw
        self.sp = round(sp * ntq)                          # tq from bit start to sample
        self.queue = list(tx)
        self.start = start
        self.ack_enabled = ack
        self.inject = inject   # None, "crc", "stuff" or "delim": send one bad frame
        self.received: list[Frame] = []
        self.sent: list[Frame] = []
        self.errors: list[str] = []
        self.lost: list[Frame] = []
        self.acked: list[bool] = []
        self.pos = 0.0
        self.sp_at, self.end = float(self.sp), float(ntq)
        self.sampled = self.resynced = False
        self.prev_rx = 1
        self.last_sample = 1
        self.txbit = 1
        self.clk = 0
        self.state, self.count = "integrate", 0
        self.reset_frame()

    def reset_frame(self):
        self.tx_seq: list[int] | None = None
        self.tx_i = 0
        self.rx_bits: list[int] = []
        self.run, self.run_last = 0, None
        self.info = None
        self.tail = 0          # bits after the CRC
        self.crc_ok = False
        self.send_ack = False
        self.pending_stuff = False

    # ---------------------------------------------------------- bit timing
    def step(self, rx: int) -> int:
        self.clk += 1
        if self.clk < self.start:
            self.prev_rx = rx
            return 1
        fall = self.prev_rx == 1 and rx == 0
        self.prev_rx = rx
        if fall:
            self.edge()
        self.pos += 1.0 / self.tq
        if not self.sampled and self.pos >= self.sp_at:
            self.sampled = True
            self.on_sample(rx)
        if self.pos >= self.end:
            self.pos -= self.end
            self.new_bit()
        return self.txbit

    def edge(self):
        if self.state in ("idle", "intermission3"):
            self.hard_sync()
            return
        if self.state not in ("frame", "tail") or self.resynced or self.last_sample == 0:
            return
        if self.pos < self.sp_at:                              # late edge: lengthen seg 1
            if self.txbit == 0:
                return                                        # own dominant bit
            e = math.floor(self.pos)
            if e <= 0:
                return
            adj = min(e, self.sjw)
            self.sp_at += adj
            self.end += adj
        else:                                                 # early edge: shorten seg 2
            e = math.ceil(self.end - self.pos)
            if e <= self.sjw:
                self.pos = 0.0
                self.new_bit()
            else:
                self.end -= self.sjw
        self.resynced = True

    def hard_sync(self):
        self.pos = 0.0
        self.state = "frame"
        self.reset_frame()
        if self.queue:                                         # join as a transmitter
            self.begin_tx()
        self.new_bit(advance=False, sof=True)

    def new_bit(self, advance=True, sof=False):
        self.sp_at, self.end = float(self.sp), float(self.ntq)
        self.sampled = self.resynced = False
        self.txbit = self.next_tx()

    # ---------------------------------------------------------- frame layer
    def begin_tx(self):
        f = self.queue[0]
        bits = f.bits_to_crc()
        if self.inject == "crc":
            bits[-1] ^= 1                                    # wrong CRC
        seq = stuff(bits)
        if self.inject == "stuff":                           # 6 equal bits
            i = next(k for k in range(5, len(seq)) if seq[k - 5:k] in ([0] * 5, [1] * 5))
            seq[i] = seq[i - 1]
        self.tx_seq = seq + [0 if self.inject == "delim" else 1, 1, 1] + [1] * 7
        self.tx_i = 0
        self.tx_frame = f

    def next_tx(self) -> int:
        st = self.state
        if st == "idle" and self.queue:
            self.state = "frame"
            self.reset_frame()
            self.begin_tx()
        if st == "errflag":
            return 0 if self.count < 6 else 1
        if self.state == "frame" or self.state == "tail":
            if self.tx_seq is not None and self.tx_i < len(self.tx_seq):
                b = self.tx_seq[self.tx_i]
                self.tx_i += 1
                return b
            if self.state == "tail" and self.tail == 1 and self.send_ack:
                return 0                                       # ACK slot
        return 1

    def error(self, kind):
        self.errors.append(kind)
        if self.inject and self.tx_seq is not None:          # a deliberately bad frame:
            self.queue.pop(0)                                # do not retransmit it
            self.inject = None
        self.state, self.count = "errflag", 0
        self.tx_seq = None

    def on_sample(self, b: int):
        sent = self.txbit
        self.last_sample = b
        st = self.state
        if st == "integrate":
            self.count = self.count + 1 if b else 0
            if self.count >= 11:
                self.state = "idle"
            return
        if st == "errflag":
            self.count += 1
            if self.count >= 6:
                self.state, self.count = "integrate", 0
            return
        if st.startswith("intermission"):
            n = int(st[-1])
            self.state = "idle" if n == 3 else f"intermission{n + 1}"
            return
        if st == "idle":
            return
        transmitting = self.tx_seq is not None
        if st == "frame":
            # bit monitoring (arbitration, bit error), on stuff bits too
            if transmitting and sent != b:
                idx = len(self.rx_bits)
                arb_end = 32 if (len(self.rx_bits) > 13 and self.rx_bits[13]) else 12
                if sent == 1 and b == 0 and 1 <= idx <= arb_end:
                    self.lost.append(self.tx_frame)
                    self.tx_seq = None                       # back off as receiver
                    transmitting = False
                else:
                    return self.error("bit")
            # destuff
            if self.run == 5:
                if b == self.run_last:
                    return self.error("stuff")
                self.run, self.run_last = 1, b
                return
            self.run = self.run + 1 if b == self.run_last else 1
            self.run_last = b
            self.rx_bits.append(b)
            self.info = self.info or parse(self.rx_bits)
            if self.info and len(self.rx_bits) == self.info["total"]:
                self.crc_ok = crc15(self.rx_bits) == 0
                self.state, self.tail = "tail", 0
                self.pending_stuff = self.run == 5             # stuff bit after the CRC
                self.send_ack = self.crc_ok and not transmitting and self.ack_enabled
            return
        if st == "tail":
            if self.pending_stuff:
                self.pending_stuff = False
                if transmitting and sent != b:
                    return self.error("bit")
                if b == self.run_last:
                    return self.error("stuff")
                return
            self.tail += 1
            t = self.tail
            if transmitting and t != 2 and sent != b:
                return self.error("bit")
            if t == 1 and b == 0:
                return self.error("form-crc-delim")
            if t == 2:
                if transmitting:
                    self.acked.append(b == 0)
                    if b:
                        return self.error("ack")
            if t == 3:
                if b == 0:
                    return self.error("form-ack-delim")
                if not self.crc_ok:
                    return self.error("crc")
            if t >= 4 and b == 0:
                if t == 10 and not transmitting:                 # last EOF bit: overload, ignore
                    pass
                else:
                    return self.error("form-eof")
            if t == 10:
                i = self.info
                f = Frame(i["id"], bytes(int("".join(map(str, self.rx_bits[i["data_at"] + 8 * k:
                                                                       i["data_at"] + 8 * k + 8])), 2)
                                         for k in range(i["nbytes"])),
                          ext=i["ext"], rtr=i["rtr"], dlc=i["dlc"])
                if transmitting:
                    self.sent.append(self.queue.pop(0))
                else:
                    self.received.append(f)
                self.state = "intermission1"
                self.reset_frame()


# ---------------------------------------------------------------- transceiver
class Delay:
    """A line delayed by d clks (initial level 1)."""

    def __init__(self, d: int):
        self.buf = [1] * max(d, 0)

    def __call__(self, v: int) -> int:
        if not self.buf:
            return v
        self.buf.append(v)
        return self.buf.pop(0)


# ---------------------------------------------------------------- chip bench
SP_LAT = 8                    # bit.asm samples 4-8 clks after its deadline
SHORT_T2 = 30                 # segment 2 shorter than this uses bit.asm's t2s path
POST_SP = 14                  # clks from the sample to the tseg2 edge check (bit.asm)
NTQ_CHIP = 10                 # chip time quanta per bit (tq = 5/10/20/40 clks)
FLAG = dict(GO=0, ACK=1, ERR=2, TXP=3, OWN=4, LOST=5, SERR=6, FRM=7)


def chip_timing(bitrate, sp=0.75, sjw=2):
    """Bit-timing constants for can_node/bit.asm (clks)."""
    T = CLK_HZ // bitrate
    tq = T // NTQ_CHIP
    wsp = round(sp * T) - (4 if T < 100 and sp < 0.7 else SP_LAT)
    ws = sjw * tq
    wb = min(ws, T - wsp)
    if T - wsp - wb < POST_SP:          # bit.asm reaches t2 ~POST_SP clks after the
        wb = T - wsp                     # sample: a shorter phase A cannot be timed
    # Edges are dated by the R35 match stamp, so no latency constants. ISA v4
    # anchors (`mov deadline, ~since|null|~null`) land 1 clk later than v3:
    # X is 1 shorter so an anchored sample point is where it was, and the
    # sample -> next-bit constants are 1 longer so each bit stays T clks.
    d = dict(WS=ws, WSP=wsp - 1, WSX=wsp - ws - 1, WB=wb + 1, WA=T - wsp - wb, WT2=T - wsp + 1)
    assert ws <= wsp and all(0 <= v <= 0xFFFF for v in d.values()), d
    return T, wsp - ws - 1, d


def tx_words(frame: Frame) -> list[int]:
    """Host TX format for bit.asm: `out null, p` (or nop), then the padded frame."""
    from asm.asm import encode_out, nop
    bits = frame.bits_to_data()
    p = (-len(bits)) % 32
    s = [0] * p + bits
    words = [sum(s[32 * i + j] << j for j in range(32)) for i in range(len(s) // 32)]
    return [encode_out("null", p) if p else nop()] + words


def decode_report(words):
    """Split engine 1's RX words into frames: (fields..., status code)."""
    out, cur = [], []
    for w in words:
        if w >> 31:
            out.append((cur, (~w) & 0xFF))
            cur = []
        else:
            cur.append(w)
    frames = []
    for ws, code in out:
        r = dict(code=code, words=ws)
        if code == 0 and ws:
            h = ws[0]
            if (h & 1) == 0 and h < (1 << 15):           # std: SOF ID RTR IDE r0
                r.update(ext=False, id=(h >> 3) & 0x7FF, rtr=bool((h >> 2) & 1))
                rest = ws[1:]
            else:                                           # ext: [SOF ID SRR IDE] [ID18 RTR r1 r0]
                h2 = ws[1]
                r.update(ext=True, id=((h >> 2) & 0x7FF) << 18 | (h2 >> 3), rtr=bool((h2 >> 2) & 1))
                rest = ws[2:]
            dlc = rest[0]
            n = 0 if r["rtr"] else min(dlc, 8)
            r.update(dlc=dlc, data=bytes(rest[1:1 + n]), tail=rest[1 + n])
            r["acked"] = ((r["tail"] >> 8) & 1) == 0           # tail: CRC15 delim ACK ackdelim EOF7
        frames.append(r)
    return frames


class CanBench:
    """The chip (engines 0 and 1, 4 IMEM banks) plus reference nodes on one bus.

    loop delays in clks: chip = (tx, rx); nodes carry their own (tx, rx)."""
    FAST = True                       # False: normal mode, for limits.py only

    def __init__(self, bitrate, nodes=(), sp=0.75, sjw=2, chip_delay=(3, 3),
                 node_delay=(3, 3), fw_bit=None, fw_frame=None, chip=True):
        from asm.asm import assemble
        from iss.iss import ENG_BASE, Host, System
        here = Path(__file__).resolve().parent / "can_node"
        self.nodes = list(nodes)
        self.chip = chip
        self.s = s = System()
        self.h = h = Host(s)
        if self.FAST:
            h.fast_mode()                               # CAN owns all of IMEM: engines 2, 3 idle
        T, xconst, defs = chip_timing(bitrate, sp, sjw)
        self.T = T
        src0 = fw_bit or (here / "bit.asm").read_text()
        first = assemble(src0, defines=dict(defs, T2E=0))       # labels, then the real pass
        defs["T2E"] = first.labels["t2s" if defs["WT2"] - 1 < SHORT_T2 else "t2e" if defs["WA"] else "t2r"]
        self.p0 = assemble(src0, defines=defs)
        self.p1 = assemble(fw_frame or (here / "frame.asm").read_text(), origin=128)
        h.wr(0x08, 0b01_01_00_00)                      # banks 0,1 -> E0; 2,3 -> E1
        h.load(0, self.p0, execctrl=1 << 16 | 1 << 27,  # JMP_PIN = RXD, STATUS = TX level < 1
               shiftctrl=1 | 1 << 3 | 1 << 4 | 32 << 10 | 1 << 16,
               pinctrl=0 | 1 << 5 | 0 << 11 | 1 << 16 | 1 << 20)
        h.load(1, self.p1, shiftctrl=1 << 3 | 32 << 4 | 32 << 10)
        for e in (0, 1):
            b = ENG_BASE(e)
            h.wr(b + 6, 14 | 1 << 5 | 1 << 6)           # CRC-15, MSB rule, fed by IN
            h.wr(b + 7, 0x4599)
        b0 = ENG_BASE(0)
        h.wr(b0 + 10, 0b11)
        h.wr(b0 + 11, 0b01)
        h.wr(b0 + 12, T << 8)                           # PERIOD = bit time
        h.wr(0x09, 1)                                   # CHAIN[0]
        h.own({0: 0})
        self.tx_queue: list[int] = []
        self.pending: Frame | None = None
        self.rx_words: list[int] = []
        self.flags_seen: list[tuple[int, str]] = []
        self.bus: list[int] = []
        self.d_chip = (Delay(chip_delay[0]), Delay(chip_delay[1]))
        self.d_nodes = [(Delay(n_d[0]), Delay(n_d[1])) for n_d in
                        [getattr(n, "delay", node_delay) for n in self.nodes]]
        self.node_tx = [1] * len(self.nodes)
        self.cycle = 0
        if chip:
            h.wr(0x00, 0b11 | 0b11 << 8)                # enable E0+E1 with DIVSYNC

    def send(self, frame: Frame):
        """Host driver: queue one frame (one in flight)."""
        self.pending = frame
        self.tx_queue += tx_words(frame)

    def host(self):
        s = self.s
        flags = s.irq_flags
        if flags & (1 << FLAG["LOST"]):                  # arbitration lost: re-queue
            self.flags_seen.append((self.cycle, "LOST"))
            s.host_write_reg(0x03, 1 << FLAG["LOST"])
            self.retry = True                            # re-queue after this frame's report
            return
        if flags & (1 << FLAG["SERR"]):                  # stuff error: restart engine 1
            self.flags_seen.append((self.cycle, "SERR"))
            s.host_write_reg(0x03, 1 << FLAG["SERR"])
            self.restart_e1 = True
            self.rx_words.append(0xFFFFFFFF ^ 3)          # host closes the report: stuff error
            return
        if getattr(self, "restart_e1", False):
            self.restart_e1 = False
            s.host_write_reg(0x00, 0b11 | 0b10 << 4)
            return
        if self.tx_queue and not s.tx[0].full:
            s.host_tx_push(0, self.tx_queue.pop(0))
        elif s.rx[1].q:
            w = s.host_rx_pop(1)
            self.rx_words.append(w)
            if w >> 31 and getattr(self, "retry", False) and self.pending is not None:
                self.retry = False                       # bus is busy until intermission:
                self.tx_queue += tx_words(self.pending)  # the chip retries after bus idle

    def run(self, cycles):
        s = self.s
        for _ in range(cycles):
            self.cycle += 1
            if self.chip:
                self.host()
            txd = ((s.out_q & 1) if (s.oe_q & 1) else 1) if self.chip else 1
            bus = self.d_chip[0](txd)
            for i, (dt, _) in enumerate(self.d_nodes):
                bus &= dt(self.node_tx[i])
            self.bus.append(bus)
            rxd = self.d_chip[1](bus)
            for i, n in enumerate(self.nodes):
                self.node_tx[i] = n.step(self.d_nodes[i][1](bus))
            s.step(uio_in=txd | rxd << 1)
        return self

    @property
    def frames(self):
        return decode_report(self.rx_words)

    def capture(self):
        from proto.bench import Capture
        return Capture(levels={0: self.bus}, cycles=len(self.bus))


# ---------------------------------------------------------------- LIN 2.x
def lin_pid(ident: int) -> int:
    """LIN 2.x protected identifier: ID[5:0] with parity P0, P1."""
    b = [(ident >> i) & 1 for i in range(6)]
    p0 = b[0] ^ b[1] ^ b[2] ^ b[4]
    p1 = 1 ^ (b[1] ^ b[3] ^ b[4] ^ b[5])
    return ident | p0 << 6 | p1 << 7


def lin_checksum(data, pid=None) -> int:
    """Enhanced checksum (LIN 2.x) when pid is given, classic otherwise."""
    s = 0 if pid is None else pid
    for d in data:
        s += d
        if s > 0xFF:
            s -= 0xFF
    return (~s) & 0xFF


class LinResponder:
    """LIN 2.x responder on a single-wire bus, at its own baud rate.

    publish: {id: bytes} it answers; subscribe: {id: n} it receives.
    bus = GPIO the bus wire is on; rxd = GPIO it mirrors the bus onto (the
    chip's transceiver RXD)."""
    pins = ()

    def __init__(self, bus, rxd, baud=19200, offset=0.0, publish=None, subscribe=None,
                 space=1.0):
        self.bus, self.rxd = bus, rxd
        self.bit = CLK_HZ / baud * (1 + offset)
        self.publish, self.subscribe = dict(publish or {}), dict(subscribe or {})
        self.space = space
        self.prev, self.t_fall = 1, None
        self.state = "idle"
        self.byte_t0 = None
        self.bytes: list[int] = []
        self.headers: list[int] = []
        self.received: list[tuple[int, bytes, bool]] = []     # (id, data, checksum ok)
        self.errors: list[str] = []
        self.wave: list[tuple[float, int]] = []                # (time, level) to drive
        self.want = 0
        self.pid = None

    def _sched(self, t0, data):
        t = t0
        for byte in data:
            bits = [0] + [(byte >> i) & 1 for i in range(8)] + [1]
            for b in bits:
                self.wave.append((t, b))
                t += self.bit
        self.wave.append((t, 1))

    def _byte_done(self, cycle, byte, stop):
        if not stop:
            self.errors.append("framing")
        st = self.state
        if st == "sync":
            self.state = "pid" if byte == 0x55 else "idle"
            if byte != 0x55:
                self.errors.append("sync")
        elif st == "pid":
            ident = byte & 0x3F
            self.headers.append(ident)
            if lin_pid(ident) != byte:
                self.errors.append("parity")
                self.state = "idle"
            elif ident in self.publish:
                d = self.publish[ident]
                self._sched(cycle + self.space * self.bit, list(d) + [lin_checksum(d, byte)])
                self.state = "idle"
            elif ident in self.subscribe:
                self.pid, self.want, self.bytes = byte, self.subscribe[ident] + 1, []
                self.state = "data"
            else:
                self.state = "idle"
        elif st == "data":
            self.bytes.append(byte)
            if len(self.bytes) == self.want:
                d = bytes(self.bytes[:-1])
                self.received.append((self.pid & 0x3F, d,
                                      self.bytes[-1] == lin_checksum(d, self.pid)))
                self.state = "idle"

    def step(self, cycle, levels):
        v = (levels >> self.bus) & 1
        if self.prev == 1 and v == 0:
            self.t_fall = cycle
            if self.state in ("sync", "pid", "data") and self.byte_t0 is None:
                self.byte_t0 = cycle
        if self.prev == 0 and v == 1 and self.t_fall is not None:
            if cycle - self.t_fall >= 11 * self.bit and self.byte_t0 is None:
                self.state = "sync"                             # break, then delimiter
        if self.byte_t0 is not None:                            # UART byte, mid-bit samples
            if cycle >= self.byte_t0 + (len(self._samples) + 0.5) * self.bit:
                self._samples.append(v)
            if len(self._samples) == 10:
                samp = self._samples
                self.byte_t0, self._samples = None, []
                self._byte_done(cycle, sum(samp[1 + i] << i for i in range(8)), samp[9])
        else:
            self._samples = []
        self.prev = v
        while self.wave and self.wave[0][0] <= cycle:
            self.level = self.wave.pop(0)[1]
        drive = getattr(self, "level", 1)
        out = {self.rxd: v}
        if drive == 0:
            out[self.bus] = 0
        return out
