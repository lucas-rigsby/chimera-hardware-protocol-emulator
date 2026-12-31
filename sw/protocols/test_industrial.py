"""R34: protocols added after the `rtl-freeze` tag, with no RTL change: Modbus
RTU client, DShot transmitter, HD44780 LCD controller.

Referees: sigrok's modbus decoder; sigrok's pwm decoder plus an ESC model; an
HD44780 model (sigrok has no decoder for it) that checks every AC limit.

Run: python3 -m pytest -q sw/protocols/test_industrial.py
"""
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from industrial_peers import DshotEsc, Hd44780, ModbusServer, modbus_crc  # noqa: E402
from iss.iss import ENG_BASE  # noqa: E402
from proto import sigrok  # noqa: E402
from proto.bench import CLK_HZ, G, Bench, Peer  # noqa: E402

pytestmark = pytest.mark.skipif(not sigrok.available(), reason="sigrok-cli not installed")


def fw(name: str) -> str:
    return (HERE / name / "firmware.asm").read_text()


def crc_setup(b, cfg, poly):
    b.host.wr(ENG_BASE(0) + 6, cfg)
    b.host.wr(ENG_BASE(0) + 7, poly)


def broken(src, old, new):
    assert old in src, old
    return src.replace(old, new)


# ================================================================ Modbus RTU
TXD, DE, RXD = 8, 9, 14
REGS = {0x6B: 0xAE41, 0x6C: 0x5652, 0x6D: 0x4340}
# Published example frames: read 3 registers from server 0x11, and its reply.
READ_REQ = bytes.fromhex("1103006B0003")
READ_REPLY = bytes.fromhex("110306AE415652434049AD")


def modbus_words(req, baud, timeout_us=3000):
    b = [len(req) + 1, *req]
    b += [0] * (-len(b) % 4)
    bit = CLK_HZ / baud
    t35 = 1750e-6 * CLK_HZ if baud > 19_200 else 3.5 * 11 * bit
    return [int.from_bytes(bytes(b[i:i + 4]), "little") for i in range(0, len(b), 4)] + [
        int(timeout_us * 50), int(t35 + 1.5 * bit)]


def modbus(requests, us, src=None, baud=115_200, **kw):
    period = CLK_HZ / baud
    src = broken(src or fw("modbus_rtu_client"), ".define HALF 217", f".define HALF {round(period / 2)}")
    b = Bench(dict(source=src, period=period, own=[TXD, DE],
                   pins=dict(out_base=TXD, out_count=1, set_base=TXD, set_count=2, in_base=RXD),
                   patmask=1 << RXD, patval=0,
                   tx=[w for r in requests for w in modbus_words(r, baud)]))
    crc_setup(b, 0x8F, 0xA001)
    srv = ModbusServer(TXD, DE, RXD, baud, 0x11, REGS, **kw)
    cap = b.add_peer(srv).run(int(us * 50), capture=[TXD, DE, RXD])
    return cap, srv


def modbus_sigrok(cap, baud=115_200):
    anns = sigrok.decode(cap, "uart", {"rx": RXD, "tx": TXD}, {"baudrate": baud},
                         stack=[("modbus", {})])
    return [a.text for a in anns if a.decoder.startswith("modbus")]


@pytest.mark.parametrize("baud_error", [0.0, 0.02, -0.02])
def test_modbus_read_registers(baud_error):
    """R34 Modbus RTU: read holding registers 0x6B-0x6D from server 0x11 at
    115 200 baud. The published request (CRC 76 87) and reply (CRC 49 AD) appear
    on the wire; sigrok's modbus decoder reports both CRCs correct; the host gets
    every reply byte and a good-CRC status. Also with a +/-2 % server clock."""
    cap, srv = modbus([READ_REQ], 5600, baud_error=baud_error)
    assert srv.errors == []
    assert [bytes(r).hex() for r in srv.requests] == ["1103006b00037687"]
    assert cap.rx == [*READ_REPLY, 0xFFFF_FFFF], [hex(w) for w in cap.rx]
    if not baud_error:
        t = modbus_sigrok(cap)
        assert sum("CRC correct" in x for x in t) == 2, t
        assert not any("rror" in x or "incorrect" in x for x in t), t


