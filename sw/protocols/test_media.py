"""IR remote and media protocols, refereed by sigrok (ir_nec, ir_rc5, i2s,
uart + midi, cec). Each test asserts three views that must agree: sigrok's
decode of the resolved pins, the engine's FIFO results, and the peer model's
view. Peer models live in media_peers.py and follow the protocol standards.

IR and CEC bit times are milliseconds, so these tests use `FastBench`, which
skips clks in which a stalled WAIT provably changes nothing. Its equivalence to
the plain `Bench` is itself tested here (`test_fastbench_*`).

Run: python3 -m pytest -q sw/protocols/test_media.py
"""
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from asm.asm import assemble  # noqa: E402
from media_peers import (CecFollower, FastBench, I2SReceiver, NecReceiver,  # noqa: E402
                         Rc5Receiver, UartSink, Waveform, iss_state, midi_parse,
                         nec_frame_bits, nec_waveform, rc5_word, us)
from proto import sigrok  # noqa: E402
from proto.bench import G  # noqa: E402

pytestmark = pytest.mark.skipif(not sigrok.available(), reason="sigrok-cli not installed")


def fw(name: str) -> str:
    return (HERE / name / "firmware.asm").read_text()


def texts(anns):
    return [a.text for a in anns]


def edges(cap, pin):
    lv = cap.levels[pin]
    return [c for c in range(1, cap.cycles) if lv[c] != lv[c - 1]]


# ================================================================ NEC IR
NEC_TX_CFG = dict(period=28125, pins=dict(side_base=8),
                  shift=dict(out_right=True, in_right=True), own=[8])


def nec_fields(anns):
    return [t for t in texts(anns)
            if t.startswith(("Address", "Command", "Repeat code", "Leader code"))]


def run_nec_tx(words, ms):
    b = FastBench(dict(NEC_TX_CFG, source=fw("nec_ir_tx"), tx=words))
    rx = NecReceiver(8, active_low=False)
    b.add_peer(rx)
    cap = b.run(us(ms * 1000), capture=[8])
    return cap, rx


def test_nec_tx_frame_and_repeat():
    """NEC TX: address 0x04, command 0x08, then a repeat code. sigrok's ir_nec
    reads the leader, all four bytes (inverses made by the firmware) and the
    repeat code; the peer receiver gets the same frame."""
    cap, rx = run_nec_tx([0x08 << 8 | 0x04, 1 << 16], 108 + 20)
    got = nec_fields(sigrok.decode(cap, "ir_nec", {"ir": 8}, {"polarity": "active-high"}))
    assert got == ["Leader code", "Address: 0x04", "Address#: 0xFB", "Command: 0x08",
                   "Command#: 0xF7", "Repeat code"], got
    assert rx.got == [("frame", nec_frame_bits(0x04, 0x08)), ("repeat",)], rx.got
    assert rx.errors == []


def test_nec_tx_timing():
    """NEC TX edge timing to the clk: 9 ms AGC, 4.5 ms space, 562.5 us marks,
    and the 108 ms frame period."""
    cap, _ = run_nec_tx([0xC3 << 8 | 0x5A, 0xC3 << 8 | 0x5A], 108 + 70)
    e = edges(cap, 8)
    assert cap.levels[8][e[0]] == 1
    t0 = e[0]
    assert e[1] - t0 == us(9000), e[1] - t0                 # AGC burst
    assert e[2] - e[1] == us(4500)                          # space
    marks = [e[i + 1] - e[i] for i in range(2, 2 + 2 * 33, 2)]
    assert all(abs(m - us(562.5)) < G for m in marks), set(marks)      # slot grid
    spaces = sorted({e[i + 1] - e[i] for i in range(3, 2 + 2 * 32, 2)})
    assert all(min(abs(s - us(562.5)), abs(s - us(1687.5))) < G for s in spaces), spaces
    t1 = e[2 + 2 * 33]                                      # second frame's AGC edge
    assert abs((t1 - t0) - us(108000)) <= 20 * G, t1 - t0       # 108 ms (+ pull/setup clks)


