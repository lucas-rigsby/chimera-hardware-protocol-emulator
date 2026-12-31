# Serial family (R15–R19): ISA and harness gaps

Found while writing `uart_rx_fe`, `spi_controller_modes`, `spi_target`,
`i2c_controller_rw` and `i2c_target`. None of these blocks a requirement. Each
one is a margin or a limit worth a look before the RTL freezes.

## G1. SPI target: an input edge takes 4 clks to reach MISO (R17 margin)

**What.** A target can only change MISO after it sees the shift edge. The
2-flop sync costs 2 clks, the instruction after the `wait` costs 1, and the
output flop (R10) costs 1. So MISO changes 4 clks (80 ns) after SCK at the
pins.

**Effect.** At 4 MHz (6.25-clk half period) MISO is stable for 2–3 clks
(40–60 ns) before the sampling edge. R17 asks for ≥ 20 ns, so this passes.
The real limit is about 4.5 MHz.

**First bit, CPHA 0.** `wait 0 gpio CS`, then `pull noblock`, then `out`, so
MISO is valid 5 clks after CS# falls. The controller needs a CS# lead of at
least 6 clks (120 ns) for 20 ns of setup. The test uses one half period
(6 clks) and measures exactly 1 clk (20 ns), which is the tightest margin in
the family.

**What would help.** Any of:

- an `out pins` that fires on a pin edge (a wait+out fusion);
- side-set driven from OSR;
- an optional 1-flop sync on selected inputs.

Any one of these saves 1–2 clks.

## G2. SPI target: one word per CS# frame

**What.** The reply is pulled when CS# falls (`pull noblock`, so an empty TX
FIFO replies 0xFFFFFFFF). A second word inside one CS# assertion would need a
`pull` in the shift-edge path. That adds 1 clk to MISO on the word's first
bit, which leaves 1.25 clks (25 ns) at 4 MHz. Prefetching the next word
instead consumes a word even when the frame ends.

**Effect.** Frames are 8–32 bits, which matches R17's "CS-framed". Longer
frames would need autopull that does not stall, or a "pull if not empty, else
keep OSR" mode.

## G3. I2C target fills its bank: 63 of 64 instructions

**What.** `i2c_target` implements R19 completely in 63 instructions. The host
sees only the data bytes. It sees no marker for START, the address byte, R/W
or STOP, so it cannot tell transaction boundaries apart. Adding those markers
costs about 3–5 instructions.

**What would help.** Either give the target 2 banks (R3 allows it, at the cost
of an engine's bank), or add a conditional push primitive. Note also that a
`jmp` on a single ISR or OSR bit would replace the `mov x, isr` + `jmp !x`
pairs used 3 times.

## G4. I2C target: STOP and repeated START are checked at byte starts only

**What.** A START is detected from any state through `idle`. A STOP or
repeated START during a written byte is checked only at the byte's first bit.
That is where a conforming controller issues them, and the bit is checked by
polling with `jmp pattern` and `jmp pin` at 1–2 clks per poll.

**Effect.** A controller that aborts mid-byte with a STOP is seen only at the
next START. That is legal per the standard (a target may ignore STOP mid-byte
until the next START) but less forgiving than hardware.

**What would help.** A WAIT on "pin edge OR pattern" would let every bit
watch for STOP and START. Today only `wait change` comes close, and its SNAP
has no reset or load (G5).

## G5. `wait change` SNAP cannot be loaded

**What.** SNAP is set only when a `wait change` completes normally. Code that
mixes `wait change` with other waits must keep SNAP current by hand. For
example, `spi_target` loops `wait 1 change ; jmp pin` until CS# is high, then
does one extra `wait 1 change` after CS# falls, to avoid a spurious release.

**What would help.** A MOV into SNAP (`mov snap, pins` masked by PATMASK)
would remove 3 instructions and the reasoning about stale SNAP.

## G6. Tooling notes (not ISA)

These were worked around in the tests and left unchanged.

- `asm.assemble` parses the WAIT polarity with `_num`, so it cannot come from
  a `defines` value. That is why `spi_target` uses `wait change` (independent
  of CPOL) instead of `wait <CPOL> pin`. Side-set values do take defines,
  which is how `spi_controller_modes` gets its mode.
- The bench's `engine_regs` has no STATUS_SEL/STATUS_N fields.
  `spi_controller_modes` needs STATUS_N = 1, so the test sets EXECCTRL with a
  host write after `Bench()`.

## Cycles per bit used (CLKDIV 1.0)

| Firmware | Instructions | Per-bit cost | Fastest rate checked |
|---|---|---|---|
| `uart_tx` | 13 | 3 instr per bit, deadline paced | 3 Mbaud (16.67 clks/bit) |
| `uart_rx_fe` | 17 | 3 instr per bit; 3 clks from a stop bit back to hunting | 3 Mbaud ±3 %, frames back to back |
| `spi_controller_modes` | 13 | 8 clks per bit (4 instr) | 6.25 MHz |
| `spi_target` | 31 | 3 instr per half bit; MISO 4 clks after the edge | 4 MHz |
| `i2c_controller_rw` | 53 | 5u + ~4 clks per bit | 400 kHz (u = 22.5, or 23.5 in fast mode) |
| `i2c_target` | 63 | edge following | 400 kHz |
