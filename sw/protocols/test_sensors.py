"""Sensor and bus protocols: 1-Wire, Wiegand, Microwire, SENT, SDI-12.

Each firmware runs on the cycle-exact ISS against a peer model from
sensor_peers.py. Where sigrok has a decoder (onewire_link + onewire_network,
wiegand, microwire, and uart for SDI-12's inverted 7E1 bytes) it decodes the
resolved pins, and each test asserts three views: the decoder, the RX FIFO, and
the peer. SENT has no sigrok decoder: its peer model (SentReceiver, written from
SAE J2716, with the standard's table CRC) is the referee.

Run: python3 -m pytest -q sw/protocols/test_sensors.py   (about 4 minutes; the
SDI-12 test simulates 75 ms at 50 MHz).
"""
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from iss.iss import ENG_BASE  # noqa: E402
from proto import sigrok  # noqa: E402
from proto.bench import Bench  # noqa: E402
from sensor_peers import (US, Eeprom93C46, OneWireDevice, Sdi12Datalogger,  # noqa: E402
                          SentReceiver, WiegandReceiver, crc8_maxim, onewire_rom,
                          sent_crc4)

pytestmark = pytest.mark.skipif(not sigrok.available(), reason="sigrok-cli not installed")


def fw(name: str) -> str:
    return (HERE / name / "firmware.asm").read_text()


def texts(anns):
    return [a.text for a in anns]


def crc_setup(b: Bench, cfg: int, poly: int, init: int = 0):
    """CRCCFG/CRCPOLY/CRCVAL: the bench cfg has no CRC fields (engine still off)."""
    b.host.wr(ENG_BASE(0) + 6, cfg)
    b.host.wr(ENG_BASE(0) + 7, poly)
    b.host.wr(ENG_BASE(0) + 8, init)


# ---------------------------------------------------------------- 1-Wire
OW_RESET, OW_CRC = 1, 2


def ow_byte(v):
    return (v & 0xFF) << 2


def onewire_bench(rom: bytes):
    b = Bench(dict(source=fw("onewire_controller"), clkdiv=50,
                   pins=dict(out_base=0, out_count=1, set_base=0, set_count=1, in_base=0),
                   shift=dict(autopush=True, push_thresh=8, in_right=True, out_right=True),
                   own=[0],
                   tx=[OW_RESET, ow_byte(0x33), OW_CRC] + [ow_byte(0xFF)] * 8 + [OW_CRC]))
    crc_setup(b, 0x47, 0x8C)              # W=8, LSB rule, source IN: CRC-8/MAXIM
    dev = OneWireDevice(0, rom)
    b.add_peer(dev)
    return b, dev


def test_onewire_read_rom():
    """1-Wire controller, standard speed: reset/presence, then Read ROM (0x33)
    against a DS18B20-like device. sigrok's onewire_link + onewire_network decode
    the presence, the command and the 64-bit ROM; the RX FIFO holds the presence
    bit and the 8 ROM bytes; the R13 CRC unit (CRC-8/MAXIM) ends at 0 over the
    ROM, as Maxim's check requires; the device saw 0x33 and sent 64 bits."""
    rom = onewire_rom(0x28, 0x0000_0B5E_7A1D)
    assert crc8_maxim(rom) == 0
    b, dev = onewire_bench(rom)
    cap = b.run(330_000, capture=[0])

    net = texts(sigrok.decode(cap, "onewire_link", {"owr": 0}, ann="text",
                              stack=[("onewire_network", {})]))
    rom_int = int.from_bytes(rom, "little")
    assert net == ["Reset/presence: true", "ROM command: 0x33 'Read ROM'",
                   f"ROM: 0x{rom_int:016x}"], net
    warn = texts(sigrok.decode(cap, "onewire_link", {"owr": 0}, ann="warnings"))
    assert warn == [], warn

    rx = cap.rx
    assert len(rx) == 12, [hex(w) for w in rx]
    assert rx[0] >> 31 == 0                                   # presence: pulled low
    assert rx[1] >> 24 == 0x33                                # our own write, read back
    assert rx[2] == crc8_maxim(b"\x33")                       # CRC over the command
    assert bytes(w >> 24 for w in rx[3:11]) == rom
    assert rx[11] == 0                                        # CRC-8 over ROM incl. its CRC

    assert dev.resets == 1 and dev.commands == [0x33] and dev.rom_bits_sent == 64