def test_nec_tx_carrier_38k():
    """NEC TX with the 38 kHz carrier made in firmware (LED driven directly).
    sigrok's ir_nec with carrier detection (cd_freq = 38 kHz) and a
    demodulating receiver model both read address 0x86, command 0x05 and a
    repeat code; the carrier is 38.000 kHz at 50 % duty."""
    b = FastBench(dict(NEC_TX_CFG, period=657 + 229 / 256, source=fw("nec_ir_tx_carrier"),
                       tx=[0x05 << 8 | 0x86, 1 << 16]))
    rx = NecReceiver(8, active_low=False, carrier_hz=38_000)
    b.add_peer(rx)
    cap = b.run(us(108_000 + 20_000), capture=[8])
    got = nec_fields(sigrok.decode(cap, "ir_nec", {"ir": 8},
                                   {"polarity": "active-high", "cd_freq": 38000}))
    assert got == ["Leader code", "Address: 0x86", "Address#: 0x79", "Command: 0x05",
                   "Command#: 0xFA", "Repeat code"], got
    assert rx.got == [("frame", nec_frame_bits(0x86, 0x05)), ("repeat",)], rx.got
    rises = [c for c in edges(cap, 8) if cap.levels[8][c] == 1]
    burst = rises[:21 * 16]                                  # the AGC burst
    periods = {burst[i + 1] - burst[i] for i in range(len(burst) - 1)}
    assert periods <= {1316 - G, 1316}, periods             # 38.000 kHz on average
    highs = {c2 - c1 for c1, c2 in zip(rises[:50], [c for c in edges(cap, 8)
                                                     if cap.levels[8][c] == 0][:50])}
    assert highs <= {656, 656 + G}, highs                        # 50 % duty


def nec_rx_bench(frames, ms):
    b = FastBench(dict(source=fw("nec_ir_rx"), pins=dict(in_base=14),
                       shift=dict(in_right=True), tx=[84375]))
    b.add_peer(Waveform(14, nec_waveform(frames, start_us=1000)))
    return b, b.run(us(ms * 1000), capture=[14])


def test_nec_rx_frame_and_repeat():
    """NEC RX: a peer remote sends address 0x10, command 0x2A, a repeat code and
    then address 0xFF, command 0x00. The RX FIFO holds both frames as sent and
    0 for the repeat; sigrok reads the same from the pin."""
    f1, f2 = nec_frame_bits(0x10, 0x2A), nec_frame_bits(0xFF, 0x00)
    b, cap = nec_rx_bench([f1, None, f2], 3 * 108 - 30)
    assert cap.rx == [f1, 0, f2], [hex(w) for w in cap.rx]
    got = nec_fields(sigrok.decode(cap, "ir_nec", {"ir": 14}))
    assert got == ["Leader code", "Address: 0x10", "Address#: 0xEF", "Command: 0x2A",
                   "Command#: 0xD5", "Repeat code", "Leader code", "Address: 0xFF",
                   "Address#: 0x00", "Command: 0x00", "Command#: 0xFF"], got


def test_nec_rx_ignores_short_burst():
    """NEC RX: a 2 ms noise burst is not an AGC burst and pushes nothing; the
    frame after it still decodes."""
    f = nec_frame_bits(0x01, 0x02)
    segs = [(us(500), 0), (us(2500), 1)] + nec_waveform([f], start_us=10_000)
    b = FastBench(dict(source=fw("nec_ir_rx"), pins=dict(in_base=14),
                       shift=dict(in_right=True), tx=[84375]))
    b.add_peer(Waveform(14, segs))
    cap = b.run(us(90_000), capture=[14])
    assert cap.rx == [f], [hex(w) for w in cap.rx]


# ================================================================ RC-5
RC5_CFG = dict(period=44450, pins=dict(set_base=8, set_count=1, out_base=8, out_count=1),
               shift=dict(out_right=False, in_right=False), own=[8])


def rc5_fields(anns):
    return [t for t in texts(anns) if t.startswith(("Address", "Command", "Togglebit"))]


def test_rc5_tx_two_frames():
    """RC-5 TX: system 0 command 16, then system 20 command 53 with the toggle
    bit flipped. sigrok's ir_rc5 and the peer Manchester decoder agree."""
    w1, w2 = rc5_word(0, 16, 0), rc5_word(20, 53, 1)
    b = FastBench(dict(RC5_CFG, source=fw("rc5_tx"), tx=[w1, w2]))
    rx = Rc5Receiver(8, active_low=False)
    b.add_peer(rx)
    cap = b.run(us(113_778 + 30_000), capture=[8])
    got = rc5_fields(sigrok.decode(cap, "ir_rc5", {"ir": 8}, {"polarity": "active-high"}))
    assert [g.split(" (")[0] for g in got] == [
        "Togglebit: 0", "Address: 0", "Command: 16",
        "Togglebit: 1", "Address: 20", "Command: 53"], got
    assert rx.got == [w1, w2], [bin(w) for w in rx.got]


