# R32 CAN: what blocks the spec claim

Status: a working classical CAN 2.0A/B node in `can_node/` (2 engines), verified
by `test_can.py` against independent ISO 11898-1 reference nodes and sigrok's
`can` decoder. Passing: the R32 example at 125/250/500 kbit/s and 1 Mbit/s,
with +-0.5 % clock offset and 100 ns or 240 ns loop delay. Also passing:
11/29-bit data and remote frames in both directions, ACK, arbitration loss, and
stuff, form and CRC errors with the active error flag.

**Spec changes (2026-12-02):** R32 allows all 4 IMEM banks (CAN runs as a
mode) and makes retry and the stuff-error report host-assisted. R35 gained a
match stamp (`mov x, since`, isa.md §7) that dates the edge where the R24
pattern starts to match. CAN uses it for hard sync and resync, which lifted the
sample point to 50-90 % up to 500 kbit/s and 60-85 % at 1 Mbit/s. With that,
R32 is met. The notes below record what it would take to go back to the
original 128-instruction claim.

## 1. Instruction budget: 216 (original claim 128)

| Engine | Program | Instructions |
|---|---|---|
| 0 | `bit.asm`: bit timing, hard sync, SJW resync, TX/RX, stuffing, CRC, arbitration, ACK, error flag, bus integration | 127 (2 banks) |
| 1 | `frame.asm`: field parser, DLC/RTR/IDE, CRC check, form checks, ACK decision, host report | 89 (2 banks) |
| | **total** | **216** (original R32 claim 128) |

Engine 1 spends 2 instructions on every bit it reads (`pull` + `in osr, 1`),
plus a loop jump per field. About 45 of its 90 instructions are bit fetches.

Why the split costs so much:

- **The engine cannot see whether `in pins,1` discarded a stuff bit (R23).**
  The firmware can only count data bits if every accepted bit goes to another
  engine, using autopush threshold 1 and CHAIN. Hence 2 engines, and engine 1
  re-reads every bit. *Primitive that fixes it:* `jmp stuffed` (the last
  `in pins,1`/`out pins,1` was a stuff bit), or an `isr_count` test. With
  that, one engine can count fields itself. Estimate: a single-engine node in
  about 150 instructions.
- **CHAIN is one-way (e to e+1).** Engine 1 can only steer engine 0 with IRQ
  flags. Every command costs a poll (2 clks per bit) plus dispatch, and all 8
  shared IRQ flags are used. *Fix:* a 2-word mailbox or a CHAIN back-edge
  (e+1 to e).
- **Only X and Y.** No register is left for a copy of the first TX word, so
  arbitration retry is host-assisted (section 3). Bit-timing constants above
  255 clks need X or PERIOD, because `set` immediates are 8-bit.
  *Fix:* a 16-bit `set`, or `mov deadline+, imm`.
- **No compare or add.** DLC capping (9..15 become 8 bytes) and field lengths
  use loops and OSR tricks.

## 2. Sample point at 1 Mbit/s: 60-85 % (original claim 50-90 %)

At 1 Mbit/s a bit is 50 clks. Before the match stamp, resync timed edges by
when a WAIT released, and the post-sample work (6-10 clks) delayed that, so
only 60-75 % worked. Now:

- every resync and hard sync sets `mov deadline, ~since`: D comes from the
  cycle the edge was seen, not from when the firmware got there;
- the GO poll moved before the sample point (engine 1 raises GO within ~8
  clks of a sample, so it is set before the next bit's poll), and the
  recessive/dominant decision for phase segment 2 is made 3 clks after the
  sample.

What is left (measured, `test_can_1mbit_late_sample_point` xfail): 90 % at
1 Mbit/s leaves 5 clks (100 ns) for phase segment 2, less than the 100-240 ns
loop delay, and fails with a faster transmitter. 50 % at 1 Mbit/s with 240 ns
loop delay fails on the retried frame. Neither is a CiA-recommended setting
(75 % at 1 Mbit/s, 87.5 % below).

## 3. Host-assisted pieces

- **Retry after arbitration loss.** The firmware backs off as a receiver,
  drops the rest of the frame from its TX FIFO and raises IRQ flag 5 (LOST).
  The host re-queues the frame after the received frame's report. The
  firmware then waits for bus idle before its SOF, so the retry happens after
  bus idle as R32 asks, but the copy of the frame lives in the host.
- **Stuff-error report.** Engine 0 raises IRQ flag 6 (SERR) and sends the
  error flag. The host restarts engine 1, which is blocked mid-frame on
  `pull`, and records the error type.
- **Bit-rate configuration** comes from assembler defines (WS, WA, WB, WSE,
  LAT) plus PERIOD and X, computed by `can_peers.chip_timing`. The host
  assembles per configuration.

## Not implemented (outside the R32 text, but ISO 11898-1)

- Bit monitoring outside arbitration. A dominant bit where we sent recessive
  stops our transmission, but no bit error is flagged.
- ACK error (no ACK) raises no error flag. The host sees the ACK bit in the
  report.
- Overload frames.
- Error-passive behavior. R32 excludes fault confinement.