def test_onewire_bad_crc_detected():
    """1-Wire: a device whose ROM CRC byte is wrong leaves a non-zero CRCVAL."""
    rom = onewire_rom(0x28, 0x0000_0B5E_7A1D, bad_crc=True)
    b, _ = onewire_bench(rom)
    cap = b.run(330_000, capture=[0])
    assert bytes(w >> 24 for w in cap.rx[3:11]) == rom
    assert cap.rx[11] == crc8_maxim(rom) != 0


# ---------------------------------------------------------------- Wiegand
def wiegand_frame(data24: int) -> list[int]:
    bits = [(data24 >> (23 - i)) & 1 for i in range(24)]
    return [sum(bits[:12]) & 1] + bits + [1 - (sum(bits[12:]) & 1)]


def test_wiegand26_tx():
    """Wiegand 26-bit: facility 0x7B, card 0x3039. sigrok's wiegand decoder reads
    the 26 bits; the RX FIFO reports the frame the firmware built (parity from the
    R13 unit as W=1 parity); the panel model got 26 bits with good parity, pulses
    of 100 us and a 1 ms bit interval."""
    data = 0x7B << 16 | 0x3039
    b = Bench(dict(source=fw("wiegand_tx"), clkdiv=2500,
                   pins=dict(set_base=0, set_count=2),
                   shift=dict(in_right=False, out_right=False),
                   own=[0, 1], tx=[data]))
    crc_setup(b, 0x80, 1)                  # W=1, LSB, source OUT: parity
    panel = WiegandReceiver(0, 1)
    b.add_peer(panel)
    cap = b.run(1_420_000, capture=[0, 1])
    panel.flush()

    want = wiegand_frame(data)
    want_s = "".join(map(str, want))
    state = texts(sigrok.decode(cap, "wiegand", {"d0": 0, "d1": 1},
                                {"active": "low", "bitwidth_ms": 2}, "state"))
    assert state == [f"26 bits {want_s}"], state

    assert cap.rx == [int(want_s, 2)], [hex(w) for w in cap.rx]

    assert panel.frames == [want] and WiegandReceiver.parity_ok(panel.frames[0])
    assert not panel.both_low
    assert all(w == 100 * US for w in panel.widths), set(panel.widths)
    gaps = {b - a for a, b in zip(panel.starts, panel.starts[1:])}
    assert gaps == {1000 * US}, gaps


# ---------------------------------------------------------------- Microwire
def mw_word(bits: str) -> int:
    n = len(bits)
    return (n - 1) << 27 | int(bits, 2) << (27 - n)


MW_STATUS = 0


def mw_read(addr):
    return mw_word(f"110{addr:06b}" + "0" * 16)


def mw_write(addr, data):
    return mw_word(f"101{addr:06b}{data:016b}")


MW_EWEN = mw_word("10011" + "0000")


def microwire_frames(cap):
    """Group sigrok's microwire bit annotations by CS frame: SI and SO strings."""
    anns = sigrok.decode(cap, "microwire", {"cs": 2, "sk": 1, "si": 0, "so": 14})
    frames, cur = [], None
    for a in anns:
        if a.text == "Start bit":
            cur = {"si": "", "so": ""}
            frames.append(cur)
        elif a.text.startswith("SI bit: "):
            cur["si"] += a.text[-1]
        elif a.text.startswith("SO bit: "):
            cur["so"] += a.text[-1]
        elif a.text in ("Busy", "Ready"):
            frames.append(a.text)
    return frames, anns