def test_rc5_tx_timing():
    """RC-5 TX: every edge of a frame is on the 889 us half-bit grid, within a slot,
    and frames repeat at 128 half bits (113.778 ms) plus the encode clks."""
    w = rc5_word(5, 0x2A, 0)
    b = FastBench(dict(RC5_CFG, source=fw("rc5_tx"), tx=[w, w]))
    cap = b.run(us(113_778 + 30_000), capture=[8])
    e = edges(cap, 8)
    half = 44450
    t0 = e[0] - half                       # S1's first half has no burst
    first = [t for t in e if t - t0 <= 28 * half]
    assert len(first) >= 14 and all(min((t - t0) % half, (t0 - t) % half) < G for t in first), \
        [(t - t0) / half for t in first]
    t1 = [t for t in e if t - t0 > 28 * half][0] - half
    assert 0 <= (t1 - t0) - 128 * half <= 100 * G, (t1 - t0) - 128 * half


# ================================================================ I2S
def i2s_cfg(slot_bits, period, samples):
    return dict(source=fw("i2s_tx"), period=period,
                pins=dict(out_base=8, out_count=1, side_base=9),
                shift=dict(autopull=True, out_right=False, pull_thresh=slot_bits),
                own=[8, 9, 10], tx=[slot_bits - 2] + samples)


def assert_i2s_edges(cap):
    """I2S: the transmitter changes SD and WS only on BCLK falling edges, so the
    receiver has half a BCLK of setup and hold around its rising-edge sample."""
    bclk_fall = {c for c in edges(cap, 9) if cap.levels[9][c] == 0}
    for pin in (8, 10):
        late = [c for c in edges(cap, pin) if c not in bclk_fall]
        assert not late, f"GPIO{pin} changes away from a BCLK falling edge at {late[:5]}"


def test_i2s_tx_24bit_48k():
    """I2S TX, 24-bit audio in 32-bit slots, 48 kHz (BCLK 3.072 MHz): three
    stereo frames. sigrok's i2s, the peer codec and the frame rate agree."""
    pairs = [(0x123456, 0xABCDEF), (0x7FFFFF, 0x800000), (0x000001, 0xFFFFFE)]
    words = [v << 8 for p in pairs for v in p]
    b = FastBench(i2s_cfg(32, 8 + 35 / 256, words))
    codec = I2SReceiver(bclk=9, ws=10, sd=8)
    b.add_peer(codec)
    cap = b.run(3 * 1042 + 200, capture=[8, 9, 10])
    anns = sigrok.decode(cap, "i2s", {"sck": 9, "ws": 10, "sd": 8})
    data = [t for t in texts(anns) if t.startswith(("Left channel", "Right channel"))]
    want = [f"{ch} channel: {v << 8:08x}" for p in pairs for ch, v in zip(("Left", "Right"), p)]
    assert data == want, data
    assert not [t for t in texts(anns) if "expected" in t], texts(anns)
    assert codec.got == [(i % 2, w, 32) for i, w in enumerate(words)], codec.got
    # frame rate: WS falling edges (start of each left word) 1/48 kHz apart
    ws_fall = [c for c in edges(cap, 10) if cap.levels[10][c] == 0]
    gaps = [ws_fall[i + 1] - ws_fall[i] for i in range(len(ws_fall) - 1)]
    assert gaps and all(1042 - G <= g <= 1040 + G for g in gaps), gaps
    assert_i2s_edges(cap)


def test_i2s_tx_16bit():
    """I2S TX, 16-bit slots (BCLK = 32 fs = 1.536 MHz): sigrok reads 16-bit words."""
    pairs = [(0x1234, 0xFEDC), (0x0F0F, 0x8001)]
    words = [v << 16 for p in pairs for v in p]
    b = FastBench(i2s_cfg(16, 16 + 71 / 256, words))
    codec = I2SReceiver(bclk=9, ws=10, sd=8)
    b.add_peer(codec)
    cap = b.run(2 * 1042 + 200, capture=[8, 9, 10])
    anns = texts(sigrok.decode(cap, "i2s", {"sck": 9, "ws": 10, "sd": 8}))
    data = [t for t in anns if t.startswith(("Left channel", "Right channel"))]
    assert data == [f"{ch} channel: {v:08x}" for p in pairs
                    for ch, v in zip(("Left", "Right"), p)], data
    assert not [t for t in anns if "expected" in t], anns
    assert codec.got == [(i % 2, w >> 16, 16) for i, w in enumerate(words)], codec.got
    assert_i2s_edges(cap)


# ================================================================ MIDI
def midi_word(*msg):
    w = len(msg)
    for i, byte in enumerate(msg):
        w |= byte << (8 * (i + 1))
    return w


