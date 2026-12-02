# Gaps found writing the debug family (R28 JTAG, R29 SWD)

Both protocols fit comfortably: `jtag_controller` is 8 instructions and
`swd_host` is 54 of the 64 in a bank (R3). Both run at the R28/R29 maximum
of 6.25 MHz (8 clks per bit at CLKDIV 1). A slower clock is just a larger
CLKDIV. Nothing here blocks either requirement; these notes are for the next
spec review.

## 1. No "push if the ISR holds anything" (JTAG)

A JTAG command has N = 1–65 535 TCK cycles, and each cycle returns one TDO
bit. Autopush at 32 handles full words. At the end of the command, the
firmware has to push whatever is left. `push iffull` does nothing there, and
a plain `push` cannot tell an empty ISR from a partial one. So every command
returns floor(N/32) + 1 words. When N is a multiple of 32, the last word is
zero and wasted. In a partial word, the final N mod 32 bits sit at the top,
and the host shifts them down. Two ways to fix it:

- an `ifnotempty` qualifier on PUSH (isr_count > 0);
- or `in null, 32 − isr_count`.

**Cost:** one extra RX word per command, plus a shift on the host side. No
cycles are lost.

## 2. No parity primitive, and the CRC source is fixed per engine (SWD)

SWD needs three even-parity bits: the request parity (over APnDP, RnW and
A[3:2]), the write-data parity, and the read-data parity check. The R13 CRC
unit at width 1, LSB rule, POLY 1 computes parity, as the spec suggests. The
firmware uses it for the read check. It feeds the 32 data bits and the parity
bit, so CRCVAL = 1 flags the error, and `mov x, crc` moves it into the status
word.

CRCCFG.SOURCE is a host register, though, and it selects IN *or* OUT for the
whole program. With IN selected for the read check, the firmware cannot also
compute parity over the bits it sends. So **the host supplies the request
parity and the write-data parity** in the transfer header (bits [5] and [6]).

Ways to fix it:

- a per-instruction CRC enable (for example, a predecode bit);
- or letting `mov crc` select the source.

**Cost:** two host-computed bits. None in the cycle budget.

A related bench limit: the playground/bench `cfg` dict has no CRCCFG or
CRCPOLY keys. `test_debug.py` writes those registers through `bench.host.wr`
after building the bench. The `sw/proto` owners may want to add `crc` to the
cfg schema.

## 3. Turnaround needs a SET with both pindirs (SWD)

SWCLK uses the side-set and SWDIO uses the OUT window. Side-set targets either
pins or pindirs for every bit (EXECCTRL.SIDE_PINDIR is global), so turnaround
cannot ride on the side-set alongside SWCLK. The firmware uses a SET window of
GPIO0–1:

- `set pindirs, 3` drives SWDIO;
- `set pindirs, 1` releases it and keeps SWCLK an output;
- `set pins, 2|0` writes SWDIO, and the side-set wins on SWCLK.

This fits in the free half-cycle slots, so it costs no time. It is awkward
because each SET value must restate SWCLK's bit. A side-set that can mix
value and pindir bits would make it a one-liner. That is not worth an ISA
change.

## 4. No compare with an immediate (SWD ACK check)

Checking ACK = OK (wire `100`) takes three instructions: `mov x, ::isr`
(reverse, so OK = 4), then `set y, 4`, then `jmp x!=y`. RnW also lives in Y
until the ACK arrives, so the compare is duplicated in the read path and the
write path. That makes 2 more instructions. A `jmp x!=imm` form, or a
pattern-match JMP on the ISR, would save 3–4 instructions. That only matters
if the bank gets tight.

## 5. The 2-flop input synchronizer uses half the sampling margin

Inputs reach `in pins` 2 clks after the pad. At 6.25 MHz the half period is
4 clks. Both firmwares sample at the latest slot that keeps a 4/4 duty cycle.
Measured by delaying the peer models' responses until the tests failed (the
bench already adds 1 clk of reaction):

| Protocol | Extra target delay tolerated | Target clock-to-output budget |
|---|---|---|
| JTAG (TDO after TCK fall) | 2 clks | ≤ 60 ns |
| SWD (SWDIO after SWCLK rise) | 3 clks | ≤ 80 ns |

That suits on-board targets. Long cables or slow targets need CLKDIV 2
(3.125 MHz), which doubles every interval. An RTL option to sample with one
flop on chosen pins would get back 20 ns.

## 6. Throughput note (JTAG, firmware choice, not an ISA gap)

Host words carry interleaved (TMS, TDI) pairs, 16 TCK cycles per TX word. A
long DR scan keeps TMS at 0, so half of each word is padding. A TDI-only scan
command (TMS = 0 except on the last bit) would double the scan rate per host
word. There is plenty of room for it: 8 of 64 instructions are used. The host
interface rate (R2) decides whether that matters.

## 7. Referee limits (sigrok `swd`)

sigrok's decoder supports only a turnaround of 1 (the default DLCR.TURNROUND).
After WAIT or FAULT, it assumes ORUNDETECT = 0, so there is no data phase.
The tests stay inside that envelope. Overrun detection and longer
turnarounds are not refereed.