def test_microwire_93c46_write_read():
    """Microwire controller at 1 MHz against a 93C46 (x16): READ 0x0A, EWEN,
    WRITE 0x05 = 0xBEEF, status check (busy, then ready), READ 0x05. sigrok's
    microwire decoder sees the start bits, the DI bits and the DO bits (dummy 0
    then data); the RX FIFO holds the read data; the EEPROM model logs the same
    instructions and stores 0xBEEF."""
    mem = [0xFFFF] * 64
    mem[0x0A] = 0x1234
    b = Bench(dict(source=fw("microwire_controller"), clkdiv=12.5,
                   pins=dict(out_base=0, out_count=1, set_base=0, set_count=3,
                             in_base=14, side_base=1),
                   shift=dict(in_right=False, out_right=False),
                   own=[0, 1, 2],
                   tx=[mw_read(0x0A), MW_EWEN, mw_write(0x05, 0xBEEF), MW_STATUS,
                       mw_read(0x05)]))
    rom = Eeprom93C46(cs=2, sk=1, di=0, do=14, words=mem)
    b.add_peer(rom)
    cap = b.run(15_000, capture=[0, 1, 2, 14])

    frames, anns = microwire_frames(cap)
    assert not [a for a in anns if a.text.startswith(("Clock", "Start bit not"))], anns
    # each frame: SI after the start bit; SO from the A0 clock on is dummy 0 + data
    assert frames[0]["si"] == f"10{0x0A:06b}" + "0" * 16
    assert frames[0]["so"][7:] == "0" + f"{0x1234:016b}"
    assert frames[1]["si"] == "00110000"
    assert frames[2]["si"] == f"01{0x05:06b}{0xBEEF:016b}"
    assert frames[3:5] == ["Busy", "Ready"], frames[3:]
    assert frames[5]["so"][7:] == "0" + f"{0xBEEF:016b}"
    assert len(frames) == 6

    assert len(cap.rx) == 5, [hex(w) for w in cap.rx]
    assert cap.rx[0] & 0x1FFFF == 0x1234                      # bit 16: dummy 0
    assert cap.rx[3] == 0xFFFF_FFFF                           # status: ready
    assert cap.rx[4] & 0x1FFFF == 0xBEEF

    assert rom.log == [("READ", 0x0A), ("EWEN",), ("WRITE", 0x05, 0xBEEF), ("READ", 0x05)]
    assert rom.mem[0x05] == 0xBEEF


# ---------------------------------------------------------------- SENT
def sent_word(status, data):
    w = status << 28
    for i, n in enumerate(data):
        w |= n << (24 - 4 * i)
    return w


def test_sent_fast_channel():
    """SENT (SAE J2716) fast channel, 3 us tick: two frames. There is no sigrok
    decoder for SENT, so the peer model SentReceiver (falling-edge timing, tick
    learned from the sync pulse, J2716 table CRC-4) is the referee: it must see
    the status and data nibbles, a correct CRC nibble and 56-tick syncs. The RX
    FIFO holds the CRC nibble the R13 unit computed for each frame."""
    frames = [(0x0, [0x1, 0x2, 0x3, 0x4, 0x5, 0x6]), (0xC, [0xF, 0x0, 0xA, 0x5, 0x9, 0xE])]
    b = Bench(dict(source=fw("sent_tx"), clkdiv=150,
                   pins=dict(set_base=0, set_count=1),
                   shift=dict(out_right=False), own=[0],
                   tx=[sent_word(s, d) for s, d in frames]))
    crc_setup(b, 0xA3, 0xD)                # W=4, MSB rule, source OUT
    ecu = SentReceiver(0, tick_us=3.0)
    b.add_peer(ecu)
    cap = b.run(110_000, capture=[0])

    got = ecu.decode()
    assert ecu.errors == [], ecu.errors
    assert [(f["status"], f["data"]) for f in got] == frames, got
    assert all(f["crc_ok"] for f in got), got
    assert all(abs(f["tick"] - 3 * US) < 1e-9 for f in got), got
    assert got[0]["pause"] == 12                       # pause before the queued frame 2
    assert cap.rx == [sent_crc4(d) for _, d in frames], cap.rx


