"""Serial family (R15-R19): UART at 9600..3M baud, SPI controller/target in all
four modes, I2C controller read/repeated START/clock stretching, I2C target.

Every test runs firmware on the cycle-exact ISS against a model from
`serial_peers.py`, decodes the pins with sigrok, and asserts sigrok's decode,
the engine's FIFO data and the peer model's view.

Run: python3 -m pytest -q sw/protocols/test_serial.py
"""
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from asm.asm import assemble  # noqa: E402
from iss.iss import ENG_BASE  # noqa: E402
from proto import sigrok  # noqa: E402
from proto.bench import CLK_HZ, Bench  # noqa: E402
from serial_peers import (I2CControllerModel, I2CTargetModel,  # noqa: E402
                          SpiControllerModel, SpiTargetModel, UartFrames, UartSink)

pytestmark = pytest.mark.skipif(not sigrok.available(), reason="sigrok-cli not installed")


def fw(name: str) -> str:
    return (HERE / name / "firmware.asm").read_text()


def texts(anns):
    return [a.text for a in anns]


def edges(levels, start=0):
    """Clk indices where a level list changes."""
    return [c for c in range(max(1, start), len(levels)) if levels[c] != levels[c - 1]]


# ================================================================ I2C controller (R18)
SCL, SDA = 1, 0


def i2c_w(nine, start=False, stop=False):
    return int(start) << 31 | int(stop) << 30 | (nine & 0x1FF) << 21


def wr(byte, **kw):
    return i2c_w(byte << 1 | 1, **kw)


def rd(ack, **kw):
    return i2c_w(0x1FE | ack, **kw)


I2C_PERIOD = {100_000: 100, 400_000: 24.25}


def i2c_ctrl_bench(words, hz):
    return Bench(dict(source=fw("i2c_controller_rw"), period=I2C_PERIOD[hz],
                      pins=dict(out_base=SDA, out_count=1, set_base=SDA, set_count=1,
                                in_base=SDA, side_base=SCL),
                      shift=dict(out_right=False, in_right=False),
                      own=[SDA, SCL], tx=words))


def i2c_events(cap):
    keep = ("Start", "Start repeat", "Stop", "ACK", "NACK")
    return [t for t in texts(sigrok.decode(cap, "i2c", {"scl": SCL, "sda": SDA}))
            if t in keep or t.startswith(("Address ", "Data "))]


def scl_phases(cap):
    """(low widths, high widths, rise-to-rise periods) of SCL, in clks,
    between the first and last falling edge."""
    lv = cap.levels[SCL]
    e = edges(lv)
    sda = cap.levels[SDA]
    lows, highs = [], []
    data_rises = []                     # rises of data clocks: SDA stable while SCL high
    for a, b in zip(e, e[1:]):
        (lows if lv[a] == 0 else highs).append(b - a)
        if lv[a] == 1 and len(set(sda[a:b])) == 1:
            data_rises.append(a)
    # data clocks come in nines (8 bits + ACK); periods within each byte
    periods = [b - a for i in range(0, len(data_rises) - 8, 9)
               for a, b in zip(data_rises[i:i + 9], data_rises[i + 1:i + 9])]
    return lows, highs, periods


def register_read_script():
    # write register pointer 0x05, repeated START, read two bytes (ACK, NACK), STOP
    return [wr(0x50 << 1, start=True), wr(0x05), wr(0x50 << 1 | 1, start=True),
            rd(0), rd(1, stop=True)]


