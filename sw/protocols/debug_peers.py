"""Peer device models for the debug family: a JTAG TAP (R28) and an ARM SW-DP (R29).

Both follow their standards, not our firmware:
- JtagTap: the IEEE 1149.1 TAP state machine. TMS and TDI are sampled on TCK
  rising edges. TDO changes on falling edges and is driven only in Shift-IR and
  Shift-DR (released otherwise, so the pull-up reads 1).
- SwDp: an ADIv5 SWJ-DP. It starts in JTAG mode and switches to SWD on the
  0xE79E sequence. A line reset (>= 50 ones, then a 0) puts it in the reset
  state, where only a DPIDR read gets a reply (lockout). The target samples
  SWDIO on SWCLK rising edges and drives it just after them. Turnaround is 1
  cycle.

The bench gives every peer a 1-clk reaction: step() sees the previous clk's pad
levels and returns the drive for the next clk.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from proto.bench import Peer  # noqa: E402

# ---------------------------------------------------------------- JTAG TAP (R28)
# (next state if TMS=0, next state if TMS=1), IEEE 1149.1 figure 6-1
TAP_NEXT = {
    "TEST-LOGIC-RESET": ("RUN-TEST/IDLE", "TEST-LOGIC-RESET"),
    "RUN-TEST/IDLE": ("RUN-TEST/IDLE", "SELECT-DR-SCAN"),
    "SELECT-DR-SCAN": ("CAPTURE-DR", "SELECT-IR-SCAN"),
    "CAPTURE-DR": ("SHIFT-DR", "EXIT1-DR"),
    "SHIFT-DR": ("SHIFT-DR", "EXIT1-DR"),
    "EXIT1-DR": ("PAUSE-DR", "UPDATE-DR"),
    "PAUSE-DR": ("PAUSE-DR", "EXIT2-DR"),
    "EXIT2-DR": ("SHIFT-DR", "UPDATE-DR"),
    "UPDATE-DR": ("RUN-TEST/IDLE", "SELECT-DR-SCAN"),
    "SELECT-IR-SCAN": ("CAPTURE-IR", "TEST-LOGIC-RESET"),
    "CAPTURE-IR": ("SHIFT-IR", "EXIT1-IR"),
    "SHIFT-IR": ("SHIFT-IR", "EXIT1-IR"),
    "EXIT1-IR": ("PAUSE-IR", "UPDATE-IR"),
    "PAUSE-IR": ("PAUSE-IR", "EXIT2-IR"),
    "EXIT2-IR": ("SHIFT-IR", "UPDATE-IR"),
    "UPDATE-IR": ("RUN-TEST/IDLE", "SELECT-DR-SCAN"),
}

IR_EXTEST, IR_IDCODE, IR_USER, IR_BYPASS = 0x0, 0x1, 0x2, 0xF


class JtagTap(Peer):
    """A TAP with a 4-bit IR, IDCODE (0x1BEEF001), BYPASS and a 16-bit user DR.

    Instructions: 0x1 IDCODE (selected by Test-Logic-Reset), 0x2 USER, 0xF BYPASS.
    Any other code selects BYPASS (EXTEST has no boundary register here).
    Capture-IR loads 0b0001 (the mandatory 01 in the low bits).
    """

    IR_LEN = 4

    def __init__(self, tck, tms, tdi, tdo, idcode=0x1BEEF001, user=0x0000):
        self.tck, self.tms, self.tdi, self.tdo = tck, tms, tdi, tdo
        self.idcode, self.user = idcode, user
        self.state = "TEST-LOGIC-RESET"
        self.ir = IR_IDCODE
        self.sr, self.sr_len = 0, 0
        self.shifted = 0                 # TDI bits taken in the current shift
        self.prev_tck = 1
        self.tdo_drive = None            # None = released (high-Z)
        self.states: list[str] = []      # state after every rising edge
        self.ir_updates: list[int] = []
        self.dr_updates: list[tuple] = []   # (ir, nbits, value shifted in)

    def _dr(self):
        if self.ir == IR_IDCODE:
            return self.idcode, 32
        if self.ir == IR_USER:
            return self.user, 16
        return 0, 1                      # BYPASS captures 0

    def step(self, cycle, levels):
        tck = (levels >> self.tck) & 1
        if tck and not self.prev_tck:                         # rising edge
            tms, tdi = (levels >> self.tms) & 1, (levels >> self.tdi) & 1
            st = self.state
            if st == "CAPTURE-DR":
                self.sr, self.sr_len = self._dr()
                self.shifted = 0
            elif st == "CAPTURE-IR":
                self.sr, self.sr_len, self.shifted = 0b0001, self.IR_LEN, 0
            elif st in ("SHIFT-DR", "SHIFT-IR"):
                self.sr = (self.sr >> 1) | (tdi << (self.sr_len - 1))
                self.shifted += 1
            self.state = TAP_NEXT[st][tms]
            self.states.append(self.state)
            if self.state == "TEST-LOGIC-RESET":
                self.ir = IR_IDCODE
        elif not tck and self.prev_tck:                       # falling edge
            st = self.state
            if st in ("SHIFT-DR", "SHIFT-IR"):
                self.tdo_drive = self.sr & 1
            else:
                self.tdo_drive = None
            if st == "UPDATE-IR":
                self.ir = self.sr & 0xF
                self.ir_updates.append(self.ir)
            elif st == "UPDATE-DR":
                n = min(self.shifted, self.sr_len)
                val = self.sr >> (self.sr_len - n) if n else 0
                self.dr_updates.append((self.ir, self.shifted, val))
                if self.ir == IR_USER and self.shifted >= 16:
                    self.user = self.sr & 0xFFFF
        self.prev_tck = tck
        return {} if self.tdo_drive is None else {self.tdo: self.tdo_drive}


# ---------------------------------------------------------------- SW-DP (R29)
ACK_OK, ACK_WAIT, ACK_FAULT = 0b001, 0b010, 0b100      # ADIv5 values, bit 0 sent first
JTAG_TO_SWD = 0xE79E


def parity(v: int) -> int:
    return bin(v).count("1") & 1


class SwDp(Peer):
    """ADIv5 SWJ-DP, SWD protocol version 1, DPIDR 0x2BA01477.

    DP registers: read 0x0 DPIDR, 0x4 CTRL/STAT, 0xC RDBUFF; write 0x0 ABORT,
    0x4 CTRL/STAT, 0x8 SELECT. AP accesses reply WAIT while `ap_wait` > 0 (each
    WAIT decrements it), then OK; AP reads return `ap_value`.
    `bad_read_parity` = True sends the wrong parity bit with read data.
    """

    def __init__(self, swclk, swdio, dpidr=0x2BA01477, ap_wait=0, ap_value=0,
                 bad_read_parity=False):
        self.swclk, self.swdio = swclk, swdio
        self.dpidr, self.ap_wait, self.ap_value = dpidr, ap_wait, ap_value
        self.bad_read_parity = bad_read_parity
        self.mode = "jtag"               # SWJ-DP powers up in JTAG mode
        self.lockout = True              # until a line reset in SWD mode
        self.prev_clk = 1
        self.ones = 0
        self.hist = 0                    # last 16 bits, newest at bit 15 (LSB-first order)
        self.req: list[int] = []         # request bits being collected
        self.queue: list[tuple] = []     # per-rising-edge actions while not parsing
        self.drive = None
        self.wbits: list[int] = []
        self.pending_write = None
        self.ctrlstat = 0
        self.select = 0
        self.line_resets = 0
        self.switched = False
        self.log: list[tuple] = []       # (APnDP, RnW, addr, ack, data or None)
        self.writes: list[tuple] = []    # (APnDP, addr, value, parity_ok)

    # --- request handling
    def _respond(self, apndp, rnw, addr):
        if self.lockout and not (apndp == 0 and rnw == 1 and addr == 0):
            self.log.append((apndp, rnw, addr, None, None))   # no reply
            return
        if apndp == 1 and self.ap_wait > 0:
            self.ap_wait -= 1
            ack = ACK_WAIT
        else:
            ack = ACK_OK
        acts = [("drive", (ack >> i) & 1) for i in range(3)]
        if ack != ACK_OK:
            self.queue = acts + [("release",)]
            self.log.append((apndp, rnw, addr, ack, None))
            return
        if rnw:
            if apndp:
                val = self.ap_value
            else:
                val = {0x0: self.dpidr, 0x4: self.ctrlstat, 0xC: 0}.get(addr, 0)
            if apndp == 0 and addr == 0:
                self.lockout = False
            p = parity(val) ^ int(self.bad_read_parity)
            acts += [("drive", (val >> i) & 1) for i in range(32)]
            acts += [("drive", p), ("release",)]
            self.log.append((apndp, rnw, addr, ack, val))
        else:
            acts += [("release",), ("skip",)] + [("sample",)] * 33
            self.pending_write = (apndp, addr)
            self.log.append((apndp, rnw, addr, ack, None))
        self.queue = acts

    def _commit_write(self):
        apndp, addr = self.pending_write
        bits, self.wbits, self.pending_write = self.wbits, [], None
        val = sum(b << i for i, b in enumerate(bits[:32]))
        ok = parity(val) == bits[32]
        self.writes.append((apndp, addr, val, ok))
        if ok and not apndp:
            if addr == 0x4:
                self.ctrlstat = val
            elif addr == 0x8:
                self.select = val

    def _host_bit(self, b):
        # line reset: >= 50 ones then a 0, from any state
        if b:
            self.ones += 1
        else:
            if self.ones >= 50:
                self.line_resets += 1
                self.req = []
                if self.mode == "swd":
                    self.lockout = True
            self.ones = 0
        self.hist = (self.hist >> 1) | (b << 15)
        if self.mode == "jtag":
            if self.hist == JTAG_TO_SWD:
                self.mode, self.switched, self.lockout = "swd", True, True
            return
        if self.ones >= 50:
            self.req = []
            return
        if not self.req:
            if b:
                self.req = [1]
            return
        self.req.append(b)
        if len(self.req) == 8:
            r, self.req = self.req, []
            start, apndp, rnw, a2, a3, par, stop, park = r
            if stop == 0 and park == 1 and par == (apndp ^ rnw ^ a2 ^ a3):
                self._respond(apndp, rnw, a2 << 2 | a3 << 3)

    def step(self, cycle, levels):
        clk = (levels >> self.swclk) & 1
        if clk and not self.prev_clk:                         # rising edge
            dio = (levels >> self.swdio) & 1
            if self.queue:
                act = self.queue.pop(0)
                if act[0] == "drive":
                    self.drive = act[1]
                elif act[0] == "release":
                    self.drive = None
                elif act[0] == "sample":
                    self.wbits.append(dio)
                    if len(self.wbits) == 33:
                        self._commit_write()
            else:
                self._host_bit(dio)
        self.prev_clk = clk
        return {} if self.drive is None else {self.swdio: self.drive}
