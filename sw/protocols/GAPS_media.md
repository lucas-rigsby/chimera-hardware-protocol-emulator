# ISA gaps found by the IR and media corpus

Firmware: `nec_ir_tx`, `nec_ir_tx_carrier`, `nec_ir_rx`, `rc5_tx`, `i2s_tx`,
`midi_out`, `cec_initiator`. Tests: `test_media.py`. All of them work; these
notes say what cost instructions, registers or exactness, and what would help.

| Firmware | Instructions | Clks per bit (or unit) |
|---|---|---|
| nec_ir_tx | 42 | 28 125 (562.5 us unit) |
| nec_ir_tx_carrier | 59 | 657.89 per carrier half (38 kHz) |
| nec_ir_rx | 37 | measured from edges, threshold 84 375 |
| rc5_tx | 21 | 44 450 (889 us half bit) |
| i2s_tx | 23 | 8.14 per BCLK half (3.072 MHz) |
| midi_out | 17 | 1 600 (31 250 baud) |
| cec_initiator | 37 | 7 500 (0.15 ms unit) |

## G1. `mov deadline, null` makes the first interval one clk short

`mov deadline, null` sets D := CYCLE. The `wait 1 deadline+` that follows runs
in the next clk, finds D already reached, completes, and sets D := D + PERIOD.
The first edge is at CYCLE + 2, but the next WAIT releases at CYCLE + PERIOD,
so the first interval is PERIOD − 1 clks. The tests caught this on every
transmitter (a 9 ms AGC burst of 449 999 clks, an RC-5 half bit and a MIDI
start bit one clk short).

Workaround in every firmware here: `set x, k` then `mov deadline, x`, where k
is the number of clks until the first WAIT runs. This costs one instruction
and needs a free register at that point (`uart_tx` does the same with Y = 2).

What would help: define `mov deadline, null` as D := CYCLE + 1, or add
`set deadline, <imm>` (D := CYCLE + imm), which needs no scratch register.

## G2. Exact edges need the edge on the instruction right after the WAIT

An edge is exactly D + 1 only if the instruction that makes it directly
follows the `wait deadline+`. A `wait` / `jmp x--` loop puts the JMP there,
so an N-unit interval followed by an edge needs:

- N − 1 loop passes, then a separate final `wait`, then the edge instruction
  (one extra instruction for each interval); or
- the edge as a side-set on the JMP (only when every pass sets the same level).

Before this was fixed, NEC frames had edges 1–3 clks off nominal, depending on
the path taken through the code.

`rc5_tx` avoids the problem by first Manchester-encoding the 14 bits into 28
half bits (in the ISR, then the OSR). The send loop is then
`wait; out pins, 1; jmp x--`.

What would help: a repeat count on `wait deadline+`, so the instruction
releases after n periods (`wait 16 deadline+`). That replaces every
`set x` / `wait` / `jmp x--` interval loop with one instruction, and the next
instruction is the edge.

## G3. One PERIOD per engine: the carrier and the NEC unit share a time base

`nec_ir_tx_carrier` makes the 38 kHz carrier from PERIOD = half a carrier cycle
(657.89 clks). The NEC unit is therefore a whole number of half cycles: 21
cycles is 552.6 us (−1.75 %), and 21.5 cycles would end a burst on a high
half. A real 38 kHz NEC remote has the same constraint, and sigrok and the
receiver model accept it, but the unit cannot be both exact and carrier-locked.

The interval loops also need two counters, because 8 units is 336 halves and
`set` takes only 8 bits. Y counts units and X counts halves.

What would help: a second period register (`wait deadline2+`), or G2's repeat
count.

## G4. No subroutines: the carrier firmware inlines its loops (59 of 64)

The carrier burst loop appears 3 times (AGC, bit, stop) and the space loop 3
times (AGC space, bit space, gap). A `mov pc, <reg>` return needs a free
register for the return address, and none is free: X and Y are the counters,
the OSR holds the frame bits, and the ISR holds the repeat flag.

The firmware also uses 50 % duty instead of the usual 1/3. A 1/3 duty needs 6
instructions per carrier cycle instead of 4, which would not fit.