# ---------------------------------------------------------------- SDI-12
def test_sdi12_address_query():
    """SDI-12 sensor (address 0) answers the address query "?!" with "0<CR><LF>".
    No sigrok decoder speaks SDI-12, so the Sdi12Datalogger model (break >= 12 ms,
    marking, 1200 baud inverted 7E1, timing rules of SDI-12 v1.4) is the referee;
    sigrok's uart decoder (7 bits, even parity, invert_rx) also checks every byte
    on the line. The RX FIFO holds the command characters as received (inverted
    wire bits, parity flag 0)."""
    b = Bench(dict(source=fw("sdi12_sensor"), period=50e6 / 2400,
                   pins=dict(out_base=0, out_count=1, set_base=0, set_count=1,
                             in_base=0, jmp_pin=0),
                   shift=dict(in_right=True, out_right=True),
                   own=[0], idle={0: 0},
                   tx=[ord("0"), ord("\r"), ord("\n") | 1 << 8]))
    crc_setup(b, 0x40, 1)                  # W=1, LSB, source IN: parity
    logger = Sdi12Datalogger(0, "?!")
    b.add_peer(logger)
    cycles = logger.cmd_end + int(10 * 1000 * US) + 3 * int(50e6 / 120) + 2000
    cap = b.run(cycles, capture=[0])

    uart = sigrok.decode(cap, "uart", {"rx": 0},
                         {"baudrate": 1200, "data_bits": 7, "parity": "even",
                          "invert_rx": "yes", "format": "ascii"}, "rx-data")
    perr = sigrok.decode(cap, "uart", {"rx": 0},
                         {"baudrate": 1200, "data_bits": 7, "parity": "even",
                          "invert_rx": "yes"}, "rx-parity-err")
    # the break decodes as a 0x00 character with a framing error: skip it
    chars = [a.text for a in uart if a.start > logger.wave[1][0]]
    assert chars == ["?", "!", "0", "[0D]", "[0A]"], texts(uart)
    assert perr == []

    def rx_char(w):
        assert w >> 8 == 0, hex(w)                            # parity OK
        return chr(~w & 0x7F)
    assert [rx_char(w) for w in cap.rx] == ["?", "!"]

    assert logger.text == "0\r\n" and all(ok for *_, ok in logger.rx), logger.rx
    delay_ms = (logger.rx[0][0] - logger.cmd_end) / (1000 * US)
    assert 8.33 <= delay_ms <= 15, delay_ms
    gaps = [b[0] - a[0] for a, b in zip(logger.rx, logger.rx[1:])]
    assert all(abs(g - 10 * 50e6 / 1200) < 2 for g in gaps), gaps


def test_sdi12_other_address_silent():
    """SDI-12: "1!" is for another sensor; the host answers 0 and the sensor
    stays off the line (the referee datalogger hears nothing for 12 ms, longer
    than the 8.33 ms marking plus a character)."""
    b = Bench(dict(source=fw("sdi12_sensor"), period=50e6 / 2400,
                   pins=dict(out_base=0, out_count=1, set_base=0, set_count=1,
                             in_base=0, jmp_pin=0),
                   shift=dict(in_right=True, out_right=True),
                   own=[0], idle={0: 0}, tx=[0]))
    crc_setup(b, 0x40, 1)
    logger = Sdi12Datalogger(0, "1!")
    b.add_peer(logger)
    cap = b.run(logger.cmd_end + 12 * 1000 * US, capture=[0])
    assert [chr(~w & 0x7F) for w in cap.rx] == ["1", "!"]
    assert logger.rx == []
    assert not any(cap.levels[0][logger.cmd_end:])           # never left marking
    assert (b.sys.eng[0].pin_oe & 1) == 0                     # line released
