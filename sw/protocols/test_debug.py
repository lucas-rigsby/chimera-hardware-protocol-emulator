"""Debug family: JTAG controller (R28) and SWD host (R29).

Each firmware runs on the cycle-exact ISS against a standards-following peer
(debug_peers.py), and sigrok's `jtag` and `swd` decoders referee the pins. A
test passes only when sigrok's decode, the RX FIFO words and the peer's view all
agree.

Run: python3 -m pytest -q sw/protocols/test_debug.py
"""
import random
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from debug_peers import ACK_OK, ACK_WAIT, IR_BYPASS, IR_USER, JtagTap, SwDp, parity  # noqa: E402
from iss.iss import ENG_BASE  # noqa: E402
from proto import sigrok  # noqa: E402
from proto.bench import G, Bench  # noqa: E402

pytestmark = pytest.mark.skipif(not sigrok.available(), reason="sigrok-cli not installed")


def fw(name: str) -> str:
    return (HERE / name / "firmware.asm").read_text()


def texts(anns):
    return [a.text for a in anns]


def edges(levels, rising):
    return [i for i in range(1, len(levels)) if levels[i] != levels[i - 1] and levels[i] == rising]


def changes(levels):
    return [i for i in range(1, len(levels)) if levels[i] != levels[i - 1]]


def min_gap(xs, ys):
    """Smallest distance from any x to the nearest y (in clks)."""
    return min(min(abs(x - y) for y in ys) for x in xs)


# ================================================================ JTAG (R28)
TCK, TMS, TDI, TDO = 0, 1, 2, 14
JTAG_CFG = dict(pins=dict(out_base=1, out_count=2, set_base=0, set_count=3, in_base=TDO,
                          side_base=0),
                shift=dict(autopull=True, autopush=True, out_right=True, in_right=True,
                           pull_thresh=32, push_thresh=32),
                own=[TCK, TMS, TDI])


def jtag_cmd(tms, tdi=None):
    """Host words for one command: header N-1, then 16 (TMS, TDI) pairs per word."""
    n = len(tms)
    tdi = tdi or [0] * n
    words = [n - 1]
    for base in range(0, n, 16):
        w = 0
        for k in range(min(16, n - base)):
            w |= tms[base + k] << (2 * k) | tdi[base + k] << (2 * k + 1)
        words.append(w)
    return words


