# ISA review: findings from the protocol corpus

Seven firmware families (30 programs, `sw/protocols/`) were written against
the v3 ISA (`docs/isa.md`) without changing it. Each family recorded what the
ISA made hard in `sw/protocols/GAPS_<family>.md`. This file merges those notes
into one list, so the ISA can be judged as a whole before the engine-core RTL
freezes it.

**Status (2026-12-02):** ISA v4 resolves findings 3, 5, 9 and 14 (the R35
match stamp, `mov x, since`), and parts of 4 and 7 (marked **Done** below);
the rest are open. **None of the open ones blocks a requirement:** every claimed protocol passes
with the v4 ISA. The cost shows up in instruction count, registers, margin, or
host help. The one claim that was narrowed instead of fixed is CAN (R32):
2 engines, all 4 IMEM banks, a 60–85 % sample point at 1 Mbit/s,
host-assisted retry after lost arbitration, and host-assisted stuff-error
recovery.

## Encoding room in v3

These fields are free, so most fixes below need no new opcode:

| Opcode | Free encodings |
|---|---|
| JMP | conditions 12–15 |
| WAIT | source 7; idx (bits 4:0) is unused for `deadline`, `deadline+` and `change` |
| OUT | destinations 10–15 |
| MOV | destinations 12–15, sources 10–15, op 3 |
| IRQ | mode 3 |
| SET | destinations 5–7; bits 15:8 (the immediate could grow to 16 bits) |
| PUSH/PULL | bits 15:0 |

## Findings, most widely felt first

