"""R32 CAN 2.0A/B node: firmware can_node/bit.asm (engine 0) + can_node/frame.asm
(engine 1) on the cycle-exact ISS, on a wired-AND bus with independent ISO
11898-1 reference nodes (can_peers.py), each with its own clock offset and
transceiver loop delay.

Three referees must agree in every test: sigrok's `can` decoder on the bus
line, the chip's own RX FIFO report, and the reference nodes' views.

Run: python3 -m pytest -q sw/protocols/test_can.py
"""
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]

import can_peers as cp  # noqa: E402
from can_peers import CanBench, CanNode, Frame  # noqa: E402
from proto import sigrok  # noqa: E402

pytestmark = pytest.mark.skipif(not sigrok.available(), reason="sigrok-cli not installed")

RATES = [125_000, 250_000, 500_000, 1_000_000]
# loop delay = TXD->bus + bus->RXD in clks: 5 clks = 100 ns, 12 clks = 240 ns (R32)
DELAYS = {"100ns": (2, 3), "240ns": (6, 6)}


def settle(bn, *nodes):
    """Run until every reference node has integrated onto the idle bus."""
    while any(n.state != "idle" for n in nodes):
        bn.run(1)


def can_fields(bn, rate, sp=75):
    """sigrok's CAN decode of the bus line: (field annotations, warnings)."""
    anns = sigrok.decode(bn.capture(), "can", {"can_rx": 0},
                         {"nominal_bitrate": rate, "sample_point": sp})
    texts = [a.text for a in anns if a.text not in ("0", "1")]
    warn = [t for t in texts if "must" in t or "rror" in t or "nvalid" in t]
    return texts, warn


def sigrok_frames(texts):
    """Group sigrok field texts into frames: (id, [data bytes], ack)."""
    out, cur = [], None
    for t in texts:
        if t == "Start of frame":
            cur = dict(id=None, data=[], ack=None)
            out.append(cur)
        elif cur is None:
            continue
        elif t.startswith(("Identifier: ", "Full Identifier: ")):
            cur["id"] = int(t.split("(")[1].rstrip(")"), 16)
        elif t.startswith("Data byte"):
            cur["data"].append(int(t.split(": ")[1], 16))
        elif t.startswith("ACK slot"):
            cur["ack"] = t.endswith(": ACK")
        elif t.startswith("Remote transmission request"):
            cur["rtr"] = t.endswith("remote frame")
    return [(f["id"], bytes(f["data"]), f["ack"]) for f in out]


def sigrok_check(texts, frame, ack=True):
    """sigrok agrees with `frame`. sigrok's can decoder reads DLC data bytes
    even in a remote frame (ISO 11898-1: a remote frame has no data field), so
    for remote frames with DLC > 0 only the ID and RTR bit are compared."""
    if frame.rtr and frame.length:
        assert any(t.startswith(("Identifier: ", "Full Identifier: ")) and
                   f"({hex(frame.id)})" in t for t in texts), texts
        assert "Remote transmission request: remote frame" in texts, texts
        return
    assert sigrok_frames(texts) == [(frame.id, b"" if frame.rtr else frame.data, ack)], texts


def run_example(rate, offset, delay, sp=0.75, sjw=2, fw_bit=None):
    """R32 example: the chip sends 0x123 while node n sends 0x122 at the same
    time. Node m only listens. Returns (bench, n, m)."""
    n = CanNode("n", rate, offset=offset)
    m = CanNode("m", rate, offset=-offset)
    bn = CanBench(rate, [n, m], sp=sp, sjw=sjw, chip_delay=delay, node_delay=delay,
                  fw_bit=fw_bit)
    settle(bn, n, m)
    n.queue.append(Frame(0x122, b"\xAA\x55"))
    bn.send(Frame(0x123, b"\x01"))
    bn.run(bn.T * 260)
    return bn, n, m


