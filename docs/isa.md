# protocol_emulator — instruction set (encoding and exact semantics)

Version 4 (2026-12-02). Changes from v3, from the protocol corpus findings in
`docs/isa_review.md`: `deadline` arms at CYCLE + 1 + data; JMP conditions
`stuffed` and `!pin`; `push ifnotempty`; a 16-bit SET immediate for `x` and
`y`; the R35 match stamp (MSTAMP, `mov <dest>, since`).

Timing revision (2026-12-30): the engines share one datapath and take turns
(§3). Encodings and instruction effects are unchanged from v4.

This file is part of `docs/spec.md` by reference (R8). It fixes the encoding
and the cycle-exact behavior that the reference model (`sw/iss`, R33), the
assembler (`sw/asm`) and the RTL must all follow. Any edit needs the same
approval as the spec.

## 1. Word format (32 bits)

| Bits | Field |
|------|-------|
| 31:29 | opcode |
| 28:24 | delay (0–31 slots) |
| 23:19 | side-set field (see §4) |
| 18:0 | arguments (per opcode, below). Every bit not listed must be 0. The assembler may later define predecode bits here, which would need an approved edit. |

| Opcode | Mnemonic |
|--------|----------|
| 0 | JMP |
| 1 | WAIT |
| 2 | IN |
| 3 | OUT |
| 4 | PUSH / PULL |
| 5 | MOV |
| 6 | IRQ |
| 7 | SET |

Bit counts n = 1–32 are encoded in 5 bits, with 0 meaning 32.

## 2. Arguments

| Op | Bits | Meaning |
|----|------|---------|
| JMP | 18:15 cond, 7:0 addr | cond: 0 always, 1 `!x` (X=0), 2 `x--` (taken if X≠0; X−1 always), 3 `!y`, 4 `y--`, 5 `x!=y`, 6 `pin` (GPIO[EXECCTRL.JMP_PIN] = 1), 7 `!osre` (OSR count < pull threshold), 8 `pattern` (R24), 9 `timeout` (TIMEOUT = 1), 10 `stufferr` (STUFFERR = 1), 11 `dend` (DEND = 1, R36), 12 `stuffed` (STUFFED = 1, §8), 13 `!pin` (GPIO[EXECCTRL.JMP_PIN] = 0); 14–15 reserved |
| WAIT | 18 pol, 17:15 src, 14 timeout, 4:0 idx | src: 0 `gpio` (absolute index idx), 1 `pin` (IN_BASE + idx mod 32), 2 `irq` (flag idx[2:0]), 3 `deadline` (D reached), 4 `pattern`, 5 `deadline+` (D reached, then D += PERIOD), 6 `change` (R35); 7 reserved. Sources 3–6 need pol = 1. Sources 3 and 5 cannot take the timeout bit. Waits until the selected value equals pol. For `irq` with pol = 1, a match also clears the flag. |
| IN | 18:16 src, 4:0 n | src: 0 `pins` (IN_BASE upward), 1 `x`, 2 `y`, 3 `null` (zeros), 4 `isr`, 5 `osr`, 6 `time` (CYCLE), 7 `delta` (CYCLE − STAMP, then STAMP := CYCLE) |
| OUT | 18:15 dest, 4:0 n | dest: 0 `pins`, 1 `x`, 2 `y`, 3 `null`, 4 `pindirs`, 5 `pc`, 6 `isr`, 7 `deadline` (D := CYCLE + 1 + data), 8 `deadline+` (D := D + data), 9 `dptr`; 10–15 reserved |
| PUSH/PULL | 18 dir (0 push, 1 pull), 17 if (iffull / ifempty), 16 block, 15 nonempty (push only: `ifnotempty`) | Bit 15 must be 0 on a PULL, and cannot be set together with bit 17 (R7). |
| MOV | 18:15 dest, 14:13 op, 12:9 src | dest: 0 `pins`, 1 `x`, 2 `y`, 3 `pindirs`, 4 `exec`, 5 `pc`, 6 `isr`, 7 `osr`, 8 `crc`, 9 `deadline`, 10 `deadline+`, 11 `dptr`; 12–15 reserved. op: 0 none, 1 `~` invert, 2 `::` bit-reverse; 3 reserved. src: 0 `pins`, 1 `x`, 2 `y`, 3 `null`, 4 `status`, 5 `isr`, 6 `osr`, 7 `crc`, 8 `time`, 9 `delta`, 10 `since` (CYCLE − MSTAMP, §7); 11–15 reserved |
| IRQ | 18:17 mode, 2:0 idx | mode: 0 `set`, 1 `clear`, 2 `wait` (set, then stall until the flag is clear); 3 reserved |
| SET | 18:16 dest, 15:0 data | dest: 0 `pins` (SET_BASE, SET_COUNT ≤ 8), 1 `x`, 2 `y` (16-bit data, zero-extended), 3 `pindirs`, 4 `stuff` (bit 0 TX enable, bit 1 RX enable, bit 2 clear counters, STUFFERR and STUFFED); 5–7 reserved. Data bits 15:8 must be 0 except for `x` and `y` (R7). |