What would help: G2's repeat count. Failing that, a 1-entry link register
(`jmp call` / `ret`).

## G5. Two scratch registers: constants are parked in the OSR and the ISR

- `nec_ir_rx` keeps its decision threshold T (84 375 clks, wider than `set`'s 8
  bits) in the OSR for the whole run. This works because `mov deadline+, osr`
  reads the OSR without shifting it.
- X holds all ones (`mov x, ~null`), so that `in x, 1` can shift in a 1 bit.
  There is no `in <imm>` and no way to shift in the TIMEOUT flag.
- `nec_ir_tx_carrier` keeps the repeat flag in the ISR (`mov isr, y` /
  `mov x, isr`).

What would help: `in timeout, 1`, or `set isr`/`in` with an immediate bit.
Either one frees X in every pulse-width decoder.

## G6. Pulse classification works well with `wait ... timeout` (no gap, a note)

`nec_ir_rx` classifies spaces with no compare instruction. At each mark start
it sets D = now + T and runs `wait 1 pin`, then `wait 0 pin, timeout`. The
TIMEOUT flag is the bit: the next mark either came before T or it did not.
The same pattern checks the AGC burst (at least 4T long) and tells a frame
from a repeat code (space shorter than 2T). Generalized: one decision costs
one deadline, one WAIT with timeout and one `jmp timeout`.

## G7. uo_out leaves reset low

GPIO8–13 are always driven, and their reset value is 0. An idle-high line on
these pins (UART, MIDI) falls at reset and rises at the first `set pins, 1`,
a few clks after enable. A MIDI or UART receiver that is already listening can
take that pulse as the start of a start bit. The IR transmitters avoid the
problem because their LED drive idles low.

What would help: a reset value for each uo_out pin, or putting idle-high
outputs on uio pins with an external pull-up (open drain).

## G8. I2S: no exact MCLK, and BCLK halves alternate 8 and 9 clks

At 48 kHz with 64 fs, half a BCLK is 8.138 clks. With fractional PERIOD the
halves are 8 or 9 clks: BCLK has ±1 clk (20 ns) of jitter and averages exactly
48.000 kHz. That is fine for an I2S receiver, which samples on edges. A codec
that needs a 256 fs MCLK (12.288 MHz) cannot get one from 50 MHz, because a
50 MHz engine only has clks every 20 ns.

`test_media.py` checks that SD and WS change only on BCLK falling edges.
sigrok's i2s decoder samples WS at the same instant as BCLK rises, so a WS
edge that arrives one half late (on the rising edge) would still decode. A
mutation test showed this.

## G9. CEC: bus-free time and arbitration are left to the host

`cec_initiator` returns the bus level sampled at 1.05 ms for all 10 bits of
each block. The host compares the 8 data bits with what it sent (arbitration
loss) and reads the ACK bit (inverted for broadcast).

The firmware does not do three things:
- measure signal-free time before a start bit (5–7 bit periods since the last
  bus activity);
- abort a block when it loses arbitration;
- stop the frame after a NACK. The rest of the frame is already in the TX
  FIFO, so stopping would need a FIFO flush or a per-block abort flag.

Measuring signal-free time needs `wait change` with a timeout of 7 × 2.4 ms,
restarted at every edge. That fits in instructions (R35) but needs a third
register.

## G10. Tooling: the ISS is about 30 us per clk

One NEC frame is 5.4 M clks, and a plain `Bench` run of it takes about 3
minutes. `media_peers.FastBench` skips clks in which a stalled WAIT (or a
blocking PULL with the host out of words) provably changes nothing. It stops
2 clks before the deadline and 2 clks before the next event any peer declares.
`test_fastbench_*` checks it bit for bit against the plain bench: levels, RX
words, ISS state and statistics, on MIDI, on a CEC frame with a peer ACK, and
on NEC RX with WAIT timeouts. The CEC and NEC runs are scaled to 1/50 time
so that the plain run stays short.

Doing the same inside `sw/iss` would make every long-bit protocol cheap to test.