def check_example(bn, n, m, rate):
    # chip: lost arbitration once, received 0x122 intact (and ACKed it), then
    # delivered 0x123 and saw the ACK
    assert [f for _, f in bn.flags_seen] == ["LOST"], bn.flags_seen
    got = [(f.get("id"), f.get("data"), f.get("acked"), f["code"]) for f in bn.frames]
    assert got == [(0x122, b"\xAA\x55", True, 0), (0x123, b"\x01", True, 0)], got
    # reference nodes
    assert n.sent == [Frame(0x122, b"\xAA\x55")] and n.errors == [], n.errors
    assert n.received == [Frame(0x123, b"\x01", dlc=1)]
    assert m.received == [Frame(0x122, b"\xAA\x55", dlc=2), Frame(0x123, b"\x01", dlc=1)]
    assert m.errors == []
    # sigrok
    texts, warn = can_fields(bn, rate)
    assert warn == [], warn
    assert sigrok_frames(texts) == [(0x122, b"\xAA\x55", True), (0x123, b"\x01", True)], texts


def test_can_r32_example():
    """R32 example at 500 kbit/s, +0.5 %/-0.5 % reference clocks, 240 ns loop
    delay: lose arbitration on the last ID bit, receive 0x122 intact, then win
    the bus and deliver 0x123 with ACK."""
    bn, n, m = run_example(500_000, 0.005, DELAYS["240ns"])
    check_example(bn, n, m, 500_000)
    # the arbitration was really simultaneous: the chip's SOF and n's SOF
    # are one bus bit (lost on bit 11 of the ID = bus bit 12 after SOF)
    lost_at = bn.flags_seen[0][0]
    sof = next(i for i, v in enumerate(bn.bus) if v == 0)
    assert 11 * bn.T < lost_at - sof < 13 * bn.T + 50, (lost_at, sof)


@pytest.mark.parametrize("delay", sorted(DELAYS))
@pytest.mark.parametrize("offset", [0.005, -0.005])
@pytest.mark.parametrize("rate", RATES)
def test_can_rates_offsets(rate, offset, delay):
    """R32: the example at 125/250/500 kbit/s and 1 Mbit/s, with the
    transmitting reference node +-0.5 % off the chip's clock (the listener the
    other way) and 100 ns or 240 ns transceiver loop delay."""
    bn, n, m = run_example(rate, offset, DELAYS[delay])
    check_example(bn, n, m, rate)


@pytest.mark.parametrize("frame", [
    Frame(0x1ABCDE5, b"\x12\x34\x56\x78\x9A\xBC\xDE\xF0", ext=True),
    Frame(0x0F0F0F0, ext=True, rtr=True, dlc=4),
    Frame(0x7EF, rtr=True, dlc=0),
    Frame(0x000, b""),
], ids=["ext-data8", "ext-remote", "std-remote", "std-dlc0"])
def test_can_tx_frame_kinds(frame):
    """R32: 11- and 29-bit IDs, data and remote frames sent by the chip at
    250 kbit/s, received by a reference node (which ACKs) and by sigrok."""
    rate = 250_000
    m = CanNode("m", rate, offset=0.005)
    bn = CanBench(rate, [m], chip_delay=(4, 4))
    settle(bn, m)
    bn.send(frame)
    bn.run(bn.T * 170)
    want = Frame(frame.id, frame.data, ext=frame.ext, rtr=frame.rtr, dlc=frame.length)
    assert m.received == [want] and m.errors == []
    got = bn.frames
    assert [(f["id"], f["ext"], f["rtr"], f["dlc"], f["acked"]) for f in got] == \
        [(frame.id, frame.ext, frame.rtr, frame.length, True)], got
    texts, warn = can_fields(bn, rate)
    if not (frame.rtr and frame.length):
        assert warn == [], warn
    sigrok_check(texts, frame)


