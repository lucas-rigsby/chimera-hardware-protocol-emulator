"""Lighting and show protocols: WS2812 (NeoPixel), DMX512 and DALI transmitters.

Each firmware runs on the cycle-exact ISS (sw/iss). sigrok's third-party
decoders (rgb_led_ws281x, dmx512, dali) referee the decoded values, and every
critical interval is also measured from the capture (edge times are exact to
the clk, 20 ns) and checked against the standard's or datasheet's limits.
These are transmit-only links with no reply, so there is no RX FIFO or peer to
compare; sigrok's decode plus the timing checks are the whole verdict.

Each test has a `*_teeth` twin that breaks the firmware one way and checks
that the same check fails.

Run: python3 -m pytest -q sw/protocols/test_lighting.py
"""
import re
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from proto import sigrok  # noqa: E402
from proto.bench import CLK_HZ, G, Bench, Capture  # noqa: E402

pytestmark = pytest.mark.skipif(not sigrok.available(), reason="sigrok-cli not installed")

PIN = 8                     # uo_out[2], push-pull, always driven
NS = 1e9 / CLK_HZ           # 20 ns per clk
US = 1e6 / CLK_HZ


def fw(name: str) -> str:
    return (HERE / name / "firmware.asm").read_text()


def runs(levels):
    """[(start_clk, length_clks, level)] for every constant run in a capture.
    The first and last runs are truncated by the capture window."""
    out, start = [], 0
    for i in range(1, len(levels) + 1):
        if i == len(levels) or levels[i] != levels[start]:
            out.append((start, i - start, levels[start]))
            start = i
    return out


def within(name, v, lo, hi, unit):
    assert lo <= v <= hi, f"{name} = {v:.3f} {unit}, limit {lo}..{hi} {unit}"


# ================================================================ WS2812
WS_PERIOD = 15000                       # reset: 300 us
WS_CFG = dict(pins=dict(side_base=PIN), period=WS_PERIOD, own=[PIN],
              shift=dict(autopull=True, out_right=False, pull_thresh=24))
WS_COLORS = [(0xFF, 0x00, 0x00), (0x00, 0xFF, 0x00), (0x12, 0x34, 0x56), (0xA5, 0x0F, 0xC3)]


def no_limits(src):
    """Without its `.timing` lines, so that a broken program reaches the bus checks."""
    return re.sub(r"\n\.timing.*", "", src)


def ws_fw():
    """The delays are in slots: 20 clks high per half with 2- or 4-clk slots."""
    src = fw("ws2812_tx")
    if G == 4:
        for old, new in ((".define H 9 ", ".define H 4 "), (".define L 10", ".define L 4"),
                         ("mode=fast", "mode=normal"), ("bit, bit, 64, 66", "bit, bit, 64, 68")):
            assert old in src
            src = src.replace(old, new)
    return src


def ws_word(r, g, b):
    return g << 24 | r << 16 | b << 8


