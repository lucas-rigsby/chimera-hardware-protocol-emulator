"""PS/2 device (R30) and host (R31) on the cycle-exact ISS, against peer models
from the PS/2 standard (ps2_peers.py), refereed by sigrok's `ps2` decoder.

Each test checks three views that must agree: sigrok's decode of the pins,
the engine's RX FIFO, and the peer model.

sigrok's ps2 decoder (libsigrokdecode 0.5.3) samples DATA on every CLK falling
edge, so it reads host-to-device frames too (the 11th edge is the ACK slot).
It only emits a frame on the 12th falling edge and throws that edge's bit
away. So on a whole capture it never emits the last frame, and it loses frame
alignment on the next one. `ps2_frames()` therefore decodes each burst of
clock edges on its own, with one synthetic CLK pulse appended (DATA high) to
flush it. A partial (aborted) burst then decodes to nothing.

Run: python3 -m pytest -q sw/protocols/test_ps2.py
"""
import statistics
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from iss.iss import ENG_BASE  # noqa: E402
from proto import sigrok  # noqa: E402
from proto.bench import Bench, Capture  # noqa: E402
from ps2_peers import US, PS2HostModel, PS2KeyboardModel, odd_parity  # noqa: E402

pytestmark = pytest.mark.skipif(not sigrok.available(), reason="sigrok-cli not installed")

DATA, CLK = 0, 1
PINS = dict(out_base=DATA, out_count=1, set_base=DATA, set_count=1, in_base=DATA,
            side_base=CLK, jmp_pin=CLK)


def fw(name: str) -> str:
    return (HERE / name / "firmware.asm").read_text()


def bench(name, period, patmask, patval, tx=()):
    b = Bench(dict(source=fw(name), period=period, pins=PINS, own=[DATA, CLK],
                   patmask=patmask, patval=patval, tx=list(tx)))
    e = ENG_BASE(0)
    b.host.wr(e + 1, b.host.rd(e + 1) | 1 << 27)    # STATUS_SEL TX, STATUS_N 1
    b.host.wr(e + 6, 1 << 6)                         # CRCCFG: W 1, LSB, source IN
    b.host.wr(e + 7, 1)                              # CRCPOLY 1: R13 parity
    return b


def device_bench(tx=()):
    return bench("ps2_device", 1000, 0b11, 0b10, tx)


def host_bench(tx=()):
    return bench("ps2_host", 6000, 0b10, 0b00, tx)


# ------------------------------------------------------------------ referee
def falls(cap):
    c = cap.levels[CLK]
    return [i for i in range(1, cap.cycles) if c[i - 1] and not c[i]]


def ps2_frames(cap):
    """sigrok's decode of each clock burst: [(hex byte, parity_ok)]."""
    f = falls(cap)
    if len(f) < 2:
        return []
    gap = 1.25 * statistics.median(b - a for a, b in zip(f, f[1:]))
    bursts, cur = [], [f[0]]
    for a, b in zip(f, f[1:]):
        if b - a > gap:
            bursts.append(cur)
            cur = []
        cur.append(b)
    bursts.append(cur)
    out = []
    for burst in bursts:
        lo, hi = max(0, burst[0] - 1000), min(cap.cycles, burst[-1] + 2000)
        tail = 300
        clk = cap.levels[CLK][lo:hi] + [1] * 100 + [0] * 100 + [1] * 100
        dat = cap.levels[DATA][lo:hi] + [1] * tail
        win = Capture(levels={CLK: clk, DATA: dat}, cycles=hi - lo + tail)
        anns = sigrok.decode(win, "ps2", {"clk": CLK, "data": DATA}, None,
                             "word:parity-ok:parity-err")
        t = [a.text for a in anns]
        if t:
            assert len(t) == 2 and t[0].startswith("Data: "), t
            out.append((t[0][6:], t[1] == "Parity OK"))
    return out


def clock_ok(periods):
    """10-16.7 kHz: every fall-to-fall period is 60-100 us."""
    return periods and all(60 * US <= p <= 100 * US for p in periods)


# ------------------------------------------------------------------ R30 device
def test_ps2_device_spec_example():
    """R30 example: the host sends 0xED; the device ACKs it, pushes 0xED and
    then transmits 0xFA, which the host preloaded (it waits through the host's
    inhibit and request-to-send, then sends)."""
    b = device_bench(tx=[0xFA])
    host = PS2HostModel(CLK, DATA, [(0, "send", 0xED)])
    b.add_peer(host)
    cap = b.run(110_000, capture=[DATA, CLK])
    assert ps2_frames(cap) == [("ed", True), ("fa", True)]           # sigrok
    assert cap.rx == [0xED | odd_parity(0xED) << 8], [hex(w) for w in cap.rx]
    assert host.sends == [(0xED, True)]                              # ACKed
    assert host.frames == [(0xFA, True, True, True)]
    assert clock_ok(host.periods), set(host.periods)


def test_ps2_device_transmit_sequence():
    """R30: device-to-host frames (start 0, LSB first, odd parity, stop 1) at
    10-16.7 kHz for several bytes, back to back."""
    data = [0x1C, 0xF0, 0x1C, 0x00, 0xFF]
    b = device_bench(tx=data)
    host = PS2HostModel(CLK, DATA)
    b.add_peer(host)
    cap = b.run(55_000 * len(data), capture=[DATA, CLK])
    assert ps2_frames(cap) == [(f"{v:02x}", True) for v in data]
    assert host.frames == [(v, True, True, True) for v in data]
    assert host.aborted == 0 and cap.rx == []
    assert clock_ok(host.periods), set(host.periods)