@pytest.mark.parametrize("frame", [
    Frame(0x1ABCDE5, b"\x11\x22\x33", ext=True),
    Frame(0x155, rtr=True, dlc=8),
    Frame(0x2AA, b"\xFF\x00\xFF\x00\xFF\x00\xFF\x00"),
], ids=["ext-data3", "std-remote", "std-data8"])
def test_can_rx_frame_kinds(frame):
    """R32: the chip receives 11/29-bit data and remote frames from a reference
    node 0.5 % slow, ACKs them (the chip is the only receiver), and reports the
    fields; sigrok sees the chip's ACK."""
    rate = 500_000
    n = CanNode("n", rate, offset=0.005)
    bn = CanBench(rate, [n], chip_delay=(5, 6), node_delay=(5, 6))
    settle(bn, n)
    n.queue.append(frame)
    bn.run(bn.T * 170)
    assert n.sent == [frame] and n.errors == [] and n.acked == [True]
    got = bn.frames
    assert len(got) == 1 and got[0]["code"] == 0, got
    g = got[0]
    assert (g["id"], g["ext"], g["rtr"], g["dlc"], g["data"]) == \
        (frame.id, frame.ext, frame.rtr, frame.length, b"" if frame.rtr else frame.data)
    texts, warn = can_fields(bn, rate)
    if not (frame.rtr and frame.length):
        assert warn == [], warn
    sigrok_check(texts, frame)


@pytest.mark.parametrize("rate,sp,sjw", [
    (125_000, 0.5, 1), (125_000, 0.9, 4), (250_000, 0.875, 3),
    (500_000, 0.6, 4), (500_000, 0.875, 2), (1_000_000, 0.6, 1), (1_000_000, 0.75, 4),
])
def test_can_bit_timing_config(rate, sp, sjw):
    """R32: configurable sample point (50-90 %) and SJW (1-4 tq): the example
    passes with the chip set to these values (reference nodes stay at 75 %,
    SJW 2, +-0.5 %, 240 ns loop delay)."""
    bn, n, m = run_example(rate, -0.005, DELAYS["240ns"], sp=sp, sjw=sjw)
    check_example(bn, n, m, rate)


@pytest.mark.parametrize("kind,code,flag", [
    ("crc", 2, None), ("delim", 1, None), ("stuff", None, "SERR"),
])
def test_can_errors(kind, code, flag):
    """R32: a reference node sends one bad frame (wrong CRC, dominant CRC
    delimiter, six equal bits). The chip does not ACK it, sends an active
    error flag (6 dominant bits) and reports the error type: CRC and form
    errors in its status word, stuff errors through IRQ flag 6 (SERR). The
    next good frame is then received normally."""
    rate = 250_000
    n = CanNode("n", rate, offset=0.005, inject=kind)
    m = CanNode("m", rate, offset=-0.005, ack=False)     # m never ACKs, so ACK is ours
    bn = CanBench(rate, [n, m])
    settle(bn, n, m)
    n.queue += [Frame(0x321, b"\xDE\xAD"), Frame(0x0AB, b"\x42")]
    bn.run(bn.T * 260)
    codes = [f["code"] for f in bn.frames]
    if code is not None:
        assert codes[0] == code, bn.frames
    else:
        assert (flag in [f for _, f in bn.flags_seen]), bn.flags_seen
    good = [f for f in bn.frames if f["code"] == 0]
    assert [(f["id"], f["data"]) for f in good] == [(0x0AB, b"\x42")], bn.frames
    assert n.sent == [Frame(0x0AB, b"\x42")] and n.acked[-1] is True
    # an error flag: >= 6 dominant bits on the bus somewhere after the bad frame
    bus, T = bn.bus, bn.T
    longest = max(len(r) for r in "".join(map(str, bus)).split("1"))
    assert longest >= 6 * T - 2 * T // 10, longest / T
    # sigrok referees the broken frame: it is 0x321, it is flagged, and for
    # the CRC case nobody (the chip included) ACKed it. sigrok's decoder does
    # not model error frames, so it loses sync after one: the recovery frame
    # is refereed by the nodes and the chip's report above.
    texts, warn = can_fields(bn, rate)
    assert texts[1] == "Identifier: 801 (0x321)" and warn, texts[:12]
    if kind == "crc":
        assert "ACK slot: NACK" in texts[:12], texts[:12]