Reserved encodings are an R7 case: the assembler rejects them and the ISS
asserts on them.

## 3. Cycle model

The engines share one datapath and take turns T clks apart (R9). In normal mode
T = 4 and engine e commits in the clks where CYCLE mod 4 = e. In fast mode T = 2,
engines 0 and 1 commit where CYCLE mod 2 = e, and engines 2 and 3 take no turns.

A turn is two clks:
- **Sample clk** (the clk before the commit clk): the engine reads IMEM[pc] and
  `fetch_ok`, its FIFO levels and TX head, DMEM[DPTR] and whether the host
  accessed that DMEM bank in the previous cycle, and MSTAMP.
- **Commit clk:** the instruction executes on those values and on the GPIO, IRQ
  flag, CYCLE and engine state of this clk, as they were at its start. All
  updates land together at its end.

The match stamp (§7) runs on every clk for every enabled engine. Nothing else
in an engine changes outside its commit clk. CYCLE below means the global cycle
counter's value during the commit clk.

1. **Slot.** `slot_en` comes from the divider. CLKDIV = INT + FRAC/256. A
   16-bit counter and an 8-bit fraction accumulator give slots exactly INT or
   INT+1 clks apart (R9), and each one is taken on the engine's first turn at or
   after it falls due. INT = 0 means 65536. INT < T gives a slot every turn, and
   the fraction is then ignored. The divider runs only while the engine is
   enabled. DIVSYNC resets the divider, and the next turn is a slot.
2. **Issue opportunity:**
   - enabled, `slot_en` = 1 and `fetch_ok` = 1; or
   - one STEP (disabled engine, `slot_en` ignored, `fetch_ok` = 1 still
     required); or
   - a pending INSTR on a disabled engine, which behaves as a STEP.
   `fetch_ok` = 0 for a turn whose sample clk directly follows a host access to
   the engine's current bank.
3. **Delay.** If delay_cnt > 0, the opportunity is used to decrement
   delay_cnt and nothing issues.
4. **Instruction source, in priority order:** pending EXEC/INSTR word, then
   IMEM[pc].
5. **Side-set** (§4) is applied whenever the instruction issues, including
   slots where it then stalls.
6. **Execute.** If the instruction stalls (§5), pc and the other state are
   unchanged and the same instruction re-issues at the next opportunity.
   Otherwise it completes:
   - its effects apply;
   - delay_cnt = delay field (0 if this was MOV EXEC itself);
   - pc advances (§6).
7. **Deadline (R12).** "D reached" means (CYCLE − D) mod 2³² < 2³¹. D
   changes only as §7 and §5 describe (P6).
8. **Host writes** to engine state (CTRL, PC, INSTR, CRCVAL, DPTR) wait for the
   engine's next commit clk and take effect at its end. There, PC and RESTART
   override the engine's own next pc. Two such writes must be at least T clks
   apart (R2). In fast mode, writes to the state of engines 2 and 3 are dropped.

Effects become visible at the end of the commit clk:
- the pin state feeds the output flops (R10);
- FIFO, DMEM, IRQ and register updates are seen by every engine in the next
  cycle.

## 4. Side-set

EXECCTRL fields: SIDE_COUNT (0–5), SIDE_OPT, SIDE_PINDIR.

- If SIDE_OPT = 1, field bit 4 is the enable, and the value is
  field[SIDE_COUNT−1:0] with SIDE_COUNT ≤ 4.
- If SIDE_OPT = 0, the value field[SIDE_COUNT−1:0] is always applied.

The value goes to pins (or pindirs) SIDE_BASE + i (mod 32). In the same slot,
side-set wins over OUT, SET and MOV on the same pin.

## 5. Stall conditions

- **WAIT:** the condition is false.
  - With the timeout bit set, the WAIT completes when the condition is true
    (TIMEOUT := 0) or when D is reached (TIMEOUT := 1).
  - Without the timeout bit, a normal completion also sets TIMEOUT := 0.
  - On completion, `wait deadline+` adds PERIOD to D. The 8-bit fraction
    accumulator adds FRAC, and its carry adds 1 more.
  - On completion by a change, `wait change` sets SNAP := GPIO & PATMASK. A
    timeout completion leaves SNAP unchanged.