def test_ps2_device_bad_parity_not_acked():
    """R30: a host frame with bad parity is not ACKed and not pushed. The next
    good frame is ACKed and pushed."""
    b = device_bench()
    host = PS2HostModel(CLK, DATA, [(0, "send", 0x55, 1 ^ odd_parity(0x55)),
                                    (60_000, "send", 0xF4)])
    b.add_peer(host)
    cap = b.run(120_000, capture=[DATA, CLK])
    assert ps2_frames(cap) == [("55", False), ("f4", True)]
    assert host.sends == [(0x55, False), (0xF4, True)]
    assert cap.rx == [0xF4 | odd_parity(0xF4) << 8], [hex(w) for w in cap.rx]


def test_ps2_device_inhibit_aborts_and_retries():
    """R30: the host holds CLK low after the device's 5th clock. The device
    aborts before the 11th clock, releases DATA, waits out the inhibit and
    resends the whole byte. The partial frame decodes to nothing in sigrok."""
    b = device_bench(tx=[0x1C])
    host = PS2HostModel(CLK, DATA, [(0, "inhibit_at_fall", 5, 1000, 6000)])
    b.add_peer(host)
    cap = b.run(110_000, capture=[DATA, CLK])
    assert host.aborted == 1
    assert host.frames == [(0x1C, True, True, True)]
    assert ps2_frames(cap) == [("1c", True)]
    (start, end), = host.inhibits
    # the device made no clock edge while inhibited, released DATA, and the
    # retry starts only after the inhibit ends
    assert all(f < start or f > end for f in falls(cap))
    assert all(cap.levels[DATA][start + 2000:end])
    assert len([f for f in falls(cap) if f > end]) == 11
    assert cap.rx == []


def test_ps2_device_waits_while_inhibited():
    """R30: a byte queued while the host inhibits the bus is held until CLK is
    released and the bus has been idle, then sent once."""
    b = device_bench(tx=[0x5A])
    host = PS2HostModel(CLK, DATA, [(100, "inhibit", 30_000)])
    b.add_peer(host)
    cap = b.run(100_000, capture=[DATA, CLK])
    (start, end), = host.inhibits
    dev = [x for x in falls(cap) if abs(x - start) > 1]       # all but the host's own
    assert len(dev) == 11 and dev[0] > end + 50 * US, dev[:3]
    assert host.frames == [(0x5A, True, True, True)] and host.aborted == 0
    assert ps2_frames(cap) == [("5a", True)]


# ------------------------------------------------------------------ R31 host
def word(byte, parity=None, perr=0, start=0, stop_err=0):
    p = odd_parity(byte) if parity is None else parity
    return byte | p << 8 | perr << 9 | start << 10 | stop_err << 11


ACK, NOACK = 0x7FFF_FFFF, 0xFFFF_FFFF


@pytest.mark.parametrize("freq", [10_000, 12_500, 16_700])
def test_ps2_host_receive_spec_example(freq):
    """R31 example: the keyboard model sends 0x1C (at 10, 12.5 and 16.7 kHz)
    and the host reads 0x1C with no parity or framing error."""
    b = host_bench()
    kbd = PS2KeyboardModel(CLK, DATA, freq=freq, queue=[(0, 0x1C), (0, 0xE0), (0, 0x75)])
    b.add_peer(kbd)
    cap = b.run(4 * 11 * int(50e6 / freq), capture=[DATA, CLK])
    assert ps2_frames(cap) == [("1c", True), ("e0", True), ("75", True)]
    assert cap.rx == [word(0x1C), word(0xE0), word(0x75)], [hex(w) for w in cap.rx]
    assert kbd.sent == [0x1C, 0xE0, 0x75]


def test_ps2_host_send_spec_example():
    """R31 example: the host sends 0xFF (inhibit >= 100 us, request-to-send,
    data on the device clock). The keyboard model ACKs it, then answers 0xFA
    and 0xAA, which the host receives."""
    b = host_bench(tx=[0xFF])
    kbd = PS2KeyboardModel(CLK, DATA)
    b.add_peer(kbd)
    cap = b.run(150_000, capture=[DATA, CLK])
    assert ps2_frames(cap) == [("ff", True), ("fa", True), ("aa", True)]
    assert kbd.received == [(0xFF, True, True)]
    assert kbd.inhibit_lows and all(t >= 100 * US for t in kbd.inhibit_lows)
    assert cap.rx == [ACK, word(0xFA), word(0xAA)], [hex(w) for w in cap.rx]


def test_ps2_host_send_without_ack():
    """R31: a device that does not ACK is reported (send result = no ACK)."""
    b = host_bench(tx=[0xED])
    kbd = PS2KeyboardModel(CLK, DATA, ack=False)
    b.add_peer(kbd)
    cap = b.run(60_000, capture=[DATA, CLK])
    assert kbd.received == [(0xED, True, False)]
    assert cap.rx == [NOACK], [hex(w) for w in cap.rx]
    assert ps2_frames(cap) == [("ed", True)]


def test_ps2_host_parity_and_framing_errors():
    """R31: the host flags a parity error (via the R13 CRC unit) and a stop
    bit of 0 (framing error), and still reads the following good frame."""
    b = host_bench()
    kbd = PS2KeyboardModel(CLK, DATA, queue=[(0, 0x1C, 1 ^ odd_parity(0x1C)),
                                              (0, 0x32, None, 0), (0, 0x21)])
    b.add_peer(kbd)
    cap = b.run(160_000, capture=[DATA, CLK])
    assert ps2_frames(cap) == [("1c", False), ("32", True), ("21", True)]
    assert cap.rx == [word(0x1C, 1 ^ odd_parity(0x1C), perr=1),
                      word(0x32, stop_err=1), word(0x21)], [hex(w) for w in cap.rx]
