# Video family: findings (VGA 640x480)

Written after the `rtl-freeze` tag, so nothing here can change the RTL. These are the
limits a user of the firmware should know.

- **Only simulated.** The referee is a monitor model written from the published timing. No
  real monitor has shown the picture yet.
- **0.7 % slow.** A line is 1600 clks, which makes the pixel clock 25.0 MHz where the
  standard says 25.175 MHz. A PERIOD of 1588 in both programs gives the right line rate
  (31.49 kHz), but then the picture is 0.7 % too wide for the line. That setting is untested.
- **Detail is 160 x 120, black and white.** One pixel takes two turns (`out`, `jmp x--`), and a
  picture of 600 words fills more than half of the data memory. More detail or gray levels
  would not fit.
- **The picture is still while it shows.** The host cannot write data memory that an
  enabled engine owns (R7), so a new picture means stopping `vga_pixels`.
- **No add instruction.** The row pointer counts down with five `jmp y--`, so the picture is
  stored bottom row first.
- **Two engines need a handshake.** Engines enabled by one CTRL write start in the order
  their turns come up, so either program could be first. `vga_pixels` waits for an IRQ flag
  from `vga_sync`, which puts the picture in the same place every time in normal mode. In
  fast mode it can still move by 2 clks, which is one VGA pixel.
