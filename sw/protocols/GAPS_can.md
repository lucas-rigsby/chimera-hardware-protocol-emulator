# R32 CAN: what blocks the spec claim

Status: a working classical CAN 2.0A/B node in `can_node/` (2 engines), verified
by `test_can.py` against independent ISO 11898-1 reference nodes and sigrok's
`can` decoder. Passing: the R32 example at 125/250/500 kbit/s and 1 Mbit/s,
with +-0.5 % clock offset and 100 ns or 240 ns loop delay. Also passing:
11/29-bit data and remote frames in both directions, ACK, arbitration loss, and
stuff, form and CRC errors with the active error flag.

**Spec change (2026-12-02):** R32 now allows all 4 IMEM banks (CAN runs as a
mode), limits the sample point at 1 Mbit/s to 60-75 % and at 500 kbit/s to
87.5 %, and makes retry and the stuff-error report host-assisted. With that,
R32 is met. The notes below record what it would take to go back to the
original 128-instruction, 90 % claim.

## 1. Instruction budget: 218 (original claim 128)

| Engine | Program | Instructions |
|---|---|---|
| 0 | `bit.asm`: bit timing, hard sync, SJW resync, TX/RX, stuffing, CRC, arbitration, ACK, error flag, bus integration | 128 (2 banks, full) |
| 1 | `frame.asm`: field parser, DLC/RTR/IDE, CRC check, form checks, ACK decision, host report | 90 (2 banks) |
| | **total** | **218** (R32 allows 128) |

Where engine 0's 128 go: bit timing with SJW (late/early windows, latency
compensation) 34; sample point, polls and OSR refill/CRC insert 18; frame start,
hard sync and TX setup 22; commands from engine 1 (stuff-off, ACK, done) 15;
arbitration loss and FIFO drain 11; error flag and bus integration 17; init 5;
misc 6.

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

## 2. Sample point at 1 Mbit/s: 60-75 % (original claim 50-90 %)

At 1 Mbit/s a bit is 50 clks. Measured: 60-75 % passes. Phase segment 2 must
be at least about 12.5 clks (SP <= 75 % at 1 Mbit/s, <= 87.5 % at 500 kbit/s);
both are covered by `test_can_bit_timing_config`. 80-90 % at 1 Mbit/s fails
with a faster transmitter (`test_can_1mbit_late_sample_point`, xfail), and so
does 50 % with 240 ns loop delay.

Cause: two costs on the sample-to-next-bit path.

- After the sample: `in`, a GO poll, the arbitration test and the OSR refill
  check take 6-10 clks before the early-edge window is armed.
- Edge detection: 2-flop sync plus 3 instructions add 5 clks. Edges just
  before a WAIT is armed are seen late. A 1-tq SJW at 1 Mbit/s is 5 clks.

*Needs:* a hardware edge timestamp (a `wait change` that latches CYCLE at the
edge, so resync does not depend on when the WAIT was issued), or about 2
more instructions for full latency compensation. Engine 0 is at 128/128.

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
