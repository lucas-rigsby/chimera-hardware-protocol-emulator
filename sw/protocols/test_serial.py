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
from proto.bench import CLK_HZ, G, Bench  # noqa: E402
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


I2C_PERIOD = {100_000: 100, 400_000: 23.5 if G == 2 else 22.5}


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


# ================================================================ SPI target (R17)
T_MOSI, T_SCK, T_CS, T_MISO = 4, 5, 6, 7
T_HZ, T_LEAD = (3_500_000, 9) if G == 2 else (2_000_000, 24)


def spi_target_bench(cpha, bits, replies):
    prog = assemble(fw("spi_target"), defines={"CPHA": cpha})
    return Bench(dict(program=prog,
                      pins=dict(out_base=T_MISO, out_count=1, in_base=T_MOSI,
                                side_base=T_MISO, jmp_pin=T_CS),
                      shift=dict(autopush=True, out_right=False, in_right=False,
                                 push_thresh=bits, pull_thresh=bits),
                      patmask=(1 << T_SCK) | (1 << T_CS), own=[T_MISO],
                      tx=[r << (32 - bits) for r in replies]))


def spi_decode(cap, ch, cpol, cpha, bits, ann):
    """sigrok's SPI words as ints (it prints hex without leading zeros)."""
    return [int(t, 16) for t in texts(sigrok.decode(
        cap, "spi", ch, {"cpol": cpol, "cpha": cpha, "wordsize": bits}, ann))]


@pytest.mark.parametrize("mode", [0, 1, 2, 3])
@pytest.mark.parametrize("bits", [8, 16, 32])
def test_spi_target_modes(mode, bits):
    """R17: an external controller at 4 MHz runs three CS#-framed words in SPI
    mode `mode`; the engine receives them in its RX FIFO and returns the words
    preloaded in its TX FIFO. MISO is valid >= 20 ns (1 clk) before every
    sampling edge at the pin, and MISO is released while CS# is high."""
    cpol, cpha = mode >> 1, mode & 1
    m = (1 << bits) - 1
    mosi = [0x3C5AA5C3 & m, 0x81422418 & m, 0xF00FE11E & m]
    miso = [0xA5C3963C & m, 0x7EE7DBBD & m, 0x0FF01EE1 & m]
    ctl = SpiControllerModel(T_SCK, T_MOSI, T_MISO, T_CS, cpol, cpha, bits,
                             [[w] for w in mosi], sck_hz=T_HZ, cs_lead=T_LEAD)   # was 4 MHz, lead 6
    b = spi_target_bench(cpha, bits, miso).add_peer(ctl)
    b.idle[T_MISO] = 1                                   # weak pull-up on MISO
    cap = b.run(ctl.end + 50, capture=[T_MOSI, T_SCK, T_CS, T_MISO])
    ch = {"clk": T_SCK, "mosi": T_MOSI, "miso": T_MISO, "cs": T_CS}
    assert spi_decode(cap, ch, cpol, cpha, bits, "mosi-data") == mosi
    assert spi_decode(cap, ch, cpol, cpha, bits, "miso-data") == miso
    assert cap.rx == mosi, [hex(w) for w in cap.rx]
    assert ctl.received == miso, [hex(w) for w in ctl.received]
    assert len(ctl.miso_setup) == 3 * bits and min(ctl.miso_setup) >= 1, min(ctl.miso_setup)
    # released (pulled up) once CS# has been high for 8 clks (sync + reaction)
    cs = cap.levels[T_CS]
    assert all(cap.levels[T_MISO][c] == 1 for c in range(6 * G, cap.cycles)
               if all(cs[c - 6 * G:c + 1]))   # released within 6 slots, was 8 clks
    # and driven low somewhere while selected (it is not just the pull-up)
    assert any(cap.levels[T_MISO][c] == 0 for c in range(cap.cycles) if not cs[c])
    assert b.sys.oe_q >> T_MISO & 1 == 0                  # released after the last frame