MIDI_MSGS = [(0x90, 0x3C, 0x64),          # Note On, channel 1, C4, velocity 100
             (0x3E, 0x64),                # running status: Note On D4
             (0x80, 0x3C, 0x40),          # Note Off C4
             (0x90, 0x3E, 0x00)]          # Note On velocity 0 = Note Off D4


def midi_bench(msgs, fast=True):
    b = FastBench(dict(source=fw("midi_out"), period=1600,
                       pins=dict(set_base=8, set_count=1, out_base=8, out_count=1),
                       shift=dict(out_right=True), own=[8],
                       tx=[midi_word(*m) for m in msgs]), fast=fast)
    sink = UartSink(8, 31250)
    b.add_peer(sink)
    nbytes = sum(len(m) for m in msgs)
    return b, sink, b.run(nbytes * 16000 + 4000, capture=[8])


def test_midi_out_notes():
    """MIDI OUT at 31 250 baud: Note On/Off with running status. sigrok's uart
    decoder with midi stacked names every message; the peer MIDI input parses
    the same channel messages."""
    b, sink, cap = midi_bench(MIDI_MSGS)
    raw = [int(t, 16) for t in texts(sigrok.decode(cap, "uart", {"rx": 8},
                                                   {"baudrate": 31250}, "rx-data"))]
    flat = [x for m in MIDI_MSGS for x in m]
    assert raw == flat, raw
    midi = texts(sigrok.decode(cap, "uart", {"rx": 8}, {"baudrate": 31250},
                               "text-verbose", stack=[("midi", {})]))
    assert len(midi) == 4, midi
    assert "note on" in midi[0].lower() and "C4" in midi[0] and "100" in midi[0], midi
    assert "note on" in midi[1].lower() and "D4" in midi[1], midi
    assert "note off" in midi[2].lower() and "C4" in midi[2], midi
    assert "D4" in midi[3], midi
    assert sink.got == flat and sink.errors == []
    assert midi_parse(sink.got) == [(0x90, 0, 0x3C, 0x64), (0x90, 0, 0x3E, 0x64),
                                    (0x80, 0, 0x3C, 0x40), (0x80, 0, 0x3E, 0x00)]


def test_midi_out_baud():
    """MIDI OUT: every bit is exactly 1600 clks (32 us, 31 250 baud)."""
    b, sink, cap = midi_bench([(0x90, 0x55, 0x2A)])
    e = edges(cap, 8)[1:]                  # [0]: uo_out leaves reset low, then idles high
    assert len(e) >= 5 and all((t - e[0]) % 1600 == 0 for t in e), \
        [(t - e[0]) / 1600 for t in e]


# ================================================================ HDMI-CEC
CEC_CFG = dict(period=7500, pins=dict(set_base=0, set_count=1, in_base=0),
               shift=dict(out_right=False, in_right=False, pull_thresh=11), own=[0])


def cec_word(byte, eom, start=False):
    return int(start) << 31 | (byte & 0xFF) << 23 | int(eom) << 22 | 1 << 21


def cec_frame(data):
    return [cec_word(b, i == len(data) - 1, start=(i == 0)) for i, b in enumerate(data)]


def cec_bench(data, follower_addr, ms, fast=True):
    b = FastBench(dict(CEC_CFG, source=fw("cec_initiator"), tx=cec_frame(data)), fast=fast)
    f = CecFollower(0, follower_addr)
    b.add_peer(f)
    return b, f, b.run(us(ms * 1000), capture=[0])


def test_cec_frame_acked():
    """HDMI-CEC: Playback 1 (4) tells the TV (0) User Control Pressed, Volume
    Up: 40:44:41. The follower ACKs every block; sigrok's cec decoder reads the
    frame and the ACKs, the RX FIFO reads back each byte with ACK = 0."""
    data = [0x40, 0x44, 0x41]
    b, f, cap = cec_bench(data, 0, 4.5 + 3 * 24 + 5)
    anns = texts(sigrok.decode(cap, "cec", {"cec": 0}))
    assert "40:44:41" in anns, anns
    assert anns.count("ACK") == 3 and "NACK" not in anns, anns
    assert [a for a in anns if a.startswith("HDR")][0].endswith("R: ACK"), anns
    assert f.frames == [data] and f.eoms == [0, 0, 1] and f.errors == []
    assert cap.rx == [d << 2 | int(i == 2) << 1 | 0 for i, d in enumerate(data)], \
        [bin(w) for w in cap.rx]


