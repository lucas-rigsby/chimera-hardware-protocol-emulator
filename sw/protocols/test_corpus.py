"""Protocol corpus: every firmware runs on the cycle-exact ISS against a peer
model, and the pins are decoded by sigrok (third-party decoders). A test passes
only when sigrok's decode, the firmware's own FIFO results and the peer model's
view all agree.

Run: python3 -m pytest -q sw/protocols/test_corpus.py
Each protocol lives in sw/protocols/<name>/firmware.asm; its bench setup is the
CFG dict next to its test below. Add a protocol = add a directory + a test.
"""
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from proto import sigrok  # noqa: E402
from proto.bench import G, Bench, I2CTarget, SpiTarget, UartSource  # noqa: E402

pytestmark = pytest.mark.skipif(not sigrok.available(), reason="sigrok-cli not installed")


def fw(name: str) -> str:
    return (HERE / name / "firmware.asm").read_text()


def texts(anns):
    return [a.text for a in anns]


# ---------------------------------------------------------------- UART (R15)
def test_uart_tx_115200():
    """R15: engine TX on GPIO8; sigrok's UART decoder reads 0x55 'U', 0x41 'A'."""
    b = Bench(dict(source=fw("uart_tx"), period=434.02734375,
                   pins=dict(out_base=8, out_count=1, set_base=8, set_count=1),
                   own=[8], tx=[0x55, 0x41]))
    cap = b.run(10_000, capture=[8])
    got = texts(sigrok.decode(cap, "uart", {"rx": 8}, {"baudrate": 115200}, "rx-data"))
    assert got == ["55", "41"], got


def test_uart_rx_115200():
    """R15: a peer sends "Hi" on GPIO14; the engine's RX FIFO and sigrok agree."""
    b = Bench(dict(source=fw("uart_rx"), period=434.02734375, pins=dict(in_base=14),
                   shift=dict(in_right=True), tx=[217]))
    b.add_peer(UartSource(14, b"Hi", baud=115200, start=300))
    cap = b.run(12_000, capture=[14])
    assert cap.rx[:2] == [0x48, 0x69], [hex(w) for w in cap.rx]
    got = texts(sigrok.decode(cap, "uart", {"rx": 14}, {"baudrate": 115200}, "rx-data"))
    assert got == ["48", "69"], got


# ---------------------------------------------------------------- SPI (R16)
def test_spi_controller_mode0():
    """R16: engine as controller (6.25 MHz) exchanges two bytes with a peer target."""
    src = fw("spi_controller")              # 4 clks per half period in either mode
    if G == 4:
        src = src.replace(".define D 1", ".define D 0").replace("mode=fast", "mode=normal")
    b = Bench(dict(source=src,
                   pins=dict(out_base=0, out_count=1, set_base=0, set_count=2,
                             in_base=2, side_base=1),
                   shift=dict(autopull=True, autopush=True, out_right=False, in_right=False,
                              pull_thresh=8, push_thresh=8),
                   own=[0, 1], tx=[0xA5 << 24, 0x3C << 24],
                   idle={1: 0}))           # SCK idles low (mode 0), as a real board's pull-down
    peer = SpiTarget(sck=1, mosi=0, miso=2, reply=[0x5A, 0xC3])
    b.add_peer(peer)
    cap = b.run(100 * G, capture=[0, 1, 2])
    ch = {"clk": 1, "mosi": 0, "miso": 2}
    mosi = texts(sigrok.decode(cap, "spi", ch, {"cpol": 0, "cpha": 0}, "mosi-data"))
    miso = texts(sigrok.decode(cap, "spi", ch, {"cpol": 0, "cpha": 0}, "miso-data"))
    assert mosi[:2] == ["A5", "3C"], mosi
    assert miso[:2] == ["5A", "C3"], miso
    assert [w & 0xFF for w in cap.rx[:2]] == [0x5A, 0xC3]
    assert peer.received[:2] == [0xA5, 0x3C]


# ---------------------------------------------------------------- I2C (R18)
def i2c_word(byte, start=False, stop=False):
    return int(start) << 31 | int(stop) << 30 | (byte & 0xFF) << 22


I2C_CFG = dict(period=125,
               pins=dict(out_base=0, out_count=1, set_base=0, set_count=1, in_base=0,
                         side_base=1),
               shift=dict(out_right=False, in_right=False),
               own=[0, 1])


def test_i2c_controller_write_100k():
    """R18 example: write 0x12 to address 0x50 -> START, 0xA0, ACK, 0x12, ACK, STOP."""
    b = Bench(dict(I2C_CFG, source=fw("i2c_controller"),
                   tx=[i2c_word(0x50 << 1, start=True), i2c_word(0x12, stop=True)]))
    peer = I2CTarget(scl=1, sda=0, address=0x50)
    b.add_peer(peer)
    cap = b.run(15_000, capture=[0, 1])
    anns = texts(sigrok.decode(cap, "i2c", {"scl": 1, "sda": 0}))
    seq = [t for t in anns if t in ("Start", "Stop", "ACK", "NACK", "Write")
           or t.startswith(("Address write", "Data write"))]
    # sigrok annotates the R/W bit ("Write") before the whole address byte
    assert seq == ["Start", "Write", "Address write: 50", "ACK", "Data write: 12", "ACK",
                   "Stop"], anns
    assert peer.transactions == [[0x12]]
    assert cap.rx[:2] == [0, 0], cap.rx                       # both bytes ACKed


def test_i2c_controller_nack():
    """R18: a transfer to an absent address is NACKed, reported in the RX FIFO."""
    b = Bench(dict(I2C_CFG, source=fw("i2c_controller"),
                   tx=[i2c_word(0x51 << 1, start=True, stop=True)]))
    b.add_peer(I2CTarget(scl=1, sda=0, address=0x50))
    cap = b.run(8_000, capture=[0, 1])
    anns = texts(sigrok.decode(cap, "i2c", {"scl": 1, "sda": 0}))
    assert "NACK" in anns and "Address write: 51" in anns, anns
    assert cap.rx[:1] == [1]