def test_spi_target_mode3_example():
    """R17 example: controller in mode 3 sends 0x3C and receives the word
    preloaded in the TX FIFO (0xD2), while 0x3C appears in the RX FIFO. A
    second frame with nothing queued returns the 0xFF filler."""
    ctl = SpiControllerModel(T_SCK, T_MOSI, T_MISO, T_CS, 1, 1, 8, [[0x3C], [0x99]],
                             sck_hz=T_HZ, cs_lead=T_LEAD)
    b = spi_target_bench(1, 8, [0xD2]).add_peer(ctl)
    cap = b.run(ctl.end + 50, capture=[T_MOSI, T_SCK, T_CS, T_MISO])
    ch = {"clk": T_SCK, "mosi": T_MOSI, "miso": T_MISO, "cs": T_CS}
    assert spi_decode(cap, ch, 1, 1, 8, "mosi-data") == [0x3C, 0x99]
    assert spi_decode(cap, ch, 1, 1, 8, "miso-data") == [0xD2, 0xFF]
    assert cap.rx == [0x3C, 0x99] and ctl.received == [0xD2, 0xFF]


# ================================================================ UART (R15)
BAUDS = [9600, 115_200, 1_000_000, 3_000_000]
TX_PIN, RX_PIN = 8, 14


def period(baud):
    return CLK_HZ / baud


@pytest.mark.parametrize("baud", BAUDS)
def test_uart_tx_rates(baud):
    """R15: `uart_tx` at 9600, 115200, 1M and 3M baud (PERIOD = 50e6/baud in
    24.8 fixed point, error <= 0.5 %). sigrok and an independent 8N1 receiver
    read the bytes, the TX FIFO drains, and every bit edge lands within 1 clk
    of start + k * 50e6/baud."""
    data = [0x55, 0x00, 0xA3] if baud > 9600 else [0x55, 0xA3]
    sink = UartSink(TX_PIN, baud)
    real, up = sink.step, []                       # ignore the low before enable
    sink.step = lambda c, lv: (up.append(1) if lv >> TX_PIN & 1 else None,
                               real(c, lv if up else lv | 1 << TX_PIN))[1]
    b = Bench(dict(source=fw("uart_tx"), period=period(baud),
                   pins=dict(out_base=TX_PIN, out_count=1, set_base=TX_PIN, set_count=1),
                   own=[TX_PIN], tx=data)).add_peer(sink)
    cap = b.run(int(period(baud) * 11 * len(data)) + 400, capture=[TX_PIN])
    up = cap.levels[TX_PIN].index(1)              # the pin is low 2x longer after
    cap.levels[TX_PIN][:up] = [1] * up            # enable; sigrok took it for a start bit
    got = texts(sigrok.decode(cap, "uart", {"rx": TX_PIN}, {"baudrate": baud}, "rx-data"))
    assert [int(t, 16) for t in got] == data, got
    assert sink.bytes == data and sink.framing_errors == 0
    assert not b.tx and not b.sys.tx[0].q
    lv = cap.levels[TX_PIN]
    e = edges(lv, start=lv.index(1) + 1)          # after the line first goes idle high
    starts = []
    for c in e:                                    # a start bit: first fall after a stop bit
        if lv[c] == 0 and (not starts or c > starts[-1] + 9.5 * period(baud)):
            starts.append(c)
    assert len(starts) == len(data)
    for s0 in starts:
        for c in e:
            if s0 <= c <= s0 + 9.5 * period(baud):
                k = round((c - s0) / period(baud))
                assert abs(c - (s0 + k * period(baud))) < G, (s0, c, k)    # was <= 1


def uart_rx_bench(baud):
    p = period(baud)
    return Bench(dict(source=fw("uart_rx_fe"), period=p,
                      pins=dict(in_base=RX_PIN, jmp_pin=RX_PIN), patmask=1 << RX_PIN, patval=0,
                      shift=dict(in_right=True, autopush=True, push_thresh=32),
                      tx=[round(p / 2) - (3 if G == 2 else 5)]))