@pytest.mark.xfail(strict=True, reason="1 Mbit/s with phase segment 2 < 12.5 clks: GAPS_can.md")
@pytest.mark.parametrize("sp", [0.8, 0.9])
def test_can_1mbit_late_sample_point(sp):
    """R32 asks for sample points up to 90 %. At 1 Mbit/s (50 clks/bit) with a
    faster transmitter, 80 % and 90 % fail today: the post-sample work and the
    edge-detection latency do not fit phase segment 2 (GAPS_can.md)."""
    bn, n, m = run_example(1_000_000, -0.005, DELAYS["100ns"], sp=sp, sjw=2)
    check_example(bn, n, m, 1_000_000)


def test_can_teeth():
    """The tests above have teeth: firmware with resynchronization disabled
    (edges ignored) fails the R32 example under +-0.5 % clock offset, and with
    the ACK drive removed a frame the chip alone receives gets no ACK."""
    src = (HERE / "can_node" / "bit.asm").read_text()
    no_resync = src.replace("    jmp pin, t2e             ; dominant bit",
                            "    jmp t2b                  ; (mutant) dominant bit")
    no_resync = no_resync.replace("    wait 1 pattern, timeout  ; someone else's",
                                  "    wait 1 deadline          ; (mutant)")
    no_resync = no_resync.replace("    wait 1 pattern, timeout  ; a later edge",
                                  "    wait 1 deadline          ; (mutant)")
    assert no_resync != src
    bn, n, m = run_example(125_000, 0.005, DELAYS["240ns"], fw_bit=no_resync)
    with pytest.raises(AssertionError):
        check_example(bn, n, m, 125_000)
    no_ack = src.replace("    mov osr, ~y              ; ACK slot dominant",
                         "    nop                      ; (mutant)")
    assert no_ack != src
    n = CanNode("n", 500_000, offset=0.005)
    bn = CanBench(500_000, [n], fw_bit=no_ack)
    settle(bn, n)
    n.queue.append(Frame(0x155, b"\x01"))
    bn.run(bn.T * 120)
    assert n.acked[:1] == [False] and "ack" in n.errors    # the chip was the only receiver


def test_can_budget():
    """R32 budget is 2 engines and 128 instructions. The firmware uses 2
    engines; the instruction count is recorded here and the shortfall is
    itemized in GAPS_can.md."""
    bn = CanBench(500_000, chip=False)
    total = len(bn.p0.words) + len(bn.p1.words)
    assert len(bn.p0.words) <= 128 and len(bn.p1.words) <= 128
    print(f"CAN firmware: engine 0 {len(bn.p0.words)}, engine 1 {len(bn.p1.words)}, "
          f"total {total} instructions (R32 budget 128)")


@pytest.mark.xfail(strict=True, reason="R32 128-instruction budget not met: see GAPS_can.md")
def test_can_budget_r32():
    """R32: at most 128 instructions in total (fails today: GAPS_can.md)."""
    bn = CanBench(500_000, chip=False)
    assert len(bn.p0.words) + len(bn.p1.words) <= 128


# ---------------------------------------------------------------- LIN 2.x (bonus)
from can_peers import LinResponder, lin_checksum, lin_pid  # noqa: E402
from proto.bench import Bench  # noqa: E402

LIN_BAUD = 19_200


def lin_word(byte, brk=False, rx=False):
    return int(brk) | int(rx) << 1 | (byte & 0xFF) << 2


def lin_bench(tx, responder, fw=None):
    b = Bench(dict(source=fw or (HERE / "lin" / "firmware.asm").read_text(),
                   period=cp.CLK_HZ / LIN_BAUD / 2,
                   pins=dict(out_base=2, out_count=1, set_base=2, set_count=1, in_base=3),
                   own=[2], tx=tx))
    b.add_peer(responder)
    return b