def check_ws2812(src):
    frames = [WS_COLORS, WS_COLORS[:2][::-1]]
    tx = []
    for f in frames:
        tx += [len(f)] + [ws_word(*c) for c in f]
    b = Bench(dict(WS_CFG, source=src, tx=tx))
    cap = b.run(45_000, capture=[PIN])
    lv = cap.levels[PIN]

    # sigrok: colors in RGB, one annotation per LED, one RESET per frame.
    rgb = [a.text for a in sigrok.decode(cap, "rgb_led_ws281x", {"din": PIN}, ann="rgb")]
    want = ["#%02x%02x%02x" % c for f in frames for c in f]
    assert rgb == want, rgb
    resets = sigrok.decode(cap, "rgb_led_ws281x", {"din": PIN}, ann="reset")
    assert len(resets) == len(frames), [(a.start, a.end) for a in resets]

    # Timing against the WS2812B datasheet: T0H 0.40, T1H 0.80, T0L 0.85,
    # T1L 0.45 us, each +-150 ns; reset low > 280 us (V5; older parts > 50 us).
    bits = [c for f in frames for c in f]
    expect = [(((g << 16 | r << 8 | bb) >> (23 - i)) & 1)
              for (r, g, bb) in bits for i in range(24)]
    rr = [r for r in runs(lv) if r[2] == 1]
    assert len(rr) == len(expect), (len(rr), len(expect))
    stats = {"T0H": [], "T1H": [], "T0L": [], "T1L": [], "RES": []}
    for k, ((s, n, _), bit) in enumerate(zip(rr, expect)):
        low = rr[k + 1][0] - (s + n) if k + 1 < len(rr) else len(lv) - (s + n)
        last_of_frame = (k + 1) % (24 * len(frames[0])) == 0 or k + 1 == len(rr)
        stats["T1H" if bit else "T0H"].append(n * NS)
        if low * US > 50:
            assert last_of_frame, f"early latch: {low * US:.1f} us low after bit {k}"
            stats["RES"].append(low * US)
        else:
            stats["T1L" if bit else "T0L"].append(low * NS)
    for name, nominal in (("T0H", 400), ("T1H", 800), ("T0L", 850), ("T1L", 450)):
        for v in stats[name]:
            within(name, v, nominal - 150, nominal + 150, "ns")
    # the capture ends inside the last reset; the first one is complete
    assert len(stats["RES"]) == len(frames), stats["RES"]
    within("reset", stats["RES"][0], 280, 1e9, "us")
    return stats


def test_ws2812_tx():
    """WS2812B: two frames (4 LEDs, then 2) in GRB order; sigrok decodes the RGB
    colors and one RESET per frame; every high/low time is in the datasheet band."""
    st = check_ws2812(ws_fw())
    print({k: (min(v), max(v)) for k, v in st.items() if v})


def test_ws2812_teeth():
    """A 1 held high for 32 clks (0.64 us) still decodes (sigrok's line is 0.625 us),
    but is under the datasheet's 0.65 us T1H minimum."""
    src = no_limits(ws_fw())
    bad = src.replace("jmp tail        side 1 [H]", f"jmp tail        side 1 [{12 // G - 1}]")
    assert bad != src
    with pytest.raises(AssertionError, match="T1H"):
        check_ws2812(bad)


def test_ws2812_teeth_order():
    """Swapping the bit sense (0 long, 1 short) is caught by sigrok's decode."""
    src = no_limits(ws_fw()).replace("jmp !x, zero", "jmp x--, zero")
    with pytest.raises(AssertionError):
        check_ws2812(src)


# ================================================================ DMX512
DMX_CFG = dict(period=200, own=[PIN], pins=dict(out_base=PIN, out_count=1, set_base=PIN, set_count=1),
               shift=dict(out_right=True, pull_thresh=32))
# 24 slots keeps break-to-break >= 1204 us (E1.11); the 3-slot packet leaves a
# half-used word in the FIFO to prove the next header realigns the OSR.
DMX_PACKETS = [[0x00, 0xFF, 0x80, 0x01, 0x55, 0xAA, 0x12, 0xED] + [17 * i for i in range(16)],
               [0x42, 0x24, 0x99]]


def dmx_words(slots, start_code=0):
    w = [start_code << 24 | len(slots)]
    for i in range(0, len(slots), 4):
        w.append(sum(v << (8 * j) for j, v in enumerate(slots[i:i + 4])))
    return w


def window(cap, lo, hi, pin=PIN):
    return Capture(levels={pin: cap.levels[pin][lo:hi]}, cycles=hi - lo)


