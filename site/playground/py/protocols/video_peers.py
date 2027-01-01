"""A VGA monitor model for 640x480 at 60 Hz, written from the published timing, not from the
firmware. In pixel clocks: a line is 800 (sync 96, back porch 48, picture 640, front porch 16);
a frame is 525 lines (sync 2, back porch 33, picture 480, front porch 10); both syncs are low.
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from proto.bench import CLK_HZ, Peer  # noqa: E402

LINE_HZ = 25.175e6 / 800
WIDTH, HEIGHT = 640, 480
LEFT, TOP = 96 + 48, 2 + 33


def pack(picture: list[str]) -> list[int]:
    """DMEM words of a 160-wide picture of '#' and '.', as vga_pixels reads it (bottom row first)."""
    words = []
    for row in reversed(picture):
        bits = "".join("01"[c == "#"] for c in row.ljust(160, ".")[:160])
        words += [int(bits[i:i + 32], 2) for i in range(0, 160, 32)]
    return words


class VgaMonitor(Peer):
    """Locks to the sync edges, samples 640 pixels a line at its own pixel clock (1/800 of the
    last line) and reports sync that is off, and light outside the picture."""

    def __init__(self, hsync, vsync, video, phase=0.5):
        """phase: where in a pixel it samples, the "phase" setting of a real monitor."""
        self.phase = phase
        self.h, self.v, self.video = hsync, vsync, video
        self.ph = self.pv = 0               # the chip's outputs are low until the program starts
        self.pixel = CLK_HZ / LINE_HZ / 800
        self.start = self.line = self.sync_lines = None
        self.x, self.next, self.row = 0, 0.0, 0
        self.lines: list[int] = []          # picture lines: 640 bits each, leftmost on top
        self.frames = 0
        self.line_clks: set[int] = set()
        self.errors: list[str] = []

    def error(self, text):
        if len(self.errors) < 20:
            self.errors.append(f"line {self.line}: {text}")

    def step(self, cycle, levels):
        h, v, lit = levels >> self.h & 1, levels >> self.v & 1, levels >> self.video & 1
        if self.ph and not h:
            self._line(cycle, v)
        elif h and not self.ph and self.start is not None:
            if abs((cycle - self.start) / self.pixel - 96) > 2:
                self.error(f"HSYNC is {cycle - self.start} clks")
        if v and not self.pv and self.line is not None and self.line != 2:
            self.error("VSYNC is not 2 lines")
        self.ph, self.pv = h, v
        if self.line is None:
            return {}
        if TOP <= self.line < TOP + HEIGHT and self.x < WIDTH:
            while self.x < WIDTH and cycle >= self.next:
                self.row = self.row << 1 | lit
                self.x += 1
                self.next = self.start + (LEFT + self.x + self.phase) * self.pixel
            if self.x == WIDTH:
                self.lines.append(self.row)
        if lit and not (TOP <= self.line < TOP + HEIGHT
                        and LEFT - 1 <= (cycle - self.start) / self.pixel <= LEFT + WIDTH + 1):
            self.error("light outside the picture")
        return {}

    def _line(self, cycle, v):
        if self.start is not None:
            n = cycle - self.start
            self.line_clks.add(n)
            self.pixel = n / 800
            if abs(CLK_HZ / n / LINE_HZ - 1) > 0.01:
                self.error(f"line rate {CLK_HZ / n:.0f} Hz")
        if self.pv and not v:                       # VSYNC falls: line 0 of a frame
            if self.line is not None:
                self.frames += 1
                if self.line != 524:
                    self.error(f"frame of {self.line + 1} lines")
            self.line = 0
        elif self.line is not None:
            self.line += 1
        self.start, self.x, self.row = cycle, 0, 0
        self.next = cycle + (LEFT + self.phase) * self.pixel