# sigrok's lin decoder emits a frame's fields when the next break arrives,
# so every LIN test ends with one more break + sync.
LIN_TRAILER = [0x1 | 0x55 << 2]


def lin_decode(cap):
    anns = sigrok.decode(cap, "uart", {"rx": 2}, {"baudrate": LIN_BAUD},
                         stack=[("lin", {"version": 2})])
    return [a.text for a in anns if a.decoder.startswith("lin")]


@pytest.mark.parametrize("offset", [0.01, -0.01])
def test_lin_commander_publishes(offset):
    """LIN 2.x (bonus, backlog next to R32): the chip as commander sends break,
    sync, PID 0x10 and 3 data bytes with the enhanced checksum; a responder at
    +-1 % baud receives them; sigrok's uart+lin decoders and the chip's
    read-back bytes agree."""
    pid, data = lin_pid(0x10), b"\x11\x22\x33"
    tx = [lin_word(0x55, brk=True), lin_word(pid)] + [lin_word(d) for d in data]
    tx += [lin_word(lin_checksum(data, pid))] + LIN_TRAILER
    peer = LinResponder(2, 3, baud=LIN_BAUD, offset=offset, subscribe={0x10: 3})
    cap = lin_bench(tx, peer).run(int(cp.CLK_HZ / LIN_BAUD * 100), capture=[2, 3])
    assert peer.received == [(0x10, data, True)] and peer.errors == []
    want = [0x55, pid, *data, lin_checksum(data, pid)]
    assert cap.rx[:6] == [0x100 | b for b in want], [hex(w) for w in cap.rx]
    lin = lin_decode(cap)
    assert "Data: 0x11" in lin and "Data: 0x33" in lin, lin
    assert f"Checksum: 0x{lin_checksum(data, pid):02x}" in lin, lin


@pytest.mark.parametrize("offset", [0.01, -0.01])
def test_lin_commander_reads_responder(offset):
    """LIN 2.x: the chip sends the header for ID 0x22, then receives the
    responder's 2 data bytes and checksum (responder +-1 % baud)."""
    pid, data = lin_pid(0x22), b"\xA5\x5A"
    tx = [lin_word(0x55, brk=True), lin_word(pid)] + [lin_word(0xFF, rx=True)] * 3
    peer = LinResponder(2, 3, baud=LIN_BAUD, offset=offset, publish={0x22: data})
    cap = lin_bench(tx + LIN_TRAILER, peer).run(int(cp.CLK_HZ / LIN_BAUD * 95),
                                                 capture=[2, 3])
    assert peer.headers == [0x22] and peer.errors == []
    got = [w & 0xFF for w in cap.rx[:5]]
    assert got == [0x55, pid, *data, lin_checksum(data, pid)], [hex(w) for w in cap.rx]
    assert all(w & 0x100 for w in cap.rx[:5])             # stop bits ok
    lin = lin_decode(cap)
    assert "Data: 0xA5" in lin and f"Checksum: 0x{lin_checksum(data, pid):02X}" in lin, lin


def test_lin_teeth():
    """Without the break the responder never syncs, and sigrok sees no LIN frame."""
    src = (HERE / "lin" / "firmware.asm").read_text()
    mutant = src.replace("    set x, 26\n", "    set x, 6\n")       # 3-bit "break"
    assert mutant != src
    pid, data = lin_pid(0x10), b"\x11\x22\x33"
    tx = [lin_word(0x55, brk=True), lin_word(pid)] + [lin_word(d) for d in data]
    tx += [lin_word(lin_checksum(data, pid))]
    peer = LinResponder(2, 3, baud=LIN_BAUD, subscribe={0x10: 3})
    cap = lin_bench(tx, peer, fw=mutant).run(int(cp.CLK_HZ / LIN_BAUD * 75), capture=[2, 3])
    assert peer.received == []