def check_dmx(src):
    packets = DMX_PACKETS
    tx = [w for p in packets for w in dmx_words(p)]
    b = Bench(dict(DMX_CFG, source=src, tx=tx))
    cap = b.run(86_000, capture=[PIN])
    lv = cap.levels[PIN]
    rr = runs(lv)
    breaks = [(s, n) for s, n, v in rr if v == 0 and n * US > 60]
    assert len(breaks) == len(packets), breaks

    # sigrok's dmx512 (0.5.3) only looks for a new break after slot 512: a
    # shorter packet's break is read as a slot with a bad stop bit. So each
    # packet is decoded in its own window, cut in the (8 clk) mark before its break.
    bounds = [0] + [s - 2 for s, _ in breaks[1:]] + [len(lv)]
    for (lo, hi), slots in zip(zip(bounds, bounds[1:]), packets):
        anns = sigrok.decode(window(cap, lo, hi), "dmx512", {"dmx": PIN})
        texts = [a.text for a in anns]
        errors = [t for t in texts if "nvalid" in t]
        assert not errors, errors
        assert texts.count("Break") == 1 and texts.count("MAB") == 1, texts
        assert texts.count("Start code") == 1, texts
        data = [int(a.text.split("/")[0]) for a in
                sigrok.decode(window(cap, lo, hi), "dmx512", {"dmx": PIN}, ann="data")]
        assert data == [0] + slots, data

    # Timing against ANSI E1.11 (transmitter): break >= 92 us, MAB >= 12 us
    # (both < 1 s), bit time 4 us +-2 % (every edge on the grid, exact here),
    # mark between slots 0 .. 1 s, break to break >= 1204 us.
    edges = [s for s, _, _ in rr[1:]]                       # every edge time
    falls = [s for s, _, v in rr[1:] if v == 0]
    stats = {"break": [], "mab": [], "mtbs": [], "b2b": []}
    stats["b2b"] = [(b2[0] - b1[0]) * US for b1, b2 in zip(breaks, breaks[1:])]
    for (bs, bn), slots in zip(breaks, packets):
        stats["break"].append(bn * US)
        t0 = next(f for f in falls if f > bs + bn)          # start code's start bit
        stats["mab"].append((t0 - (bs + bn)) * US)
        for i, v in enumerate([0] + slots):
            # every edge inside a slot lies on the 4 us bit grid from its start bit
            for e in edges:
                if t0 < e < t0 + 2200:
                    assert (e - t0) % 200 == 0, f"edge {e - t0} clks into a slot: off grid"
            frame = [lv[t0 + 200 * j + 100] for j in range(11)]
            assert frame == [0] + [(v >> j) & 1 for j in range(8)] + [1, 1], (v, frame)
            if i == len(slots):
                break
            nxt = next(f for f in falls if f >= t0 + 2200)
            stats["mtbs"].append((nxt - (t0 + 2200)) * US)
            t0 = nxt
    for v in stats["break"]:
        within("break", v, 92, 1e6, "us")
    for v in stats["mab"]:
        within("MAB", v, 12, 1e6, "us")
    for v in stats["mtbs"]:
        within("mark between slots", v, 0, 1e6, "us")
    assert len(stats["mtbs"]) == sum(len(p) for p in packets), stats["mtbs"]
    for v in stats["b2b"]:
        within("break to break", v, 1204, 1e6, "us")
    return stats


def test_dmx512_tx():
    """DMX512: two packets (start code 0 + 24 slots, then 0 + 3 slots), 4 slots
    per host word; sigrok decodes Break, MAB, start code and every slot with no
    errors; break, MAB and bit grid meet E1.11."""
    st = check_dmx(fw("dmx512_tx"))
    print({k: (min(v), max(v)) for k, v in st.items() if v})


def test_dmx512_teeth():
    """An 88.02 us break satisfies sigrok (> 88 us) but not E1.11's 92 us minimum."""
    src = no_limits(fw("dmx512_tx"))
    bad = src.replace("set x, 43", "set x, 21")
    assert bad != src
    with pytest.raises(AssertionError, match="break"):
        check_dmx(bad)


# ================================================================ DALI
TE = CLK_HZ / 2400                                           # half bit: 20833.33 clks
DALI_CFG = dict(period=TE, own=[PIN], pins=dict(out_base=PIN, out_count=1, set_base=PIN, set_count=1),
                shift=dict(out_right=False))