@pytest.mark.parametrize("baud", BAUDS)
@pytest.mark.parametrize("skew", [-0.03, 0.0, 0.03])
def test_uart_rx_rates_and_mismatch(baud, skew):
    """R15: RX at 9600, 115200, 1M and 3M baud with the sender's baud rate off
    by -3 %, 0 and +3 %, frames back to back. The engine's RX words, sigrok
    (at the sender's true rate) and the sender all agree; no framing errors."""
    data = [0x55, 0xC3, 0x0F] if baud > 9600 else [0x55, 0xC3]
    true_baud = baud * (1 + skew)
    src = UartFrames(RX_PIN, [(d, 1) for d in data], true_baud, start=300, gap_bits=0)
    b = uart_rx_bench(baud).add_peer(src)
    cap = b.run(300 + int(period(true_baud) * 10 * len(data)) + 400, capture=[RX_PIN])
    got = texts(sigrok.decode(cap, "uart", {"rx": RX_PIN}, {"baudrate": round(true_baud)},
                              "rx-data"))
    assert [int(t, 16) for t in got] == data, got
    assert cap.rx == data, [hex(w) for w in cap.rx]


@pytest.mark.parametrize("baud", [115_200, 3_000_000])
def test_uart_rx_framing_error(baud):
    """R15: a frame whose stop bit is 0 is reported with bit 8 set; the frames
    around it are clean. sigrok flags the same frame."""
    frames = [(0x41, 1), (0x5A, 0), (0x42, 1)]
    src = UartFrames(RX_PIN, frames, baud, start=300, gap_bits=1)
    b = uart_rx_bench(baud).add_peer(src)
    cap = b.run(300 + int(period(baud) * 11 * 3) + 400, capture=[RX_PIN])
    assert cap.rx == [0x41, 0x100 | 0x5A, 0x42], [hex(w) for w in cap.rx]
    warn = texts(sigrok.decode(cap, "uart", {"rx": RX_PIN}, {"baudrate": baud}, "rx-warnings"))
    assert len(warn) == 1 and "frame" in warn[0].lower(), warn
    data = texts(sigrok.decode(cap, "uart", {"rx": RX_PIN}, {"baudrate": baud}, "rx-data"))
    assert [int(t, 16) for t in data] == [0x41, 0x5A, 0x42], data


# ================================================================ SPI controller (R16)
C_MOSI, C_SCK, C_MISO, C_CS = 0, 1, 2, 3


def spi_ctrl_bench(mode, bits, words, clkdiv=1.0):
    cpol, cpha = mode >> 1, mode & 1
    a, b_ = (cpol, 1 - cpol) if cpha == 0 else (1 - cpol, cpol)
    prog = assemble(fw("spi_controller_modes"), defines={"IDLE": cpol, "PH_A": a, "PH_B": b_})
    b = Bench(dict(program=prog, clkdiv=clkdiv,
                   pins=dict(out_base=C_MOSI, out_count=1, set_base=C_MOSI, set_count=4,
                             in_base=C_MISO, side_base=C_SCK),
                   shift=dict(autopush=True, out_right=False, in_right=False,
                              push_thresh=bits, pull_thresh=bits),
                   own=[C_MOSI, C_SCK, C_CS], tx=[w << (32 - bits) for w in words],
                   idle={C_SCK: cpol}))
    ec = ENG_BASE(0) + 1
    b.host.wr(ec, b.host.rd(ec) | 1 << 27)            # STATUS_N = 1, STATUS_SEL = TX
    return b


def sck_half_periods(cap):
    lv = cap.levels[C_SCK]
    e = edges(lv, start=8)
    return [b - a for a, b in zip(e, e[1:])]