def jtag_tdo(rx, lengths):
    """Split RX words into per-command TDO values (floor(N/32)+1 words each)."""
    out, i = [], 0
    for n in lengths:
        k = n // 32 + 1
        ws = rx[i:i + k]
        i += k
        val = 0
        for j in range(n // 32):
            val |= ws[j] << (32 * j)
        r = n % 32
        if r:
            val |= (ws[-1] >> (32 - r)) << (32 * (n // 32))
        else:
            assert ws[-1] == 0, ws
        out.append(val)
    return out


def bits(v, n):
    return [(v >> i) & 1 for i in range(n)]


RESET_TO_SHIFT_DR = [1, 1, 1, 1, 1, 0, 1, 0, 0]      # TLR x5, RTI, Select-DR, Capture-DR, Shift-DR
RTI_TO_SHIFT_IR = [1, 1, 0, 0]                      # Select-DR, Select-IR, Capture-IR, Shift-IR
EXIT1_TO_RTI = [1, 0]                               # Update, Run-Test/Idle
RTI_TO_SHIFT_DR = [1, 0, 0]


def shift(n, tdi=0):
    """n shift cycles, TMS=1 on the last one (Shift -> Exit1)."""
    return [0] * (n - 1) + [1], bits(tdi, n)


def jtag_run(cmds, cycles):
    tx, lengths = [], []
    for tms, tdi in cmds:
        tx += jtag_cmd(tms, tdi)
        lengths.append(len(tms))
    b = Bench(dict(JTAG_CFG, source=fw("jtag_controller"), tx=tx))
    tap = JtagTap(TCK, TMS, TDI, TDO)
    b.add_peer(tap)
    cap = b.run(cycles * G // 2 if cycles < 9000 else cycles, capture=[TCK, TMS, TDI, TDO])
    return cap, tap, jtag_tdo(cap.rx, lengths)


def jtag_decode(cap):
    ch = {"tdi": TDI, "tdo": TDO, "tck": TCK, "tms": TMS}
    return texts(sigrok.decode(cap, "jtag", ch, None, "bitstring-tdo")), \
        texts(sigrok.decode(cap, "jtag", ch, None, "bitstring-tdi")), \
        texts(sigrok.decode(cap, "jtag", ch, None, "states"))


def test_jtag_reset_idcode():
    """R28 example: TAP reset (5 x TMS=1), then a 32-bit DR shift reads IDCODE 0x1BEEF001."""
    tms, tdi = shift(32)
    cap, tap, tdo = jtag_run([(RESET_TO_SHIFT_DR, None), (tms, tdi), (EXIT1_TO_RTI, None)], 1200)
    # RX FIFO: the 32-bit command's TDO is the IDCODE
    assert tdo[1] == 0x1BEEF001, [hex(v) for v in tdo]
    # sigrok: the DR scan's TDO bitstring (printed last bit first) is the IDCODE
    tdo_bs, _, states = jtag_decode(cap)
    assert any(t.startswith("DR TDO: ") and "(0x1beef001), 32 bits" in t for t in tdo_bs), tdo_bs
    assert "TEST-LOGIC-RESET" in states and "SHIFT-DR" in states, states
    # peer: one DR update under IDCODE, 32 bits, and the TAP ends in Run-Test/Idle
    assert tap.dr_updates == [(0x1, 32, 0)], tap.dr_updates
    assert tap.state == "RUN-TEST/IDLE"
    check_jtag_edges(cap)


def check_jtag_edges(cap):
    """R28 timing: TCK <= 6.25 MHz; TMS/TDI change only on TCK falling edges."""
    r = edges(cap.levels[TCK], 1)
    assert min(b - a for a, b in zip(r, r[1:])) >= 8
    # TMS and TDI change only on TCK falling edges: >= 4 clks (80 ns) of setup and hold
    f = edges(cap.levels[TCK], 0)
    for pin in (TMS, TDI):
        ch = [c for c in changes(cap.levels[pin]) if c >= f[0]]   # after pindirs are set
        assert set(ch) <= set(f), (pin, sorted(set(ch) - set(f)))
        assert not ch or min_gap(ch, r) >= 4, pin


def test_jtag_bypass_delays_one_bit():
    """R28 example: IR=BYPASS, then a DR shift of 0xA5 returns 0xA5 delayed one bit."""
    ir_tms, ir_tdi = shift(4, IR_BYPASS)
    dr_tms, dr_tdi = shift(9, 0xA5)                   # 8 data bits plus one to flush
    cap, tap, tdo = jtag_run([(RESET_TO_SHIFT_DR[:6] + RTI_TO_SHIFT_IR, None), (ir_tms, ir_tdi),
                              (EXIT1_TO_RTI + RTI_TO_SHIFT_DR, None), (dr_tms, dr_tdi),
                              (EXIT1_TO_RTI, None)], 1400)
    assert tdo[1] & 0b11 == 0b01, bin(tdo[1])         # Capture-IR value shifted out
    assert tdo[3] == 0xA5 << 1, hex(tdo[3])           # first bit is BYPASS's captured 0
    tdo_bs, tdi_bs, _ = jtag_decode(cap)
    assert any(t.startswith("IR TDI: 1111 (0xf), 4 bits") for t in tdi_bs), tdi_bs
    assert any(t.startswith("DR TDI: ") and "(0xa5), 9 bits" in t for t in tdi_bs), tdi_bs
    assert any(t.startswith("DR TDO: ") and "(0x14a), 9 bits" in t for t in tdo_bs), tdo_bs
    assert tap.ir_updates == [IR_BYPASS]
    assert tap.dr_updates == [(IR_BYPASS, 9, 0)]
    check_jtag_edges(cap)


def test_jtag_user_dr_long_scan():
    """R28: a 16-bit user DR write then read back, and a 40-bit scan that spans two RX words."""
    ir_tms, ir_tdi = shift(4, IR_USER)
    w_tms, w_tdi = shift(16, 0xC0DE)
    r_tms, r_tdi = shift(40, 0)
    cap, tap, tdo = jtag_run([(RESET_TO_SHIFT_DR[:6] + RTI_TO_SHIFT_IR, None), (ir_tms, ir_tdi),
                              (EXIT1_TO_RTI + RTI_TO_SHIFT_DR, None), (w_tms, w_tdi),
                              (EXIT1_TO_RTI + RTI_TO_SHIFT_DR, None), (r_tms, r_tdi),
                              (EXIT1_TO_RTI, None)], 2600)
    # peer: the write updated the user DR; the read scan then shifted zeros into it
    assert tap.dr_updates == [(IR_USER, 16, 0xC0DE), (IR_USER, 40, 0)], tap.dr_updates
    assert tdo[5] == 0xC0DE, hex(tdo[5])              # 16-bit DR, then zeros shifted through it
    tdo_bs, _, _ = jtag_decode(cap)
    assert any("(0xc0de), 40 bits" in t for t in tdo_bs), tdo_bs



@pytest.mark.parametrize("n", [1, 65535])
def test_jtag_scan_length_limits(n):
    """R28: DR scans of 1 and 65 535 bits through BYPASS: TDO is TDI delayed one bit."""

    pat = random.Random(n).getrandbits(n) | 1
    ir_tms, ir_tdi = shift(4, IR_BYPASS)
    dr_tms, dr_tdi = shift(n, pat)
    cap, tap, tdo = jtag_run([(RESET_TO_SHIFT_DR[:6] + RTI_TO_SHIFT_IR, None), (ir_tms, ir_tdi),
                              (EXIT1_TO_RTI + RTI_TO_SHIFT_DR, None), (dr_tms, dr_tdi),
                              (EXIT1_TO_RTI, None)], 4 * G * n + 2500)
    assert tdo[3] == (pat << 1) & ((1 << n) - 1)
    # peer: one BYPASS update of n bits; the 1-bit register holds the last TDI bit
    assert tap.dr_updates == [(IR_BYPASS, n, (pat >> (n - 1)) & 1)], tap.dr_updates
    tdo_bs, tdi_bs, _ = jtag_decode(cap)
    dr_tdi_s = [x for x in tdi_bs if x.startswith("DR TDI: ")]
    dr_tdo_s = [x for x in tdo_bs if x.startswith("DR TDO: ")]
    assert dr_tdi_s and dr_tdi_s[0].endswith(f"(0x{pat:x}), {n} bits"), dr_tdi_s[0][-40:]
    assert dr_tdo_s[0].endswith(f"(0x{(pat << 1) & ((1 << n) - 1):x}), {n} bits")

# ================================================================ SWD (R29)
SWCLK, SWDIO = 0, 1
SWD_CFG = dict(pins=dict(out_base=SWDIO, out_count=1, set_base=0, set_count=2, in_base=SWDIO,
                         side_base=0),
               shift=dict(autopull=True, out_right=True, in_right=True, pull_thresh=32),
               own=[SWCLK, SWDIO])
DPIDR = 0x2BA01477


def swd_seq(seq):
    """Sequence command: header [0]=1, [31:1]=N-1, then the bits LSB first."""
    words = [1 | (len(seq) - 1) << 1]
    for base in range(0, len(seq), 32):
        words.append(sum(b << i for i, b in enumerate(seq[base:base + 32])))
    return words


def swd_xfer(apndp, rnw, addr, data=None):
    """Transfer command: [1] APnDP [2] RnW [3] A2 [4] A3 [5] parity [6] write parity."""
    a2, a3 = (addr >> 2) & 1, (addr >> 3) & 1
    h = apndp << 1 | rnw << 2 | a2 << 3 | a3 << 4 | (apndp ^ rnw ^ a2 ^ a3) << 5
    if rnw:
        return [h]
    return [h | parity(data) << 6, data]


# line reset, JTAG-to-SWD, line reset, idle cycles (ADIv5 B4.3.2)
SWD_INIT = swd_seq([1] * 56 + bits(0xE79E, 16) + [1] * 56 + [0] * 4)


def status(ack, perr=0):
    return ack << 28 | perr << 31


def swd_run(tx, cycles, **peer_kw):
    b = Bench(dict(SWD_CFG, source=fw("swd_host"), tx=tx))
    b.host.wr(ENG_BASE(0) + 6, 1 << 6)                # CRCCFG: width 1, LSB, source IN
    b.host.wr(ENG_BASE(0) + 7, 1)                     # CRCPOLY 1: parity (R13)
    dp = SwDp(SWCLK, SWDIO, **peer_kw)
    b.add_peer(dp)
    cap = b.run(cycles * G // 2, capture=[SWCLK, SWDIO])
    anns = sigrok.decode(cap, "swd", {"swclk": SWCLK, "swdio": SWDIO})
    return cap, dp, [(a.text) for a in anns]


def test_swd_dpidr_read():
    """R29 example: line reset, JTAG-to-SWD, line reset, then reading DPIDR returns 0x2BA01477, ACK=OK."""
    cap, dp, anns = swd_run(SWD_INIT + swd_xfer(0, 1, 0x0), 3000)
    assert cap.rx == [DPIDR, status(ACK_OK)], [hex(w) for w in cap.rx]
    assert "LINERESET" in anns and "JTAG->SWD" in anns, anns
    # sigrok names DP register 0x0 by its ADIv5.0 name, IDCODE (DPIDR in ADIv5.2)
    assert anns == ["LINERESET", "JTAG->SWD", "LINERESET", "IDCODE", "OK", "0x2ba01477"], anns
    assert dp.switched and dp.line_resets == 2
    assert dp.log == [(0, 1, 0x0, ACK_OK, DPIDR)]
    r = edges(cap.levels[SWCLK], 1)                   # SWCLK <= 6.25 MHz
    assert min(b - a for a, b in zip(r, r[1:])) >= 8
    # SWDIO never changes within 1 clk before or at a rising edge (setup for the
    # sampling side); the target changes it 1 clk after its rising edges.
    dio = changes(cap.levels[SWDIO])
    assert all(c - e not in (-1, 0) for c in dio for e in r), "SWDIO changes at SWCLK rise"


def test_swd_wait_has_no_data_phase():
    """R29 example: a WAIT response is reported as WAIT with no data phase; the retry gets OK."""
    tx = SWD_INIT + swd_xfer(0, 1, 0x0) + swd_xfer(1, 1, 0xC) + swd_xfer(1, 1, 0xC)
    cap, dp, anns = swd_run(tx, 5000, ap_wait=1, ap_value=0xCAFEF00D)
    assert cap.rx == [DPIDR, status(ACK_OK), status(ACK_WAIT), 0xCAFEF00D, status(ACK_OK)], \
        [hex(w) for w in cap.rx]
    acks = [t for t in anns if t in ("OK", "WAIT", "FAULT", "NOREPLY", "ERROR")]
    data = [t for t in anns if t.startswith("0x")]
    assert acks == ["OK", "WAIT", "OK"], anns
    assert data == ["0x2ba01477", "0xcafef00d"], anns   # no data phase after WAIT
    assert [e[3] for e in dp.log] == [ACK_OK, ACK_WAIT, ACK_OK]


def test_swd_read_parity_error_flagged():
    """R29: a read whose parity bit is wrong is flagged to the host (status bit 31)."""
    cap, dp, anns = swd_run(SWD_INIT + swd_xfer(0, 1, 0x0), 3000, bad_read_parity=True)
    assert cap.rx == [DPIDR, status(ACK_OK, perr=1)], [hex(w) for w in cap.rx]
    # sigrok annotates a parity error as "<computed><received>" in the PARITY class
    perr = [a for a in sigrok.decode(cap, "swd", {"swclk": SWCLK, "swdio": SWDIO}, None, "parity")]
    assert [a.text for a in perr] == ["01"], [a.text for a in perr]   # DPIDR has even weight


def test_swd_write_then_read_back():
    """R29: a DP write (CTRL/STAT) with host-supplied parity, then a read returns it."""
    tx = SWD_INIT + swd_xfer(0, 1, 0x0) + swd_xfer(0, 0, 0x4, 0x50000001) + swd_xfer(0, 1, 0x4)
    cap, dp, anns = swd_run(tx, 6000)
    assert cap.rx == [DPIDR, status(ACK_OK), status(ACK_OK), 0x50000001, status(ACK_OK)], \
        [hex(w) for w in cap.rx]
    assert dp.writes == [(0, 0x4, 0x50000001, True)]
    data = [t for t in anns if t.startswith("0x")]
    assert data == ["0x2ba01477", "0x50000001", "0x50000001"], anns
    assert "PARITY" not in " ".join(anns)


def test_swd_no_reply_in_lockout():
    """R29: after a line reset the DP answers only a DPIDR read; an earlier access gets no
    reply (SWDIO floats high, ACK = 0b111), which is reported with no data phase. As ADIv5
    requires, the host then does a line reset before reading DPIDR."""
    tx = SWD_INIT + swd_xfer(0, 1, 0x4) + swd_seq([1] * 56 + [0] * 4) + swd_xfer(0, 1, 0x0)
    cap, dp, anns = swd_run(tx, 4000)
    assert cap.rx == [status(0b111), DPIDR, status(ACK_OK)], [hex(w) for w in cap.rx]
    assert [t for t in anns if t in ("OK", "NOREPLY")] == ["NOREPLY", "OK"], anns
    assert dp.log == [(0, 1, 0x4, None, None), (0, 1, 0x0, ACK_OK, DPIDR)]