DALI_FRAMES = [0xFE80, 0x0390]    # broadcast DAPC 0x80; short address 1, QUERY STATUS (0x90)


def check_dali(src, frames=DALI_FRAMES):
    # 1 Te = 20833 clks and the ISS runs ~30k clk/s, so every frame costs ~25 s:
    # two frames are the fewest that show the settling time.
    n = len(frames)
    b = Bench(dict(DALI_CFG, source=src, tx=frames))
    cap = b.run(int(TE * (34 * n + 33 * (n - 1) + 4)) + 50 * G, capture=[PIN])     # + start-up slots
    lv = cap.levels[PIN]

    rr = runs(lv)
    assert rr[0][1] < 10, "the line must go to idle (high) right after reset"
    # Decode from the first idle-high clk: the output flop's reset value (0) for
    # the clk before the firmware's first `set` looks like a bus edge to sigrok.
    anns = sigrok.decode(window(cap, rr[1][0], len(lv)), "dali", {"dali": PIN})
    raw = [a.text for a in anns if a.text.startswith("Raw data")]
    want = [f"Raw data: {(f >> s) & 0xFF:02X}" for f in frames for s in (8, 0)]
    assert raw == want, raw
    addr = [a.text for a in anns if a.text.startswith(("BROADCAST", "Short address"))]
    assert addr == ["BROADCAST", "Short address: 1"][:n], addr

    # Timing against IEC 62386-101 (transmitter): half bit Te = 416.67 us
    # +-10 % (375-458 us), a double-length run 2 Te +-10 %; after the last data
    # bit, at least 4 Te of idle (stop condition), and 13.5 ms minimum to the
    # next forward frame (priority 1 settling window: 13.5-14.7 ms).
    te = TE * US
    # frame starts: falling edges after >= 4 Te idle, or after the first idle
    # run (the output flop resets to 0, so the capture opens with 1 clk low)
    starts = [s for k, (s, n_, v) in enumerate(rr) if v == 0 and k > 0
              and (rr[k - 1][0] <= 2 * G or rr[k - 1][1] * US > 4 * te)]
    assert len(starts) == n, starts
    stats = {"Te": [], "2Te": [], "settle": []}
    for k, t0 in enumerate(starts):
        t_end = t0 + 34 * TE                                # start bit + 16 bits
        for s, ln, v in rr:
            if t0 <= s and s + ln <= t_end + G:
                stats["Te" if ln * US < 1.5 * te else "2Te"].append(ln * US)
        if k + 1 < n:
            stats["settle"].append((starts[k + 1] - t_end) * US)
        else:
            idle = len(lv) - t_end
            assert all(lv[int(t_end) + G + 1:]) and idle * US >= 4 * te - 1, "stop condition"
    for v in stats["Te"]:
        within("Te", v, 0.9 * te, 1.1 * te, "us")
    for v in stats["2Te"]:
        within("2Te", v, 1.8 * te, 2.2 * te, "us")
    for v in stats["settle"]:
        within("settling", v, 13_500, 14_700, "us")
    return stats


def test_dali_tx():
    """DALI: two forward frames (start bit, 16 bits, stop); sigrok decodes each
    address and data byte; every half bit, double half bit and the settling time
    between frames meet IEC 62386-101."""
    st = check_dali(fw("dali_tx"))
    print({k: (min(v), max(v)) for k, v in st.items() if v})


def test_dali_teeth():
    """Sending each bit the wrong way round (1 as high-then-low) is caught by
    sigrok: the start bit no longer matches the data bits' phase."""
    bad = fw("dali_tx").replace("mov pins, ~x ", "mov pins, x  ").replace(
        "mov pins, x             ; second", "mov pins, ~x            ; second")
    assert bad != fw("dali_tx")
    with pytest.raises(AssertionError, match="Raw data"):
        check_dali(bad, frames=[0x0390])