def test_cec_poll_nack():
    """HDMI-CEC: a polling message (header only, 0x4F... here 0x45 to absent
    device 5) is not acknowledged: sigrok reports NACK and the RX word's ACK
    bit is 1."""
    b, f, cap = cec_bench([0x45], 0, 4.5 + 24 + 5)
    anns = texts(sigrok.decode(cap, "cec", {"cec": 0}))
    assert "NACK" in anns and "ACK" not in anns, anns
    assert cap.rx == [0x45 << 2 | 1 << 1 | 1], [bin(w) for w in cap.rx]
    assert f.frames == [[0x45]]


def test_cec_timing():
    """HDMI-CEC: start bit low 3.75 ms and period 4.5 ms; data "1" low 0.6 ms,
    "0" low 1.5 ms, bit period 2.4 ms."""
    b, f, cap = cec_bench([0x40, 0x0F], 0, 4.5 + 2 * 24 + 5)   # 0x0F: 0s then 1s
    e = edges(cap, 0)
    falls = [c for c in e if cap.levels[0][c] == 0]
    rises = [c for c in e if cap.levels[0][c] == 1]
    ms = lambda n: n * 1000 / 50e6                                    # noqa: E731
    assert abs(ms(rises[0] - falls[0]) - 3.75) < 0.001
    assert abs(ms(falls[1] - falls[0]) - 4.5) < 0.001
    lows = {round(ms(r - fl), 2) for fl, r in zip(falls[1:20], rises[1:20])}
    assert lows == {0.6, 1.5}, lows
    periods = {round(ms(falls[i + 1] - falls[i]), 2) for i in range(1, 19)}
    assert periods == {2.4}, periods


# ================================================================ FastBench
def _same(a, b):
    assert a[2].cycles == b[2].cycles
    for g in a[2].levels:
        assert bytes(a[2].levels[g]) == bytes(b[2].levels[g]), f"levels differ on GPIO{g}"
    assert a[2].rx == b[2].rx
    assert iss_state(a[0]) == iss_state(b[0])
    assert a[2].stats == b[2].stats


def test_fastbench_equals_bench_midi():
    """FastBench skips clks only when nothing can change: on a whole MIDI run the
    pins, RX FIFO, ISS state and statistics equal the plain bench's, clk for clk."""
    fast = midi_bench(MIDI_MSGS[:2])
    plain = midi_bench(MIDI_MSGS[:2], fast=False)
    assert fast[0].skipped > 0.9 * fast[2].cycles
    _same(fast, plain)


def test_fastbench_equals_bench_cec():
    """Same check with an open-drain peer that drives the bus (the CEC ACK) and
    with RX pushes. A plain run of 50 ms of CEC would take minutes, so this runs
    the same firmware 50 times faster (PERIOD 150) against a follower scaled
    to match: two blocks, both ACKed."""
    runs = []
    for fast in (True, False):
        b = FastBench(dict(CEC_CFG, period=150, source=fw("cec_initiator"),
                           tx=cec_frame([0x40, 0x44])), fast=fast)
        f = CecFollower(0, 0, scale=50)
        b.add_peer(f)
        runs.append((b, f, b.run(us((4.5 + 2 * 24 + 2) * 1000 / 50), capture=[0])))
    assert runs[0][0].skipped > 0.8 * runs[0][2].cycles
    assert runs[0][1].frames == [[0x40, 0x44]]
    assert runs[0][2].rx == [0x40 << 2, 0x44 << 2 | 2]
    _same(*runs)


def test_fastbench_equals_bench_nec_rx():
    """Same check on a WAIT with the timeout bit (NEC RX) against a waveform peer,
    a frame and a repeat code, run 50 times faster (T scaled to match)."""
    f = nec_frame_bits(0x10, 0x2A)
    segs = nec_waveform([f, None], start_us=200, scale=50)
    cfg = dict(source=fw("nec_ir_rx"), pins=dict(in_base=14), shift=dict(in_right=True),
               tx=[84375 // 50])
    runs = []
    for fast in (True, False):
        b = FastBench(dict(cfg), fast=fast)
        b.add_peer(Waveform(14, segs))
        runs.append((b, None, b.run(us((200 + 108_000 + 15_000) / 50), capture=[14])))
    assert runs[0][2].rx == [f, 0]
    assert runs[0][0].skipped > 0.8 * runs[0][2].cycles
    _same(*runs)


def test_firmware_fits_bank():
    """R3: every media firmware fits in one 64-instruction bank."""
    for name in ("nec_ir_tx", "nec_ir_tx_carrier", "nec_ir_rx", "rc5_tx", "i2s_tx", "midi_out", "cec_initiator"):
        assert len(assemble(fw(name)).words) <= 64, name