@pytest.mark.parametrize("mode", [0, 1, 2, 3])
@pytest.mark.parametrize("bits", [8, 16, 24, 32])
def test_spi_controller_modes(mode, bits):
    """R16: mode `mode`, N-bit words at 6.25 MHz (4-clk half periods). Two
    words queued together share one CS# assertion; a third, pushed later by
    the host, gets its own. sigrok (with CS#), the RX FIFO and the target
    model agree on both directions."""
    cpol, cpha = mode >> 1, mode & 1
    m = (1 << bits) - 1
    mosi = [0xA53C96E1 & m, 0x0FF01234 & m, 0x81C3E7FF & m]
    miso = [0x5AC3E187 & m, 0xDEADBEEF & m, 0x13579BDF & m]
    peer = SpiTargetModel(C_SCK, C_MOSI, C_MISO, C_CS, cpol, cpha, bits, miso)
    b = spi_ctrl_bench(mode, bits, mosi[:2])
    late = 80 + 2 * 4 * G * bits + 200
    b.add_peer(HostFeeder(b, [(late, mosi[2] << (32 - bits))])).add_peer(peer)
    cap = b.run(late + 4 * G * bits + 200, capture=[C_MOSI, C_SCK, C_MISO, C_CS])
    ch = {"clk": C_SCK, "mosi": C_MOSI, "miso": C_MISO, "cs": C_CS}
    assert spi_decode(cap, ch, cpol, cpha, bits, "mosi-data") == mosi
    assert spi_decode(cap, ch, cpol, cpha, bits, "miso-data") == miso
    assert cap.rx == miso, [hex(w) for w in cap.rx]
    assert peer.frames == [mosi[:2], mosi[2:]], peer.frames
    halves = sck_half_periods(cap)
    in_word = [h for h in halves if h < 4 * G]
    assert set(in_word) == {2 * G}, sorted(set(halves))  # 6.25 MHz SCK, 3.125 with 4-clk slots
    assert cap.levels[C_SCK][-1] == cpol and cap.levels[C_CS][-1] == 1


def test_spi_controller_loopback_example():
    """R16 example: mode 0 at 6.25 MHz, TX 0xA5 with MISO looped to MOSI
    returns 0xA5, and each SCK half period is 4 clks."""
    class Loop:
        pins = ()

        def step(self, cycle, levels):
            return {C_MISO: (levels >> C_MOSI) & 1}
    b = spi_ctrl_bench(0, 8, [0xA5]).add_peer(Loop())
    cap = b.run(200, capture=[C_MOSI, C_SCK, C_MISO, C_CS])
    ch = {"clk": C_SCK, "mosi": C_MOSI, "miso": C_MISO, "cs": C_CS}
    assert spi_decode(cap, ch, 0, 0, 8, "mosi-data") == [0xA5]
    assert spi_decode(cap, ch, 0, 0, 8, "miso-data") == [0xA5]
    assert cap.rx == [0xA5]
    assert set(h for h in sck_half_periods(cap) if h < 4 * G) == {2 * G}


def test_spi_controller_1khz():
    """R16: the slowest claimed rate, SCK = 1 kHz (CLKDIV 6250): a mode 3 byte
    exchange, every SCK half period exactly 25 000 clks."""
    peer = SpiTargetModel(C_SCK, C_MOSI, C_MISO, C_CS, 1, 1, 8, [0x96])
    b = spi_ctrl_bench(3, 8, [0x69], clkdiv=12500).add_peer(peer)
    cap = b.run(8 * 50_000 + 8 * 6250 + 60_000, capture=[C_MOSI, C_SCK, C_MISO, C_CS])
    ch = {"clk": C_SCK, "mosi": C_MOSI, "miso": C_MISO, "cs": C_CS}
    assert spi_decode(cap, ch, 1, 1, 8, "mosi-data") == [0x69]
    assert spi_decode(cap, ch, 1, 1, 8, "miso-data") == [0x96]
    assert cap.rx == [0x96] and peer.received == [0x69]
    assert set(sck_half_periods(cap)) == {25_000}