| # | Finding | Reported by | Cost today | Candidate fix | Hardware |
|---|---|---|---|---|---|
| 1 | **The CRC unit feeds on every IN or OUT** (by CRCCFG.SOURCE), including `in null`, `in x` and `out null`. While it is on, every shift is capped at 8 bits (R13, R7). One source per engine. | PS/2 §1–2, sensors G1, debug §2 | +2 to +4 words per program (`in null, 8` ×3); 1-Wire needs a host round trip mid-frame; PS/2 builds TX parity through IN | SOURCE = 3 (IN and OUT); or feed only from `pins`/`pindirs` and lift the cap elsewhere; or a CRCCFG bit that excludes `null`/`x`/`y`. Wiegand *uses* `out null` to feed parity, so the options conflict. **Decision deferred.** | source mux, small |
| 2 | **A deadline-timed edge costs two instructions and lands at D + 1.** Side-set applies when an instruction issues, including stall slots (isa.md §3.5), so `wait deadline+ side x` moves the pin at the start of the wait. A loop with `jmp x--` between the wait and the edge adds 1 more clk to that edge only. | lighting L1, media G2, serial G1 | 1 word per edge kind; uneven edges in loops (DMX break is 44 periods + 1 clk) | a repeat count on `wait deadline+` using idx (`wait 16 deadline+`), so the edge is always the next instruction | 5-bit counter per engine |
| 3 | **Done in v4.** **`mov deadline, null` made the first interval one clk short.** D := CYCLE, so the next `wait deadline+` completes at once and the first interval is PERIOD − 1. | media G1, PS/2 §3 | every transmitter compensates; tests caught it on NEC, RC-5 and MIDI | v4: `out`/`mov deadline` arms D := CYCLE + 1 + value. Five transmitters dropped their `set` workaround; four use k − 1 | trivial |
| 4 | **Partly done in v4** (16-bit SET for x/y). **Constants over 255 clks needed PERIOD, X or the OSR.** SET immediates are 8 bits and delays 0–31. | CAN §1, PS/2 §3, sensors G6, media G5, lighting L5 | OSR or ISR parked as constant storage; timeouts share PERIOD with bit timing | a 16-bit SET immediate for `x`/`y` (bits 15:8 are free); or a second period register | wider mux |
| 5 | **Done in v4** (`jmp stuffed`; CAN's single-engine rewrite is next). **Firmware could not see whether the last IN/OUT was a stuff bit** (R23). | CAN §1, debug | CAN needs a second engine that re-reads every bit: 218 words instead of ~150 (est., GAPS_can §1) | `jmp stuffed` (JMP condition 12) | 1 flag |
| 6 | **Two scratch registers, no subroutine, no compare.** | media G4–G5, PS/2 §5, sensors G3, debug §4, CAN §1 | carrier loops inlined 3× (59/64 words); no room for a TX-word copy, so CAN retry needs the host | link register (`jmp call` / `ret`); compare with an immediate; `in timeout, 1` | small to moderate |
| 7 | **Partly done in v4** (`jmp !pin`; input inversion still open). **Pin tests are one-sided.** JMP PIN tests only for 1; there is no input inversion. | PS/2 §4, sensors G2 | 1 extra jump per test | `jmp !pin` (JMP condition 13); a per-pin input invert | trivial |
| 8 | **Reset levels.** Output pins leave reset low, so idle-high lines glitch. The input synchronizers reset to 0, so firmware sees a false low on idle-high inputs (I2C, 1-Wire, PS/2). | lighting L6, media G7, sensors G5, PS/2 §6 | a guard in every open-drain program; a glitch on push-pull idle-high outputs | a per-pin output reset value; sync flops reset to 1 or to the pad level | per-pin flop init |
| 9 | **Done in v4** (`push ifnotempty`). **No "push if the ISR holds anything."** | debug §1, serial G3 | 1 wasted RX word per JTAG command; I2C target at 63/64 words | `push ifnotempty` (a free PUSH bit) | trivial |
| 10 | **One PERIOD per engine, and D cannot be read.** | media G3, lighting L2 | a 38 kHz carrier and the NEC unit share one time base; a host stall forces a re-arm | a second period register, or #2's repeat count; `mov x, deadline` | 32 flops per engine |
| 11 | **`wait change` SNAP cannot be loaded; no wait on "edge or pattern."** | serial G4–G5 | 3 words; I2C target checks STOP and repeated START only at byte starts | `mov snap, pins` (a free MOV destination) | small |
| 12 | **CHAIN is one-way** (engine e to e+1). | CAN §1 | the back channel uses IRQ flags; all 8 are taken by CAN | a 2-word mailbox or a CHAIN back-edge | moderate |
| 13 | **No engine can abort another engine's blocked PULL or WAIT, and PULL has no timeout.** | CAN §3 | after a stuff error, CAN's engine 1 stays blocked on `pull`, so the host restarts it (IRQ flag 6, SERR) | `pull` with the timeout bit (bounded by D); or an IRQ-driven restart | small |
| 14 | **Edge detection is slow next to a 50-clk bit.** Resynchronization saw an edge about 5 clks late (2 sync + 3 instructions), and the instructions after the sample point take another 6–10 clks. | CAN §2 | was: 60–75 % sample point at 1 Mbit/s | **Done (2026-12-02):** R35 match stamp, MSTAMP := CYCLE when (GPIO & PATMASK) = PATVAL starts to match; `mov x, since` (MOV source 10) reads CYCLE − MSTAMP. CAN now reaches 60–85 % at 1 Mbit/s; 90 % (5 clks of phase segment 2) stays a strict xfail | 32 flops + 1 per engine |

## Limits that are physics, not ISA

These come from the 50 MHz clock and the 2-flop synchronizer (R10). An ISA
change would not remove them:

- SPI target: 4 clks from SCK to MISO, so about 4.5 MHz is the ceiling
  (serial G1). One word per CS# frame (serial G2).
- I2S: half a BCLK is 8.14 clks, so BCLK halves alternate 8 and 9 clks
  (±20 ns jitter, exact average) and there is no exact MCLK (media G8).
- CAN at 1 Mbit/s: only the 2-clk synchronizer is physics. The rest of the
  sample-point limit is instruction latency, finding 14.
- Debug: the synchronizer uses half the sampling margin at 6.25 MHz
  (debug §5).

## How to use this list

Any change here edits `docs/isa.md` (golden, needs approval), then
`sw/iss` and `sw/asm`. The corpus is the regression: every firmware that
worked around the old behavior must be refit, and `pytest sw/protocols` must
pass again. Changes are cheapest before the engine-core RTL, because after
that each one also means re-verifying the core.
