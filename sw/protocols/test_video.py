"""VGA 640x480: vga_sync and vga_pixels on two engines, against a monitor model.

sigrok has no VGA decoder, so the monitor in video_peers.py is the referee. It knows the
published timing and sees only the three pins.

Run: python3 -m pytest -q sw/protocols/test_video.py
"""
import re
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

from asm.asm import assemble  # noqa: E402
from iss.iss import ENG_BASE, SLOT_CLKS as G, Host, System  # noqa: E402
from proto.bench import engine_regs  # noqa: E402
from video_peers import VgaMonitor, pack  # noqa: E402

LINE = 1600
HSYNC, VSYNC, VIDEO = 8, 9, 10
PHASE = 0.5 if G == 4 else 1.5          # the monitor's setting for a picture 1 or 3 clks late
PICTURE = (HERE / "vga_pixels/picture.txt").read_text().split()
SYNC = dict(period=LINE, clkdiv=4, pins=dict(set_base=HSYNC, set_count=2), own=[HSYNC, VSYNC])
PIXELS = dict(period=LINE, clkdiv=4, own=[VIDEO],
              pins=dict(out_base=VIDEO, out_count=1, set_base=VIDEO, set_count=1),
              shift=dict(autopull=True, out_right=False, pull_thresh=32, dmem_pull=True))


def fw(name):
    return (HERE / name / "firmware.asm").read_text()


def show(lines, sync=None, pixels=None, more=(), picture=PICTURE, wait=0):
    """Run `lines` lines. `more` adds (cfg, TX words) for engines 2 and 3. Returns the
    monitor and the output pins on every clk."""
    s = System()
    h = Host(s)
    if G == 2:
        h.fast_mode()
    cfgs = [dict(SYNC, source=sync or fw("vga_sync")), dict(PIXELS, source=pixels or fw("vga_pixels")),
            *(c for c, _ in more)]
    h.wr(0x0B, 0b0101)                                  # both DMEM banks -> engine 1
    for a, w in enumerate((pack(picture) + [0xAAAAAAAA] * 1024)[:1024]):
        s.host_write_dmem(a, w)
        s.step()
    owner = {}
    for e, c in enumerate(cfgs):
        r = engine_regs(c)
        h.load(e, assemble(c["source"], origin=64 * e), execctrl=r["execctrl"],
               shiftctrl=r["shiftctrl"], pinctrl=r["pinctrl"], clkdiv=r["clkdiv"])
        h.wr(ENG_BASE(e) + 12, r["period"])
        owner.update({g: e for g in c["own"]})
    h.own(owner)
    for _ in range(wait):
        s.step()
    h.wr(0x00, (1 << len(cfgs)) - 1)
    queue = [(e, w) for e, (_, tx) in enumerate(more, 2) for w in tx]
    mon, pins = VgaMonitor(HSYNC, VSYNC, VIDEO, phase=PHASE), []
    for c in range(lines * LINE):
        for i, (e, w) in enumerate(queue):
            if not s.tx[e].full:
                s.host_tx_push(e, w)
                del queue[i]
                break
        s.step()
        pins.append(s.out_q)
        mon.step(c, s.out_q)
    return mon, pins


def want(row):
    """A picture row as the monitor sees it: 640 bits, every pixel 4 wide."""
    return int("".join("01"[c == "#"] * 4 for c in PICTURE[row]), 2)


def check(mon, rows):
    assert mon.errors == [], mon.errors
    assert mon.line_clks == {LINE}
    assert mon.lines[:4 * rows] == [want(r) for r in range(rows) for _ in range(4)]


def test_vga_first_rows():
    """R34 VGA: two rows of the picture, each on four lines, and every sync pulse."""
    mon, _ = show(35 + 8 + 1)
    check(mon, 2)


def test_vga_frame():
    """R34 VGA: a whole frame and the start of the next. All 307,200 pixels are right, the
    frame is 525 lines, and nothing is lit outside the picture."""
    mon, _ = show(525 + 2)
    check(mon, 120)
    assert len(mon.lines) == 480 and mon.frames == 1


def picture_offset(wait):
    """Clks from HSYNC falling to the first lit pixel, beyond the standard's 144 pixel clocks."""
    _, pins = show(3, pixels=fw("vga_pixels").replace("set x, 34 ", "set x, 0 "), wait=wait)
    hs = [c for c, (a, b) in enumerate(zip(pins, pins[1:]), 1) if a & ~b & 1 << HSYNC][1]
    return next(c for c, p in enumerate(pins) if p >> VIDEO & 1) - hs - 2 * 144


def test_vga_enable_moment():
    """The picture sits in the same place whichever engine's turn comes first after the host
    enables them: vga_pixels starts on vga_sync's IRQ flag."""
    assert {picture_offset(w) for w in range(4)} == ({1} if G == 4 else {1, 3})


@pytest.mark.skipif(G == 2, reason="fast mode has two engines")
def test_vga_with_sound_and_serial():
    """R9, R34: the same picture on every clk while engine 2 plays 48 kHz I2S and engine 3
    sends a UART text."""
    i2s = dict(source=fw("i2s_tx"), period=8 + 35 / 256, own=[11, 12, 13],
               pins=dict(out_base=11, out_count=1, side_base=12),
               shift=dict(autopull=True, out_right=False, pull_thresh=32))
    uart = dict(source=fw("uart_tx"), period=434 + 7 / 256, own=[0],
                pins=dict(out_base=0, out_count=1, set_base=0, set_count=1))
    quiet = [(dict(c, source="here: jmp here\n" + "nop\n" * (len(assemble(c["source"]).words) - 1)), [])
             for c in (i2s, uart)]
    busy = [(i2s, [30] + [0x12345600 * k & 0xFFFFFF00 for k in range(1, 200)]), (uart, list(b"Chimera"))]
    mon, pins = show(35 + 5, more=busy)
    check(mon, 1)
    mask = 1 << HSYNC | 1 << VSYNC | 1 << VIDEO
    _, alone = show(35 + 5, more=quiet)
    assert [p & mask for p in pins] == [p & mask for p in alone]
    assert len({p >> 11 & 7 for p in pins}) == 8 and len({p & 1 for p in pins}) == 2


@pytest.mark.parametrize("part,old,new,why", [
    ("sync", "nop [15]\nback", "nop [5]\nback", "HSYNC is"),
    ("sync", "set y, 1\n", "set y, 2\n", "VSYNC"),
    ("pixels", "set x, 159\npx1", "set x, 170\npx1", "light outside"),
    ("pixels", "mov dptr, y\n    wait 1 deadline+\n    set x, 159\npx2", "wait 1 deadline+\n    set x, 159\npx2", None)])
def test_vga_teeth(part, old, new, why):
    """A short HSYNC, a long VSYNC, a line that is too wide and a row that is not repeated are
    all caught."""
    src = re.sub(r"\n\.timing.*", "", fw(f"vga_{part}"))
    assert src.count(old) == 1
    mon, _ = show(35 + 4 + 1, **{part: src.replace(old, new)})
    if why:
        assert any(why in e for e in mon.errors), mon.errors
    else:
        assert mon.lines[:4] != [want(0)] * 4