def test_modbus_write_exception_broadcast():
    """R34 Modbus RTU: back-to-back transactions: write a register (echoed), read
    an address that does not exist (exception 2), and a broadcast write, which
    nobody answers: the status word is 0xFFFF0000 after the response timeout."""
    reqs = [bytes.fromhex(h) for h in ("1106006BBEEF", "110300000001", "0006006C1234")]
    cap, srv = modbus(reqs, 16_500)
    assert srv.errors == []
    assert [bytes(r[:-2]) for r in srv.requests] == reqs
    assert srv.regs[0x6B] == 0xBEEF and srv.regs[0x6C] == 0x1234
    exc = [0x11, 0x83, 0x02]
    c0, c1 = modbus_crc(reqs[0]), modbus_crc(exc)
    assert cap.rx == [*reqs[0], c0 & 0xFF, c0 >> 8, 0xFFFF_FFFF,
                      *exc, c1 & 0xFF, c1 >> 8, 0xFFFF_FFFF, 0xFFFF_0000], [hex(w) for w in cap.rx]


def test_modbus_corrupt_reply():
    """R34 Modbus RTU: one flipped bit in the reply gives a bad-CRC status, not 'good'
    and not 'no reply'."""
    cap, _ = modbus([READ_REQ], 5600, corrupt=0x10)
    assert len(cap.rx) == 12 and cap.rx[-1] >> 16 == 0xFFFF
    assert cap.rx[-1] not in (0xFFFF_FFFF, 0xFFFF_0000)


@pytest.mark.parametrize("old,new", [
    ("mov osr, crc", "mov osr, ~crc"),                          # wrong CRC sent
    ("    jmp y--, byte\n    wait 1 deadline+\n", "    jmp y--, byte\n"),    # DE drops a bit early
])
def test_modbus_teeth(old, new):
    """A wrong CRC and an early driver release are both caught by the server."""
    _, srv = modbus([READ_REQ], 3300, src=broken(fw("modbus_rtu_client"), old, new))
    assert srv.errors, "the broken firmware passed"


# ================================================================ DShot
DS = 8
# 1046 without telemetry is the usual published example: 1000 0010 1100 0110.
DS_VALUES = [(1046, 0), (0, 0), (2047, 1), (48, 1), (1337, 0)]


def dshot(rate, src=None):
    b = Bench(dict(source=src or fw("dshot_tx"), period=CLK_HZ / rate / 8, own=[DS],
                   pins=dict(out_base=DS, out_count=1, set_base=DS, set_count=1),
                   tx=[t << 1 | q for t, q in DS_VALUES]))
    crc_setup(b, 0x83, 0x8)
    esc = DshotEsc(DS, rate)
    cap = b.add_peer(esc).run(int(CLK_HZ / rate * 26 * len(DS_VALUES)) + 200, capture=[DS])
    return cap, esc


def dshot_frame(t, q):
    v = t << 1 | q
    return v << 4 | (v ^ v >> 4 ^ v >> 8) & 0xF


@pytest.mark.parametrize("rate", [150_000, 300_000, 600_000] + ([1_200_000] if G == 2 else []))
def test_dshot(rate):
    """R34 DShot: five frames at each rate (DShot1200 in fast mode only). The ESC
    model checks each pulse and checksum; sigrok's pwm decoder measures every duty
    cycle, 37.5 % for a 0 and 75 % for a 1; frames are at least 2 us apart."""
    cap, esc = dshot(rate)
    want = [dshot_frame(*v) for v in DS_VALUES]
    assert want[0] == 0x82C6
    assert esc.errors == [] and esc.frames == want, (esc.errors, [hex(f) for f in esc.frames])
    assert len(esc.gaps) == len(want) - 1 and min(esc.gaps) >= 100
    duty = [float(a.text.rstrip("%")) for a in sigrok.decode(cap, "pwm", {"data": DS}, ann="duty-cycle")]
    bits = [f >> i & 1 for f in want for i in range(15, -1, -1)]
    inside = [(d, b) for i, (d, b) in enumerate(zip(duty, bits)) if i % 16 != 15]   # last bit runs into the gap
    assert len(inside) == 75
    assert all(abs(d - (75 if b else 37.5)) < 6.25 for d, b in inside), inside