@pytest.mark.parametrize("hz", [100_000, 400_000])
def test_i2c_controller_read_repeated_start(hz):
    """R18: register read at 100 and 400 kHz: START, write 0x05, repeated START,
    read 0xBE (ACK), 0xEF (NACK), STOP. Bit rate within +/-5 %, tLOW/tHIGH meet
    the standard/fast-mode minimums."""
    peer = I2CTargetModel(scl=SCL, sda=SDA, address=0x50, read_data=[0xBE, 0xEF])
    b = i2c_ctrl_bench(register_read_script(), hz).add_peer(peer)
    cap = b.run(int(CLK_HZ / hz * 60), capture=[SDA, SCL])
    assert i2c_events(cap) == [
        "Start", "Address write: 50", "ACK", "Data write: 05", "ACK",
        "Start repeat", "Address read: 50", "ACK", "Data read: BE", "ACK",
        "Data read: EF", "NACK", "Stop"], i2c_events(cap)
    # engine's view: nine bits per byte, [0] = ACK bit
    assert cap.rx == [0xA0 << 1, 0x05 << 1, 0xA1 << 1, 0xBE << 1, 0xEF << 1 | 1], \
        [hex(w) for w in cap.rx]
    assert peer.transactions == [("w", [0x05]), ("r", [0xBE, 0xEF])], peer.transactions
    assert peer.read_acks == [0, 1]
    # timing: rate within +/-5 % (within a byte), minimum low/high times
    lows, highs, periods = scl_phases(cap)
    nominal = CLK_HZ / hz
    assert len(periods) == 5 * 8
    assert all(abs(p - nominal) <= 0.05 * nominal for p in periods), (min(periods), max(periods))
    t_low, t_high = (4.7e-6, 4.0e-6) if hz == 100_000 else (1.3e-6, 0.6e-6)
    assert min(lows) * 20e-9 >= t_low and min(highs) * 20e-9 >= t_high, (min(lows), min(highs))


def test_i2c_controller_clock_stretching():
    """R18: the target holds SCL low for 30 us after every ACK clock. The
    controller waits it out: every byte still decodes, and no high phase after
    a stretch is shorter than tHIGH."""
    stretch = 1500
    peer = I2CTargetModel(scl=SCL, sda=SDA, address=0x50, read_data=[0x3C, 0xA5],
                          stretch=stretch)
    b = i2c_ctrl_bench(register_read_script(), 100_000).add_peer(peer)
    cap = b.run(70_000, capture=[SDA, SCL])
    assert i2c_events(cap) == [
        "Start", "Address write: 50", "ACK", "Data write: 05", "ACK",
        "Start repeat", "Address read: 50", "ACK", "Data read: 3C", "ACK",
        "Data read: A5", "NACK", "Stop"], i2c_events(cap)
    assert cap.rx == [0xA0 << 1, 0x05 << 1, 0xA1 << 1, 0x3C << 1, 0xA5 << 1 | 1]
    assert peer.transactions == [("w", [0x05]), ("r", [0x3C, 0xA5])]
    lows, highs, _ = scl_phases(cap)
    assert peer.stretched_clks >= 4 * stretch
    assert sum(1 for w in lows if w >= stretch) >= 4, sorted(lows)[-6:]
    assert min(highs) * 20e-9 >= 4.0e-6, min(highs)


def test_i2c_controller_write_nack_100k():
    """R18: write to an absent address is NACKed and reported (RX bit 0 = 1)."""
    peer = I2CTargetModel(scl=SCL, sda=SDA, address=0x50)
    b = i2c_ctrl_bench([wr(0x51 << 1, start=True, stop=True)], 100_000).add_peer(peer)
    cap = b.run(8_000, capture=[SDA, SCL])
    assert i2c_events(cap) == ["Start", "Address write: 51", "NACK", "Stop"]
    assert cap.rx == [0xA2 << 1 | 1]
    assert peer.transactions == []


# ================================================================ I2C target (R19)
class HostFeeder:
    """Pushes words into engine 0's TX FIFO at given clks (a slow host)."""
    pins = ()

    def __init__(self, bench, schedule):
        self.b, self.schedule = bench, sorted(schedule)

    def step(self, cycle, levels):
        while self.schedule and self.schedule[0][0] <= cycle:
            self.b.sys.host_tx_push(0, self.schedule.pop(0)[1])
        return {}


def i2c_target_bench(tx):
    return Bench(dict(source=fw("i2c_target"),
                      pins=dict(out_base=SDA, out_count=1, set_base=SDA, set_count=1,
                                in_base=SDA, side_base=SCL, jmp_pin=SCL),
                      shift=dict(out_right=False, in_right=False),
                      patmask=0b11, patval=0b11, own=[SDA, SCL], tx=tx))


