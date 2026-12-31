#!/usr/bin/env python3
"""Draw the write-up's figures: python3 tools/figures.py  (writes docs/figures/*.svg)

drift.svg plots edges measured in the reference model, not a formula.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "sw"))
from iss.iss import ENG_BASE, _sys_with      # noqa: E402

INK, DIM, RULE, BG = "#191919", "#666666", "#dddddd", "#ffffff"
BLUE, ORANGE, TINT = "#257de0", "#f47230", "#cce3fd"
FONT = "font-family='Helvetica Neue,Helvetica,Arial,sans-serif'"


def text(x, y, s, size=13, fill=INK, anchor="start", weight=400):
    return (f"<text x='{x:.1f}' y='{y:.1f}' font-size='{size}' fill='{fill}' text-anchor='{anchor}' "
            f"font-weight='{weight}'>{s}</text>")


def svg(name, w, h, body):
    out = (f"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 {w} {h}' width='{w}' height='{h}' {FONT}>"
           f"<rect width='{w}' height='{h}' fill='{BG}'/>" + "".join(body) + "</svg>\n")
    (ROOT / "docs/figures" / name).write_text(out)


# ---------------------------------------------------------------- timing error against bit number
IDEAL = 50e6 / 115200                       # clks per bit
BITS = 1000


def deadline_edges():
    """Clk of each release of `wait 1 deadline+`, one per bit, as the test of R12 measures it."""
    s, h, _ = _sys_with("mov deadline, null\nloop: wait 1 deadline+\njmp loop")
    h.wr(ENG_BASE(0) + 12, 434 << 8 | 7)
    h.wr(0x00, 1)
    rel = []
    while len(rel) <= BITS:
        pc = s.eng[0].pc
        s.step()
        if pc == 1 and s.eng[0].pc == 2:
            rel.append(s.cycle - 1)
    return rel


def drift():
    e = deadline_edges()
    dl = [((t - e[0]) - n * IDEAL) * 20 for n, t in enumerate(e)]          # ns
    L, R, T, B, W, H = 64, 170, 56, 44, 760, 340
    lo, hi = -700, 200
    X = lambda n: L + n / BITS * (W - L - R)
    Y = lambda v: T + (hi - v) / (hi - lo) * (H - T - B)
    b = [text(16, 26, "Edge error over 1,000 bits at 115,200 baud", 15, weight=600)]
    for v in range(-600, 201, 200):
        b.append(f"<line x1='{L}' x2='{W - R}' y1='{Y(v):.1f}' y2='{Y(v):.1f}' stroke='{INK if v == 0 else RULE}'/>")
        b.append(text(L - 8, Y(v) + 4, f"{v} ns".replace("-", "−"), 12, DIM, "end"))
    for n in range(0, BITS + 1, 250):
        b.append(text(X(n), H - 22, f"{n:,}", 12, DIM, "middle"))
    b.append(text(X(BITS / 2), H - 5, "bit", 12, DIM, "middle"))
    top, bot = [], []                       # envelope of the measured error, 10 bits at a time
    for i in range(0, BITS, 10):
        seg = dl[i:i + 11]
        top.append(f"{X(i + 5):.1f},{Y(max(seg)):.1f}")
        bot.append(f"{X(i + 5):.1f},{Y(min(seg)):.1f}")
    b.append(f"<polygon points='{' '.join(top + bot[::-1])}' fill='{BLUE}'/>")
    end = (434 - IDEAL) * BITS * 20
    b.append(f"<line x1='{X(0):.1f}' y1='{Y(0):.1f}' x2='{X(BITS):.1f}' y2='{Y(end):.1f}' stroke='{ORANGE}' "
             "stroke-width='2'/>")
    b += [text(W - R + 10, Y(max(dl)) + 2, "Deadlines", 13, weight=600),
          text(W - R + 10, Y(max(dl)) + 18, f"{min(dl):.0f} to {max(dl):.0f} ns, no drift".replace("-", "−"), 12, DIM),
          text(W - R + 10, Y(end) + 0, "Counting 434 clks", 13, weight=600),
          text(W - R + 10, Y(end) + 16, f"{end:.0f} ns and growing".replace("-", "−"), 12, DIM)]
    svg("drift.svg", W, H, b)
    print(f"deadline error {min(dl):.1f} .. {max(dl):.1f} ns; counting {end:.1f} ns")


# ---------------------------------------------------------------- block diagram
def box(x, y, w, h, title, sub="", fill=BG):
    b = [f"<rect x='{x}' y='{y}' width='{w}' height='{h}' fill='{fill}' stroke='{INK}'/>"]
    lines = [s for s in sub.split("|") if s]
    y0 = y + h / 2 + 5 - 8 * len(lines)
    b.append(text(x + w / 2, y0, title, 14, anchor="middle", weight=600))
    b += [text(x + w / 2, y0 + 17 + 16 * i, s, 12, DIM, "middle") for i, s in enumerate(lines)]
    return "".join(b)


def wire(points, both=False):
    p = " ".join(f"{x},{y}" for x, y in points)
    return (f"<polyline points='{p}' fill='none' stroke='{INK}' stroke-width='1.5' marker-end='url(#a)'"
            + (" marker-start='url(#a)'" if both else "") + "/>")


def blocks():
    b = ["<defs><marker id='a' viewBox='0 0 8 8' refX='8' refY='4' markerWidth='7' markerHeight='7' "
         f"orient='auto-start-reverse'><path d='M0,0L8,4L0,8z' fill='{INK}'/></marker></defs>"]
    b.append(box(16, 130, 110, 70, "Host SPI", "registers|and memory"))
    b.append(box(190, 16, 150, 62, "Program memory", "4 × 64 instructions"))
    b.append(box(420, 16, 150, 62, "Data memory", "2 × 512 words"))
    b.append(box(190, 252, 150, 62, "FIFOs", "8 words per engine"))
    b.append(box(420, 252, 150, 62, "Pins", "19 GPIO"))
    b.append(f"<rect x='190' y='112' width='380' height='106' fill='{TINT}' stroke='{INK}'/>")
    b.append(text(204, 132, "Engine state", 12, DIM))
    for i in range(4):
        b.append(box(204 + i * 42, 142, 36, 60, str(i)))
    b.append(box(420, 130, 136, 72, "Datapath", "shifters, CRC,|stuffing, deadlines"))
    b += [wire([(372, 163), (420, 163)], True), text(396, 153, "turns", 12, DIM, "middle"),
          wire([(265, 78), (265, 112)]), wire([(495, 78), (495, 112)], True),
          wire([(265, 252), (265, 218)], True), wire([(495, 252), (495, 218)], True),
          wire([(126, 165), (190, 165)], True),
          wire([(71, 130), (71, 47), (190, 47)], True), wire([(71, 200), (71, 283), (190, 283)], True)]
    svg("blocks.svg", 586, 330, b)


if __name__ == "__main__":
    drift()
    blocks()