@pytest.mark.parametrize("old,new", [("mov crc, null", "mov crc, ~null"), ("mov osr, ::isr", "mov osr, isr"),
                                     ("    wait 1 deadline+        ; 5/8\n", "")])
def test_dshot_teeth(old, new):
    """A wrong checksum seed, LSB-first order and a short bit are all caught."""
    _, esc = dshot(300_000, broken(fw("dshot_tx"), old, new))
    assert esc.errors or esc.frames != [dshot_frame(*v) for v in DS_VALUES]


# ================================================================ HD44780
def lcd_byte(v, rs=0):
    return v >> 4 | rs << 4 | 1 << 6 | (v & 0xF) << 7 | rs << 11


def lcd_nibble(n, us):
    return n | int(us * 50) << 7


class Contention(Peer):
    """The engine and the LCD must never drive D4-D7 in the same clk."""

    def __init__(self, system, lcd):
        self.s, self.lcd, self.clks = system, lcd, 0

    def step(self, cycle, levels):
        self.clks += bool(self.lcd.driving and self.s.oe_q & 0xF)
        return {}


def lcd(words, us, src=None, four_bit=True):
    b = Bench(dict(source=src or fw("hd44780_4bit"), clkdiv=4, own=range(7),
                   pins=dict(out_base=0, out_count=6, set_base=0, set_count=7, in_base=3, side_base=6),
                   shift=dict(in_right=False, out_right=True), idle={6: 0}, tx=words))
    dev = Hd44780(0, 4, 5, 6, four_bit=four_bit)
    con = Contention(b.sys, dev)
    b.add_peer(dev).add_peer(con).run(int(us * 50), capture=[6])
    return dev, con


def lcd_text(s):
    return [lcd_byte(ord(c), 1) for c in s]


def test_hd44780_text():
    """R34 HD44780: text on both lines of an initialized display. Every write waits
    for the busy flag, every AC limit holds, and nobody fights over the bus."""
    dev, con = lcd([lcd_byte(0x80)] + lcd_text("Chimera") + [lcd_byte(0xC0)] + lcd_text("R34"), 540)
    assert dev.errors == [] and con.clks == 0
    assert dev.text(0, 8) == "Chimera " and dev.text(0x40, 4) == "R34 "
    assert dev.polls > 2 * 12, "each write must see the flag busy at least once"


def test_hd44780_init():
    """R34 HD44780: the datasheet's reset sequence by instruction (8-bit nibbles 3, 3,
    3, 2 with fixed delays), then 4-bit set-up, clear (1.52 ms busy) and one character."""
    init = [lcd_nibble(3, 4150), lcd_nibble(3, 110), lcd_nibble(3, 45), lcd_nibble(2, 45)]
    dev, con = lcd(init + [lcd_byte(v) for v in (0x28, 0x0C, 0x01, 0x06)] + lcd_text("A"), 6300, four_bit=False)
    assert dev.errors == [] and con.clks == 0
    assert dev.instructions == [0x30, 0x30, 0x30, 0x20, 0x28, 0x0C, 0x01, 0x06]
    assert dev.text(0, 2) == "A "


@pytest.mark.parametrize("old,new", [
    ("    jmp x--, poll       side 0 [3]", "    nop                 side 0 [3]"),     # ignores the busy flag
    ("    set pindirs, 0x70   side 0  ", "    nop                 side 0  "),         # never releases the bus
    ("e1:\n    nop                 side 1 [7]", "e1:\n    nop                 side 1 [3]"),   # short E pulse
])
def test_hd44780_teeth(old, new):
    """Ignoring the busy flag, bus contention and a short E pulse are all caught."""
    dev, con = lcd(lcd_text("ABC"), 160, broken(fw("hd44780_4bit"), old, new).replace(
        ".timing e1, e1_end, 8, 8\n", ""))
    assert dev.errors or con.clks