- **IRQ wait:** stalls while the flag is set. The flag is set in its first
  issue only.
- **PUSH with block:** the RX FIFO (or the chained target TX FIFO) is full.
  DMEM pushes never stall.
- **PULL with block:** the TX FIFO is empty. A DMEM pull stalls only for its
  read (§7).
- **IN with autopush:** after the shift, the count reaches the threshold and
  the push target is full. The IN stalls without shifting.
- **OUT with autopull:** before the shift, OSR count ≥ threshold and the pull
  source is not ready (TX FIFO empty, or the DMEM read of §7). No stall
  occurs if this slot emits a stuff bit (§8).
- Every other instruction never stalls.

TX empty is read in the sample clk (§3), so a word that arrives in the commit clk
or the clk before it is seen on the next turn. Full, for a push, is read at the
start of the commit clk.

## 6. Next PC

The first matching rule applies:
- host PC write or RESTART;
- taken JMP, or OUT/MOV to pc;
- an EXEC'd or INSTR-injected instruction that is not a taken JMP and does
  not write pc: pc unchanged;
- pc = WRAP_TOP: pc := WRAP_BOTTOM;
- otherwise pc + 1, modulo 256.

An engine whose next pc lies in a bank not mapped to it is an R7 case.

## 7. Shift registers, FIFOs, deadline and DMEM

- **IN of n bits.**
  - Right shift (IN_SHIFTDIR = 1): ISR := (ISR >> n) | (data[n−1:0] << (32−n)).
  - Left shift: ISR := (ISR << n) | data[n−1:0].
  - isr_count := min(32, isr_count + n).
  - Autopush, if enabled and isr_count ≥ PUSH_THRESH: push ISR, then ISR := 0
    and isr_count := 0.
  - `time` reads CYCLE. `delta` reads (CYCLE − STAMP) mod 2³² and sets
    STAMP := CYCLE when the instruction completes. A stalled IN changes
    nothing, so its re-issue reads the full delta.
- **Match stamp (R35).** In every cycle while the engine is enabled, it
  evaluates M = ((GPIO & PATMASK) = PATVAL) on the GPIO value it sees (after
  the synchronizer, as JMP PATTERN does). If M = 1 and M was 0 in its previous
  enabled cycle, MSTAMP := CYCLE. This runs whatever the engine is executing,
  stalled or not. `mov <dest>, since` reads (CYCLE − MSTAMP) mod 2³² and has
  no side effect, so `mov deadline, ~since` sets D := MSTAMP (with the v4
  rule D := CYCLE + 1 + value): firmware can time from an edge it noticed late.
- **OUT of n bits.**
  - Right shift: data := OSR[n−1:0] and OSR >>= n.
  - Left shift: data := OSR[31:32−n] and OSR <<= n.
  - osr_count := min(32, osr_count + n).
  - If autopull is due (§5), OSR := pulled word and osr_count := 0 first, in
    the same slot.
- **OUT dests:**
  - `pins` and `pindirs` write OUT_COUNT pins from OUT_BASE, with bit i =
    data[i] and 0 for i ≥ n.
  - `isr` sets ISR := data and isr_count := n.
  - `pc` sets pc := data[7:0].
  - `deadline` sets D := CYCLE + 1 + data, so data counts from the
    clk after the commit clk: `mov deadline, null` followed by
    `wait 1 deadline+` gives a first interval of exactly PERIOD.
    `deadline+` sets D := D + data.
  - `dptr` sets DPTR := data[9:0] and clears DEND.
- **PUSH:**
  - `iffull` does nothing unless isr_count ≥ PUSH_THRESH.
  - `ifnotempty` does nothing if isr_count = 0, so a partial word is pushed
    and an empty ISR is not.
  - Otherwise it enqueues ISR, then ISR := 0 and count := 0.
  - Non-blocking on full drops the word, sets RXOVF, and still clears ISR.
- **PULL:**
  - `ifempty` does nothing unless osr_count ≥ PULL_THRESH.
  - Otherwise OSR := head and count := 0.
  - Non-blocking on empty sets OSR := X and count := 0.
- **MOV:**
  - Into `isr` or `osr`: sets count := 0.
  - Into `pins`: writes the OUT window.
  - Into `exec`: queues the value as the next instruction (§3).
  - Into `crc`: CRCVAL := value & mask(W).
  - Into `deadline`, `deadline+` and `dptr`: as for OUT.
  - `status` reads all ones if the selected level (EXECCTRL.STATUS_SEL: 0 TX,
    1 RX) < STATUS_N, else 0.
  - `pins` as a source is the 32 GPIO bits rotated so that IN_BASE is bit 0.
    Output-only GPIO8–13 have no input pad and read as 0, unless
    LOOPBACK = 1.