@pytest.mark.parametrize("hz", [100_000, 400_000])
def test_i2c_target_read_and_wrong_address(hz):
    """R19 example: the host pushed 0xBE, 0xEF; a controller reads 2 bytes from
    0x42 and receives 0xBE, 0xEF. A transaction to 0x43 gets NACK."""
    ctl = I2CControllerModel(SCL, SDA, [
        ("start",), ("write", 0x43 << 1 | 1), ("stop",),
        ("start",), ("write", 0x42 << 1 | 1), ("read", 0), ("read", 1), ("stop",)], hz=hz)
    b = i2c_target_bench([0x42, 0xBE, 0xEF]).add_peer(ctl)
    cap = b.run(int(CLK_HZ / hz * 70), capture=[SDA, SCL])
    assert ctl.finished
    assert i2c_events(cap) == [
        "Start", "Address read: 43", "NACK", "Stop",
        "Start", "Address read: 42", "ACK", "Data read: BE", "ACK", "Data read: EF", "NACK",
        "Stop"], i2c_events(cap)
    assert ctl.acks == [1, 0] and ctl.reads == [0xBE, 0xEF]
    assert cap.rx == [] and not b.sys.tx[0].q          # both bytes consumed, none written


@pytest.mark.parametrize("hz", [100_000, 400_000])
def test_i2c_target_write_then_repeated_start_read(hz):
    """R19: write 0x11, 0x22 to 0x42 (each ACKed, both in the RX FIFO), then a
    repeated START and a 1-byte read of 0x5A, then STOP."""
    ctl = I2CControllerModel(SCL, SDA, [
        ("start",), ("write", 0x42 << 1), ("write", 0x11), ("write", 0x22),
        ("start",), ("write", 0x42 << 1 | 1), ("read", 1), ("stop",)], hz=hz)
    b = i2c_target_bench([0x42, 0x5A]).add_peer(ctl)
    cap = b.run(int(CLK_HZ / hz * 80), capture=[SDA, SCL])
    assert ctl.finished
    assert i2c_events(cap) == [
        "Start", "Address write: 42", "ACK", "Data write: 11", "ACK", "Data write: 22", "ACK",
        "Start repeat", "Address read: 42", "ACK", "Data read: 5A", "NACK", "Stop"], \
        i2c_events(cap)
    assert cap.rx == [0x11, 0x22]
    assert ctl.acks == [0, 0, 0, 0] and ctl.reads == [0x5A]


def test_i2c_target_write_stop_then_other_address():
    """R19: a write ended by STOP is delivered, and a later write to another
    address (0x10) is ignored: NACK, nothing pushed."""
    ctl = I2CControllerModel(SCL, SDA, [
        ("start",), ("write", 0x42 << 1), ("write", 0x99), ("stop",),
        ("start",), ("write", 0x10 << 1), ("stop",)], hz=400_000)
    b = i2c_target_bench([0x42]).add_peer(ctl)
    cap = b.run(12_000, capture=[SDA, SCL])
    assert ctl.finished
    assert i2c_events(cap) == ["Start", "Address write: 42", "ACK", "Data write: 99", "ACK",
                               "Stop", "Start", "Address write: 10", "NACK", "Stop"]
    assert cap.rx == [0x99] and ctl.acks == [0, 0, 1]


def test_i2c_target_stretches_while_tx_empty():
    """R19: the controller reads 2 bytes but the host pushes each only later
    (160 us, 320 us after reset). The target holds SCL low until each byte arrives, and the
    controller (which honors stretching) still reads 0xC3, 0x7E."""
    ctl = I2CControllerModel(SCL, SDA, [
        ("start",), ("write", 0x42 << 1 | 1), ("read", 0), ("read", 1), ("stop",)],
        hz=100_000)
    b = i2c_target_bench([0x42])
    b.add_peer(HostFeeder(b, [(8_000, 0xC3), (16_000, 0x7E)])).add_peer(ctl)
    cap = b.run(30_000, capture=[SDA, SCL])
    assert ctl.finished
    assert i2c_events(cap) == ["Start", "Address read: 42", "ACK", "Data read: C3", "ACK",
                               "Data read: 7E", "NACK", "Stop"], i2c_events(cap)
    assert ctl.reads == [0xC3, 0x7E]
    lv = cap.levels[SCL]
    e = edges(lv)
    lows = [(a, b_ - a) for a, b_ in zip(e, e[1:]) if lv[a] == 0]
    # the two stretched low phases end only after the pushes (+ FIFO and sync latency)
    long = [(a, w) for a, w in lows if w > 1_000]
    assert len(long) == 2 and 8_000 < long[0][0] + long[0][1] < 8_100 \
        and 16_000 < long[1][0] + long[1][1] < 16_100, long
    assert ctl.stretched > 4_000