- **CHAIN[e] = 1:** every FIFO push from engine e (explicit or autopush)
  targets engine (e+1) mod 4's TX FIFO (R25). DMEM_PUSH takes priority over
  CHAIN.
- **Joins:**
  - FJOIN_TX: an 8-deep TX FIFO; the RX FIFO is unusable (level 0, always
    full to the engine).
  - FJOIN_RX: the reverse.
  - Both set at once is an R7 case.
- **DMEM (R36).**
  - SHIFTCTRL.DMEM_PUSH redirects every push and autopush to
    DMEM[DPTR] := ISR. SHIFTCTRL.DMEM_PULL redirects every pull and autopull
    to OSR := DMEM[DPTR]. After either, DPTR advances.
  - The engine's region is the set of banks DMEM_MAP gives it, taken in
    address order. Advancing past the region's last word wraps DPTR to the
    region's first word and sets DEND.
  - **DMEM read:** the word is read in the sample clk. A DMEM pull or autopull
    stalls for one slot if the host accessed the bank in the cycle before the
    sample clk. In fast mode it also stalls for one slot if, on the turn before,
    DPTR was written (host, OUT or MOV) or this engine did a DMEM push. In normal
    mode those are always read in time.
  - A non-blocking DMEM pull has no empty case. The `ifempty` and `iffull`
    conditions still apply.

## 8. CRC and bit stuffing

**CRC (R13).** CRCCFG.SOURCE selects IN or OUT. While it is selected, each data
bit of that instruction is fed to the R13 rule in transmission order:
- right shift: data bit 0 first;
- left shift: bit n−1 first.

n ≤ 8 (R7). Discarded RX stuff bits and emitted TX stuff bits are not fed.

**TX stuffing** applies to `out pins, 1` only, with TX enabled.
- Line state is tx_last and tx_run.
- Mode identical, when tx_run = N: drive ¬tx_last, then tx_last := ¬tx_last
  and tx_run := 1. OSR, its count, autopull and CRC are untouched.
- Mode ones, when tx_run = N: drive 0, then tx_run := 0.
- Otherwise drive the data bit b. In mode identical, tx_run := (b = tx_last) ?
  tx_run+1 : 1. In mode ones, tx_run := b ? tx_run+1 : 0. Then tx_last := b.

**RX destuffing** applies to `in pins, 1` only, with RX enabled. The rule is
symmetric:
- When rx_run = N, the bit is discarded.
- STUFFERR := 1 if it equals rx_last (mode identical) or is 1 (mode ones).
- The run then restarts as in TX.
- A discarded bit does not touch ISR, its count, autopush or CRC.

**STUFFED** (`jmp stuffed`). Each completed `out pins, 1` with TX enabled
sets STUFFED := 1 if it drove a stuff bit, else 0. Each completed
`in pins, 1` with RX enabled sets STUFFED := 1 if it discarded the bit, else
0. No other instruction changes it, except `set stuff` with bit 2, which
clears it. A protocol that counts data bits (CAN fields) can then do it on
one engine.

N must be 2–8 in mode identical and 1–8 in mode ones (R23, R7).

`set stuff, 4` (bit 2) clears tx_run, rx_run, STUFFERR and STUFFED. After a clear, the
next bit starts a run of 1.

## 9. Assembler syntax (summary)

```
.side_set <count> [opt] [pindirs]
.wrap_target / .wrap / .origin <addr>
.timing <from>, <to>, <min>, <max>          ; R38
.assume [period=<clks>] [clkdiv=<n>] [mode=fast|normal]   ; settings the .timing limits are for
label:
    jmp  [cond,] <label|addr>        [side <v>] [<delay>]
    wait <0|1> gpio|pin|irq <idx> [, timeout]
    wait 1 deadline | wait 1 deadline+
    wait 1 pattern [, timeout] | wait 1 change [, timeout]
    in   <src>, <n>
    out  <dest>, <n>
    push [iffull|ifnotempty] [block|noblock]
    pull [ifempty] [block|noblock]
    mov  <dest>, [~|::]<src>
    irq  set|clear|wait <idx>
    set  <dest>, <value>             ; 0-65535 for x and y, 0-255 otherwise
```

The delay is written in brackets, e.g. `[3]`. The defaults match PIO:
`push`/`pull` default to block.
