# protocol_emulator — specification

A reprogrammable protocol-emulator ASIC for the Jane Street Protocol Emulator
ASIC competition (IHP SG13 CMOS5L, 130 nm, Tiny Tapeout 8x4 tiles, March 2027
shuttle; submission deadline 2027-01-18). Four small deterministic engines,
inspired by RP2040 PIO state machines, run programs from banked SRAM
instruction memory. The engines share one datapath and take turns on it: each
runs one instruction every 4 clks, or two of them every 2 clks in fast mode (R9).
They have cycle-exact pin I/O, shift registers, FIFOs to
the host and to each other, drift-free deadline timers, edge timestamps,
multi-pin pattern and change waits, a configurable CRC unit, a configurable
bit-stuffing unit, and a 4 KB data memory. Together these let the chip record
any pin traffic and replay it with every edge within one engine turn (80 ns, or
40 ns in fast mode) and no drift (R37). A host microcontroller (the RP2350 on the Tiny Tapeout demo
board) loads programs and moves data over an SPI target link.

The goal is reprogrammability: no protocol is hard-wired. Every hardware
feature is a general primitive, and every protocol is firmware. The design
claims only the protocols listed under "Protocols". Each claim is checked in
simulation against an independent protocol model, under the I/O timing model
below. Any feature that cannot be verified with software simulation or formal
proof is excluded from this spec.

Numbers marked **(assumed)** are defaults chosen at spec time. Each one is easy
to revisit, but changing it is still a spec change.

## Interfaces

Tiny Tapeout `tt_um_*` top-level ports:

| Port | Dir | Width | Clock | Description |
|------|-----|-------|-------|-------------|
| clk | in | 1 | — | rising-edge system clock, 50 MHz (20 ns) |
| rst_n | in | 1 | async in, sync'd | reset, active low (see R1) |
| ena | in | 1 | — | high when design selected; ignored |
| ui_in | in | 8 | async | dedicated inputs |
| uo_out | out | 8 | clk | dedicated outputs, registered |
| uio_in | in | 8 | async | bidirectional pins, input path |
| uio_out | out | 8 | clk | bidirectional pins, output value, registered |
| uio_oe | out | 8 | clk | bidirectional pins, 1 = drive, registered |

Pin assignment:

| Pin | Function |
|-----|----------|
| ui_in[0] | HOST_SCK (host SPI clock) |
| ui_in[1] | HOST_CS_n |
| ui_in[2] | HOST_MOSI |
| uo_out[0] | HOST_MISO |
| uo_out[1] | HOST_IRQ (active high, level) |
| uio[7:0] | GPIO0–GPIO7 (bidirectional; the only pins usable as open-drain) |
| uo_out[7:2] | GPIO8–GPIO13 (output only) |
| ui_in[7:3] | GPIO14–GPIO18 (input only) |

Engines address pins by GPIO index 0–31. Indices 19–31 read as 0, and writes
to them are ignored. Pin windows wrap modulo 32.

Handshake: the host link is SPI mode 0 (CPOL=0, CPHA=0), MSB first, framed by
HOST_CS_n. Engine FIFOs give back-pressure: a blocking PUSH or PULL stalls the
engine, and host overflow or underflow sets sticky flags (R4).

## Clocks, resets, crossings

| Domain | Clock | Frequency | Reset |
|--------|-------|-----------|-------|
| core | clk | 50 MHz | rst_n, active low, synchronized (async assert, sync deassert) **(assumed)** |

Crossings: the design has no second clock domain. All ui_in and uio_in inputs,
including HOST_SCK, HOST_CS_n and HOST_MOSI, are oversampled by clk through
2-flop synchronizers. The SRAM macros are clocked by clk.

## Verification environment (applies to every speed claim)

- **I/O timing model (assumed):** every pad adds 5 ns in each direction (from
  the ~10 ns round trip the competition post estimates). Every external device
  model has the worst-case output delay stated in its requirement. Testbench
  input edges are placed at random sub-cycle phases.
- **Protocol models** are written independently of the engine programs, from
  the protocol standards. Each claimed protocol is tested against its model.
- **SRAM:** simulation and formal use the PDK's behavioral Verilog model of
  `RM_IHPSG13_1P_64x16_c2`.
- A speed or timing claim in this spec holds under this model. The model is
  what is verified. It is not a guarantee about silicon.

## Requirements

### Reset and host link

| ID | Requirement |
|----|-------------|
| R1 | **Reset.** While rst_n is low, and from the first clk edge after it goes high: all engines are disabled; uio_oe = 0x00; uo_out = 0x00; every FIFO is empty; sticky flags, IRQ flags, deadlines D, PERIOD accumulators, STAMP, SNAP, MSTAMP and its match history, DPTR, DEND, GPIO owners, CHAIN, LOOPBACK, FAST and the cycle counter are 0; IMEM_MAP is the identity (bank b → engine b); DMEM_MAP is 0b0100 (DMEM bank 0 → engine 0, bank 1 → engine 1); and every config register holds its documented default. Instruction memory and data memory are **not** reset: their contents are undefined until written, and tests must not depend on them. Example: hold rst_n low for 2 cycles, release, then READ_REG 0x00 returns 0x00000000 and uio_oe stays 0x00 until the host writes GPIO_OWN and an engine sets pindirs. |
| R2 | **Host SPI transactions.** The link works for HOST_SCK ≤ 8 MHz with high and low phases each ≥ 60 ns, and CS_n high time ≥ 100 ns. A transaction is CS_n low, a command byte, its arguments, then CS_n high. Commands: `0x01 WRITE_REG addr d0..d3 [...]`; `0x02 READ_REG addr dummy → d0..d3 [...]`; `0x03 WRITE_IMEM addr i0..i3 [...]`; `0x04 READ_IMEM addr dummy → i0..i3 [...]`; `0x05 WRITE_DMEM addr_hi addr_lo w0..w3 [...]`; `0x06 READ_DMEM addr_hi addr_lo dummy → w0..w3 [...]` (10-bit DMEM address, R36); `0x10+e TX_PUSH w0..w3 [...]`; `0x20+e RX_POP dummy → w0..w3 [...]`, where e = engine 0–3. Multi-byte values are MSB first. Register and IMEM addresses auto-increment after each complete word. Bytes after an unknown command are ignored, and MISO reads 0. A partial word at CS_n rise is discarded. A write to engine state (CTRL, PC, INSTR, CRCVAL, DPTR) takes effect in that engine's next commit clk (R9), at most 3 clks later. Such writes must be at least 4 clks apart, which this link always satisfies (a word takes 32 SCK periods). **MISO timing:** under the I/O model, the bit after the one sampled on an SCK rising edge is valid at the pin ≤ 75 ns after that edge, and the sampled bit stays stable ≥ 40 ns after it. So a standard mode-0 controller works at 8 MHz with ≥ 45 ns setup margin. Example: `01 00 00 00 00 0F` writes CTRL = 0x0000000F. `02 04 xx` followed by 4 bytes returns the cycle counter. |
| R3 | **Program memory and load.** Instruction memory is 256 × 32-bit words in 4 banks of 64. Each bank is two `RM_IHPSG13_1P_64x16_c2` SRAM macros side by side **(assumed)**. Bank b holds addresses 64b to 64b+63. IMEM_MAP assigns each bank to one engine. An engine fetches only from banks assigned to it, so it can own anywhere from 0 to all 4 banks (up to 256 instructions). READ_IMEM returns what was written. A flip-flop implementation with identical port behavior is kept as a build option and passes the same tests. Example: assign banks 0–1 to engine 0, load a 100-instruction program at 0–99, and run it. With engine 1 disabled, the program works across the bank boundary at address 64. |
| R4 | **FIFO data path.** Each engine has a 4 × 32-bit TX FIFO (host→engine) and a 4 × 32-bit RX FIFO (engine→host). Setting SHIFTCTRL.FJOIN joins them into one 8-deep FIFO in a single direction **(assumed)**. TX_PUSH to a full TX FIFO drops the word and sets sticky TXOVF[e]. RX_POP from an empty RX FIFO returns 0x00000000 and sets sticky RXUNF[e]. Sticky flags are cleared by writing 1 to them. FIFO_LEVEL reports each FIFO's level from 0 to 4 (or 0 to 8 when joined). Example: push 5 words to an idle engine's TX FIFO, then FIFO_LEVEL.tx[e] = 4 and TXOVF[e] = 1, and pulling 4 words returns w0..w3 in order. |
| R5 | **Host bandwidth.** At HOST_SCK = 8 MHz, a single RX_POP transaction streaming N ≥ 64 words while the engine keeps the FIFO non-empty transfers them all with no RXUNF and an average throughput ≥ 6 Mbit/s of payload. TX_PUSH meets the same rate. |
| R6 | **Host IRQ.** HOST_IRQ = OR over enabled sources: IRQ flag k AND IRQ_MASK[k] (k = 0–7), plus RX_NONEMPTY[e] AND RXIE[e], plus TX_NOTFULL[e] AND TXIE[e]. HOST_IRQ is registered and changes ≤ 2 cycles after its source changes. Example: an engine executes `irq set 3` with IRQ_MASK = 0x08, so HOST_IRQ goes high within 2 cycles and goes low within 2 cycles of the host writing 1 to IRQ flag 3. |
| R7 | **Illegal or unsupported use.** The following are out of scope, never driven by tests, and assumed away by formal checks: host timing outside R2; writing IMEM or IMEM_MAP for a bank an enabled engine fetches from; an engine's PC reaching a bank not assigned to it; writing an engine's config registers other than CTRL, PC and INSTR while it is enabled; host TX_PUSH into a FIFO that is the target of CHAIN, or RX_POP from a chained source; IN or OUT of more than 8 bits while the CRC source selects that instruction (R13); host DMEM access to a bank, or a DMEM_MAP change, involving an enabled engine; a DMEM push or pull by an engine that owns no DMEM bank, or whose DPTR is outside its owned banks; a DMEM pull of a word never written (R36); changing FAST while any engine is enabled, or enabling engine 2 or 3 in fast mode (R9). In none of these cases may the design ever drive uo_out[1:0] from an engine (see P2). |

### Register map

Every register is 32 bits wide. Fields are listed here. Bit positions and
reset values live in `docs/regmap.md`, which is part of this spec by reference
and is edited only with the same approval as this file.

| Addr | Name | Fields / semantics |
|------|------|--------------------|
| 0x00 | CTRL | EN[3:0] engine enable; RESTART[3:0] (self-clearing) resets that engine's PC to EXECCTRL.WRAP_BOTTOM, clears ISR/OSR and their counters, stall state, delay and stuff counters; DIVSYNC[3:0] (self-clearing) restarts those engines' clock dividers together; STEP[3:0] (self-clearing) gives a disabled engine one issue slot (R26) |
| 0x01 | FLAGS | sticky TXOVF[3:0], RXUNF[3:0], RXOVF[3:0] (engine non-blocking PUSH to full RX FIFO), write 1 to clear |
| 0x02 | FIFO_LEVEL | tx[e], rx[e] levels, 4 bits each |
| 0x03 | IRQ | IRQ flags[7:0] (read, write 1 to clear), IRQ_MASK[7:0], RXIE[3:0], TXIE[3:0] |
| 0x04 | CYCLE | free-running 32-bit cycle counter, +1 per clk, read-only |
| 0x05 | GPIO_IN | synchronized input level of GPIO0–18 as engines see it (after LOOPBACK), read-only |
| 0x06–0x07 | GPIO_OWN | 3-bit owner per GPIO0–18: 0 = none, 1+e = engine e |
| 0x08 | IMEM_MAP | 2-bit engine per bank 0–3 |
| 0x09 | CHAIN | CHAIN[3:0]: engine e's PUSH targets engine (e+1) mod 4's TX FIFO (R25) |
| 0x0A | LOOPBACK | LOOPBACK enable (R27); FAST: fast mode (R9), written only with all engines disabled |
| 0x0B | DMEM_MAP | 2-bit engine per DMEM bank 0–1 (R36) |
| 0x10+16e+k | engine e config | k=0 CLKDIV (16.8 fixed point); 1 EXECCTRL (wrap top/bottom, JMP pin, side-set count, side-set optional, side-set → pindirs); 2 SHIFTCTRL (IN/OUT shift direction, autopush/autopull + thresholds, FJOIN, DMEM_PUSH, DMEM_PULL); 3 PINCTRL (OUT base/count, SET base/count, IN base, side-set base); 4 PC (read current; write = jump); 5 INSTR (write = execute once, immediately); 6 CRCCFG (width 1–32, rule LSB/MSB, source off/IN/OUT); 7 CRCPOLY; 8 CRCVAL (write = init, read = current); 9 STUFFCTRL (run length N 1–8, mode identical/ones); 10 PATMASK; 11 PATVAL; 12 PERIOD (16.8 fixed point, R12); 13 DPTR (10 bits; a write clears DEND, R36); 14 MSTAMP (read-only, R35) |
| 0x50+8e+k | engine e debug, read-only | k=0 X; 1 Y; 2 ISR; 3 OSR; 4 D (deadline); 5 DBGSTAT (ISR/OSR shift counts, stall reason, delay remaining, TIMEOUT, STUFFERR, stuff counters, DEND); 6 STAMP; 7 SNAP |

### Engine behavior

| ID | Requirement |
|----|-------------|
| R8 | **Instruction set.** Each 32-bit instruction is a 3-bit opcode, a 5-bit delay field, a separate 5-bit side-set field and 19 bits of arguments **(assumed)**. The encodings are fixed in `docs/isa.md`, and the assembler (`sw/asm`) is the only producer of them. Semantics: **JMP** cond, addr (8-bit absolute; cond ∈ always, !X, X-- (taken if X≠0, then X−1), !Y, Y--, X≠Y, PIN, !OSRE, PATTERN, TIMEOUT, STUFFERR, DEND, STUFFED (the last IN/OUT through the R23 unit was a stuff bit), !PIN). **WAIT** pol, src, idx [, timeout] (src ∈ GPIO absolute, PIN relative to IN base, IRQ flag (cleared on match when pol=1), DEADLINE, DEADLINE+ (R12), PATTERN (R24), CHANGE (R35)). **IN** src, n (src ∈ PINS, X, Y, NULL, ISR, OSR, TIME, DELTA; n = 1–32). **OUT** dest, n (dest ∈ PINS, X, Y, NULL, PINDIRS, PC, ISR, DEADLINE, DEADLINE+, DPTR). **PUSH**/**PULL** (iffull/ifnotempty for PUSH, ifempty for PULL, block/noblock; non-blocking PULL on empty copies X to OSR). **MOV** dest, op, src (op ∈ none, invert, bit-reverse; src ∈ PINS, X, Y, NULL, STATUS, ISR, OSR, CRC, TIME, DELTA, SINCE; dest ∈ PINS, X, Y, PINDIRS, EXEC, PC, ISR, OSR, CRC, DEADLINE, DEADLINE+, DPTR). **IRQ** set/clear/wait, idx 0–7 (shared by all engines). **SET** dest, data (16 bits for X and Y, 8 bits otherwise; dest ∈ PINS, X, Y, PINDIRS, STUFF (bit 0 TX enable, bit 1 RX enable, bit 2 clear counters and STUFFERR)). Each opcode has a cocotb test against the reference model. Example: X=3 and `jmp x-- 0` taken 3 times then falls through, leaving X = 0xFFFFFFFF. |
| R9 | **Timing determinism.** The four engines share one datapath and take fixed turns, T clks apart. In **normal mode** T = 4: engine e commits its instruction in the clks where CYCLE mod 4 = e. In **fast mode** (register 0x0A FAST = 1) T = 2: engines 0 and 1 commit where CYCLE mod 2 = e, engines 2 and 3 are parked with their state held, and host writes to that state are dropped. FAST is written with every engine disabled and takes effect when CYCLE mod 4 returns to 0. At CLKDIV ≤ T, a non-stalled engine issues one instruction per turn, including taken jumps, wraps and every other PC change. An instruction with delay d takes exactly 1+d issue slots, and the delay starts after any stall ends. At CLKDIV = N + f/256 (T ≤ N ≤ 65535) the engine gets on average one slot every N + f/256 clks. Each slot falls on the engine's first turn at or after its due clk, so it is less than T clks late and the error does not accumulate. One engine's timing never depends on what the others execute. Engines enabled in the same CTRL write (with DIVSYNC) run identical programs at constant offsets of less than T clks. They start in the order their turns come up after the write, so any engine can be first. Example: CLKDIV = 434 + 7/256 (115 200 baud) gives 10 slots spanning 4340 ± 4 clks. |
| R10 | **Pin latency.** An OUT, SET, MOV to PINS/PINDIRS or side-set committed at clk edge k is visible on uo_out/uio_out/uio_oe right after edge k+1. A GPIO input change captured by the first synchronizer flop at edge k is visible to WAIT, IN, JMP PIN/PATTERN and MOV src PINS committed at edge k+1 or later **(assumed: 2-flop sync)**. Example: loopback of uio[0]→uio[1] with `set pins,1` then `wait 1 pin 0` resumes exactly 4 clks after the set issues (3 clks of latency, then the engine's next turn). |
| R11 | **GPIO ownership.** For GPIO i with owner e (GPIO_OWN), the pin value and (for uio) output enable come from engine e's pin state. With no owner, the pin drives 0 with OE = 0. An engine may read any GPIO regardless of owner. Example: GPIO_OWN[3] = engine 1 and engine 0 executes `set pins,1` on GPIO3, then uio_out[3] does not change. |
| R12 | **Deadline timer.** Each engine has a 32-bit deadline D, compared against the global cycle counter CYCLE (register 0x04) with modular half-range arithmetic: "D reached" means (CYCLE − D) mod 2³² < 2³¹. `out deadline, n` / `mov deadline, src` arms it: D := CYCLE + 1 + value, counting from the clk after the instruction commits, so `mov deadline, null` then `wait deadline+` gives a first interval of exactly PERIOD. `out deadline+, n` / `mov deadline+, src` accumulates: D := D + value. `wait deadline` releases in the first slot where D is reached. `wait deadline+` also adds the engine's PERIOD register (16-bit integer + 8-bit fraction, so at most 65 535 + 255/256 clks) to D on release, carrying the fraction in an 8-bit accumulator, so periodic timing never drifts. All of these are independent of CLKDIV. Examples: `out deadline,32` with OSR = 500, then `wait deadline`, then `set pins,1` at CLKDIV = 1.0 raises the pin 509 clks after the OUT issues (505 in fast mode): the wait releases on the first turn at or after D, and the SET takes the turn after it. With PERIOD = 434 + 7/256 (115 200 baud), 1000 consecutive `wait deadline+` releases span 434 027 clks to within one turn. |
| R13 | **CRC unit.** When CRCCFG.source is IN or OUT, every data bit shifted into ISR by IN (or out of OSR by OUT), excluding stuff bits (R23), updates CRCVAL (width W, mask M = 2^W−1). The LSB rule is crc = ((crc >> 1) ^ (((crc ^ bit) & 1) ? POLY : 0)) & M. The MSB rule is crc = ((crc << 1) ^ ((((crc >> (W−1)) & 1) ^ bit) ? POLY : 0)) & M. `mov x, ~crc` gives the final XOR. With the CRC enabled, an IN or OUT may shift at most 8 bits. Larger n is an R7 case. Examples, each over "123456789" shifted in matching bit order: CRC-32/IEEE (LSB, W=32, 0xEDB88320, init 0xFFFFFFFF, then ~) = 0xCBF43926; CRC-16/USB (LSB, W=16, 0xA001, init 0xFFFF, then ~) = 0xB4C8; CRC-15/CAN (MSB, W=15, 0x4599, init 0) = 0x059E. Parity is W=1, LSB, POLY=1, init 0: over 0x5A it gives 0, so the PS/2 odd-parity bit is 1. |
| R14 | **Engine isolation.** A disabled engine holds its PC, registers and pin outputs, and pops or pushes no FIFOs. Enabling resumes at the held PC. INSTR writes execute on the engine's next turn even when the engine is disabled. In fast mode, engines 2 and 3 are parked and take no turns (R9). |
| R23 | **Bit-stuffing unit.** With TX stuffing enabled (run length N, mode identical), an `out pins,1` that follows N consecutive equal line bits drives the complement of the last line bit instead. OSR, its shift count and CRC stay unchanged, and the data bit goes out in the next `out pins,1`. In mode ones, the trigger is N consecutive 1s and the stuffed bit is 0. With RX destuffing enabled, an `in pins,1` that follows N equal received bits (or N 1s in mode ones) discards the bit: it does not enter ISR or the CRC. If the discarded bit equals the run, STUFFERR is set. TX and RX keep separate counters, and they count only while enabled. N is 2–8 in mode identical and 1–8 in mode ones. N = 1 in mode identical is an R7 case, because every stuff bit would start a new run and no data bit would ever go out. Example: N=5, identical, data 0,0,0,0,0,0 gives line 0,0,0,0,0,1,0, and destuffing that line returns 0,0,0,0,0,0 with STUFFERR = 0. |
| R24 | **Pattern wait and timeout.** `wait pattern` releases in the first slot where (GPIO inputs & PATMASK) = PATVAL, and JMP PATTERN tests the same condition. Any WAIT with the timeout option also releases when D is reached (R12). It then sets TIMEOUT, which JMP TIMEOUT tests. Any WAIT that releases normally clears TIMEOUT. Example: PATMASK selects SDA and SCL with PATVAL SDA=0, SCL=1, after waiting for both high, which releases on an I2C START. After `out deadline,32` with 5000 and no START, the wait releases 5004 clks after the OUT (5002 in fast mode; D counts from the next clk, R12, and the wait releases on the next turn), with TIMEOUT = 1. |
| R25 | **Engine chaining.** With CHAIN[e] = 1, words that engine e PUSHes (including autopush) enter engine (e+1) mod 4's TX FIFO, in order, with the same blocking and overflow rules as its RX FIFO. Example: engine 0 runs UART RX and engine 1 runs SPI controller TX, so every byte received on the UART goes out on SPI with no host transactions. |
| R26 | **Debug visibility.** For any engine, the debug registers return its X, Y, ISR, OSR, D, STAMP, SNAP and DBGSTAT (including DEND), and the config registers return DPTR, and they always match the reference model. When enabled, the values are sampled within 2 cycles of the read. When disabled, they are exact. STEP[e] on a disabled engine gives exactly one issue slot. A stalled instruction stays stalled, and a delay counts down by one. Example: load `set x,5` then `jmp 0`, step once, then DBG X = 5 and PC = 1. |
| R27 | **Internal loopback bus.** With LOOPBACK = 1, every engine reads GPIO i as the wired-AND over engines e of (OE_e[i] ? OUT_e[i] : 1), with the same latency as R10. External inputs are ignored. Pins still drive per R11. This lets controller and target programs, and multiple CAN nodes, talk on chip with no external parts. Example: engine 0 runs the I2C controller and engine 1 the I2C target (address 0x42) on GPIO0/1 in loopback, and a write of 0x99 appears in engine 1's RX FIFO. |
| R35 | **Timestamps and change wait.** `in time, n` / `mov x, time` read CYCLE. `in delta, n` / `mov x, delta` read CYCLE − STAMP and then set STAMP := CYCLE (STAMP is a per-engine 32-bit register). `wait change` releases in the first slot where (GPIO & PATMASK) ≠ SNAP, then sets SNAP := GPIO & PATMASK (SNAP is per engine). A timeout releases `wait change` if D is reached first (R24). **Match stamp:** while enabled, each engine latches MSTAMP := CYCLE in the first cycle where (GPIO & PATMASK) = PATVAL becomes true. This runs on every clk, whatever the engine is executing and whoever has the turn; `mov x, since` reads CYCLE − MSTAMP, so firmware can time from an edge it noticed late (CAN resync, R32). Example: GPIO3 toggles at pad cycles 1000 and 1450. An engine looping `wait change ; in delta, 32 ; push` with PATMASK = bit 3 pushes two deltas, and the second is 450 to within one turn (448; 450 in fast mode). MSTAMP is exact. With PATVAL = bit 3, an engine that reads `mov x, since` 40 clks after GPIO3 rises at pad cycle 1000 gets CYCLE − X = 1002 (2-flop synchronizer). |
| R36 | **Data memory (DMEM).** 1024 × 32 bits in 2 banks of 512, each one `RM_IHPSG13_1P_512x32_c2_bm_bist` macro **(assumed)**. DMEM_MAP assigns each bank to one engine. Each engine has a 10-bit pointer DPTR, set by the host or by `mov dptr` / `out dptr`. With SHIFTCTRL.DMEM_PUSH = 1, every PUSH or autopush writes DMEM[DPTR] instead of the RX FIFO (it takes priority over CHAIN). With SHIFTCTRL.DMEM_PULL = 1, every PULL or autopull reads DMEM[DPTR] instead of the TX FIFO. DPTR then advances. When it passes the last word of the engine's owned banks, it wraps to the first owned word and sets DEND, which JMP DEND tests and a DPTR write clears. A DMEM push or pull never stalls, except a pull issued in the slot right after a DPTR write, a DMEM push by the same engine, or a host access to that bank, which may wait one turn for the read. In normal mode the first two never wait, because the read fits between two turns. Host access uses WRITE_DMEM and READ_DMEM (R2) while the bank's engine is disabled. Example: the host writes 0x1234 to DMEM[5], then engine 0 with DPTR = 5 and DMEM_PULL runs `pull`: OSR = 0x1234 and DPTR = 6. |

### Protocols (firmware in `sw/programs/`, each verified against an independent model)

| ID | Requirement |
|----|-------------|
| R15 | **UART TX and RX, 8N1** at any baud rate from 9600 to 3 000 000 (fractional divider, bit-period error ≤ 0.5 %). TX is idle high with LSB first. RX accepts frames with ±3 % baud mismatch, samples at mid-bit (timed from the R35 match stamp), and reports framing error (stop bit = 0) in bit 8 of the RX word. Example: 115 200 baud TX of 0x55 gives a low start bit, then alternating 1/0 bits LSB first, then a high stop bit, with every edge less than one turn (4 clks) after its ideal time and no accumulated error. |
| R16 | **SPI controller**, modes 0–3, 8–32-bit frames, SCK from 3.125 MHz (clk/16) down to 1 kHz in normal mode and from 6.25 MHz (clk/8) in fast mode, CS under program control. The device model's output delay is ≤ 20 ns. Example: mode 0 at 3.125 MHz, TX 0xA5, with MISO looped to MOSI returns 0xA5, and each SCK half-period is 8 clks (6.25 MHz and 4 clks in fast mode). |
| R17 | **SPI target**, modes 0–3, CS-framed. SCK ≤ 2 MHz in normal mode, with CS low ≥ 480 ns (24 clks) before the first SCK edge; SCK ≤ 3.5 MHz in fast mode, with CS low ≥ 180 ns (9 clks). MISO is valid ≥ 20 ns before the controller's sampling edge at the pin. Example: an external controller in mode 3 sends 0x3C and receives the word preloaded in the TX FIFO, while 0x3C appears in the RX FIFO. |
| R18 | **I2C controller** at 100 kHz and 400 kHz (±5 %; the 400 kHz setting runs at about 390 kHz in normal mode), open-drain on uio pins (drive low via OE, release for high), START, repeated START, STOP, 7-bit address, ACK/NACK reported to host, and SCL clock stretching honored. Example: a write of 0x12 to address 0x50 with the target ACKing produces START, 0xA0, ACK, 0x12, ACK, STOP, and the host reads a status word with no NACK. |
| R19 | **I2C target** with 7-bit programmable address, 100/400 kHz, ACKs its own address only, read and write transfers, and holds SCL low (stretch) while its TX FIFO is empty during a read. Example: a controller reads 2 bytes from address 0x42 after the host pushed 0xBEEF, and the controller receives 0xBE, 0xEF. A transaction to 0x43 gets NACK. |
| R20 | **Concurrency.** UART TX, SPI controller and I2C controller run simultaneously on three engines, one bank (64 instructions) each, in normal mode, and each meets the normal-mode limits of R15, R16 and R18. |
| R21 | (removed: 10BASE-T TX. Correctness depends on the external analog PHY, so it cannot be verified in software.) |
| R22 | (removed: 10BASE-T RX, for the same reason.) |
| R28 | **JTAG controller (probe)** per IEEE 1149.1. TCK ≤ 3.125 MHz in normal mode, ≤ 6.25 MHz in fast mode. TMS/TDI change on TCK falling edges and TDO is sampled on rising edges. The host supplies TMS/TDI sequences and lengths through the TX FIFO and gets TDO bits back through the RX FIFO. It supports TAP reset (≥ 5 TMS=1) and IR/DR scans of 1–65 535 bits. The test uses a TAP model with a 4-bit IR, IDCODE, BYPASS and a 16-bit user DR. Example: reset, then shift DR 32 bits, reads the model IDCODE 0x1BEEF001. IR=BYPASS with DR shift of 0xA5 returns 0xA5 delayed one bit. |
| R29 | **SWD host (probe)** per ARM ADIv5. SWCLK ≤ 3.125 MHz in normal mode, ≤ 6.25 MHz in fast mode. SWDIO is on one uio pin with turnaround. It supports line reset (≥ 50 ones), the JTAG-to-SWD switch sequence 0xE79E, and 8-bit request packets (start, APnDP, RnW, A[3:2], even parity, stop, park). It reports the 3-bit ACK (OK/WAIT/FAULT) and 32-bit data with even parity, and flags read parity errors to the host. Example: reading DPIDR from the SW-DP model returns its value (model 0x2BA01477) with ACK = OK. A model WAIT response is reported as WAIT with no data phase. |
| R30 | **PS/2 device (keyboard/mouse emulation).** CLK and DATA are open-drain on uio. The device generates a 10–16.7 kHz clock and sends 11-bit frames (start 0, 8 data LSB first, odd parity, stop 1). It checks for host inhibit (CLK held low by the host) before and during transmission, and aborts and retries the byte if inhibited before the 11th clock. It receives host-to-device frames and drives the ACK bit. Example: the host model sends 0xED, then the device pushes 0xED to the RX FIFO and transmits 0xFA preloaded by the host. A frame with bad parity is not ACKed. |
| R31 | **PS/2 host.** It receives device frames at 10–16.7 kHz, checks odd parity (via R13), and reports parity or framing errors. It sends host-to-device frames (inhibit ≥ 100 µs, request-to-send, data on device clock, ACK check). Example: the keyboard model sends 0x1C and the host reads 0x1C with no error. Sending 0xFF gets the model's ACK. |
| R32 | **CAN 2.0A/B node.** Classical CAN, 11- and 29-bit IDs, data and remote frames, at 125, 250, 500 kbit/s and 1 Mbit/s, through TXD/RXD to an external transceiver. Bit timing has a configurable sample point (50–90 % up to 500 kbit/s; 60–85 % at 1 Mbit/s, where 90 % leaves 100 ns, less than the loop delay) and SJW 1–4 time quanta, with hard sync on SOF and resynchronization on recessive→dominant edges, both timed from the R35 match stamp. Bit stuffing uses R23 (N=5, identical), with stuff-error detection. CRC-15 uses R13. It does arbitration (backs off as receiver on loss, flags the loss to the host, which re-queues the frame, and retries after bus idle), sends ACK in the ACK slot when the CRC is correct, and checks form, CRC delimiter and EOF. On a detected error it transmits an active error flag (6 dominant) and reports the error type to the host (CRC and form errors in the frame report, stuff errors through an IRQ flag, after which the host restarts the frame engine). It uses 2 engines and up to all 4 IMEM banks (256 instructions; today 216), so while CAN runs no other engine has program memory: the host loads CAN as a mode **(assumed)**. That mode uses fast mode (R9), which every rate and sample point above assumes. In normal mode the same firmware reaches 500 kbit/s with a sample point of 50–75 %. The test bus model is wired-AND with ≥ 2 independent reference nodes, ±0.5 % clock offset between nodes, and 100–250 ns transceiver loop delay. Example: we send ID 0x123 while a model sends 0x122 at the same time, so we lose arbitration on the last ID bit, receive the 0x122 frame intact, then win the bus and deliver 0x123 with ACK. |
| R33 | **Reference-model lockstep.** The instruction-set simulator / reference model (`sw/iss`) runs each regression program with the same stimulus. Its uo_out[7:1], uio_out and uio_oe on every cycle, every FIFO transfer, and DMEM contents and DPTR match the RTL. Both modes of R9 are covered. The model works at the transaction level of the host link: host operations enter it in the cycle the RTL applies them, and uo_out[0] (MISO) is checked against an SPI controller model under R2 instead. This makes it a cycle-exact environment for developing new protocol firmware without hardware. |
| R34 | **Protocols added after freeze.** After the git tag `rtl-freeze`, at least two protocols not named in this spec and not yet in `sw/protocols/` (candidates, held back until the tag: Modbus RTU, DShot, PWM/servo, quadrature decode, HD44780) are implemented as firmware and verified against independent models, with no change under `src/` since the tag. |
| R37 | **Record and replay** (firmware in `sw/programs/`, built only from R12, R35 and R36). **Record:** captures every change of up to 19 masked GPIO pins with a resolution of one engine turn (R9): 4 clks (80 ns), or 2 clks (40 ns) in fast mode. Each change is two DMEM words: a 32-bit delta (clks since the previous change), then the 19 pin bits. Gaps up to 2³² − 1 clks (85.9 s) need no keep-alive records. Capacity is 511 changes with both banks (word 0 holds the replay header). Changes must be at least K = 16 clks apart, or 8 in fast mode **(assumed)**: 4 turns, the length of the replay loop. **Replay:** drives the recorded pin states on the owned output pins. Every edge lands at its recorded time plus a constant offset, to within one turn, with no accumulated drift. Example: record an I2C write of 0x12 to 0x50 at 100 kHz from the R18 model on GPIO0/1, then replay it onto GPIO2/3 in loopback. The R18 bus model decodes the same transaction, and every replayed edge is within one turn of recorded + offset. |
| R38 | **Assembler timing check.** The assembler accepts `.timing <from>, <to>, <min>, <max>` annotations. For each one it computes the minimum and maximum clks between those labels over every path, using the ISS cycle model with blocking operations assumed not to stall. It rejects any program where a bound falls outside [min, max], and it reports cycles per loop. Example: a UART TX bit loop annotated `.timing bit, bit, 432, 436` at CLKDIV 1 (one bit is 434.03 clks, and turns are 4 clks apart) is accepted for the shipped program. Removing one delay makes the assembler fail and print the measured value. |

## Derived properties (for formal)

- P1 Any GPIO in uio with GPIO_OWN = none has uio_oe = 0.
- P2 uo_out[0] and uo_out[1] are driven only by the host link and IRQ logic, never by any engine state.
- P3 FIFO levels never exceed depth (4, or 8 when joined). A blocking PUSH or PULL, chained or not, never loses or duplicates a word: words out = words in, in order.
- P4 A disabled engine's PC, X, Y, ISR, OSR and pin outputs are unchanged from one cycle to the next, except through host INSTR, PC or STEP. In fast mode the same holds for engines 2 and 3 with no exception.
- P5 After reset, uio_oe = 0 until at least one GPIO_OWN write has occurred.
- P6 D changes only through OUT/MOV DEADLINE, OUT/MOV DEADLINE+, or the release of `wait deadline+`. The PERIOD accumulator changes only on that release.
- P7 At CLKDIV = 1.0 with no stall and delay 0, an engine's PC changes on every turn of that engine (every 4th clk, every 2nd in fast mode) and on no other clk.
- P8 IRQ flag k changes only through an engine IRQ instruction, WAIT IRQ clear-on-match, or a host write-1-to-clear.
- P9 With TX stuffing on (N, identical), the stream of line bits from `out pins,1` never contains N+1 consecutive equal bits.
- P10 For any bit sequence, TX stuffing followed by RX destuffing with the same N and mode returns the original sequence with STUFFERR = 0.
- P11 The CRC unit's next CRCVAL equals the R13 rule for every width 1–32, both rules, any POLY and any input bit.
- P12 Each IMEM bank feeds only the engine IMEM_MAP assigns it. An engine whose PC is in an owned bank executes IMEM[PC]. Formal uses the PDK behavioral model of `RM_IHPSG13_1P_64x16_c2`, and the same property holds for the flip-flop build option.
- P13 With LOOPBACK = 0, the GPIO value engines see equals the synchronized pin input. With LOOPBACK = 1, it equals the wired-AND of R27.
- P14 For any GPIO trace whose changes are ≥ K clks apart and that fits in DMEM, replay(record(trace)) equals the trace shifted by a constant, with each edge within one turn (R9). This is checked by random-trace simulation (≥ 1000 traces) and by the ISS. A bounded formal proof covers the record engine's no-missed-edge property.
- P15 Each DMEM bank is read or written only by the engine DMEM_MAP assigns it, or by the host while that engine is disabled.

## Budget

| ID | Target |
|----|--------|
| T1 | Fmax ≥ 50 MHz (period 20 ns) with WNS ≥ 0 at every corner the Tiny Tapeout IHP flow signs off. Synthesis/STA target is 55 MHz for margin **(assumed)**. The SRAM clock-to-data-out (5.05 ns at the slow 1.08 V / 125 °C corner) is in the fetch path. The next fetch address must reach the SRAM before the engine's next turn, so jumps cost no extra turn (R9). |
| T2 | Area: fits the 8x4 Tiny Tapeout tile (1724.16 × 710.64 µm, 1.225 mm²). Instruction memory is 8 × `RM_IHPSG13_1P_64x16_c2` (236.8 × 64.36 µm each). Data memory is 2 × `RM_IHPSG13_1P_512x32_c2_bm_bist` (416.64 × 191.34 µm each). Together the macros are 0.281 mm² before halos, 23 % of the tile. Synthesized standard-cell area is ≤ 65 % of the core area left after the macros and their halos **(assumed)**, leaving room for CTS and routing. |
| T3 | The full Tiny Tapeout flow and precheck pass. Hardening runs within the GitHub Actions 6-hour limit, or locally with the custom-GDS action. |
| T4 | Gate-level simulation of the R1, R2, R15, R16 and R18 tests passes on the post-P&R netlist. |
| T5 | Power: no target **(assumed)**, report the flow's estimate only. |
| T6 | By 2026-12-15 **(assumed)**, a skeleton design with all 10 SRAM macros (8 IMEM, 2 DMEM) placed, powered and wired hardens through the Tiny Tapeout CMOS5L flow and passes precheck. If it cannot, the flip-flop build option of R3 becomes the default, and the spec changes to match. |

## Out of scope

- Any protocol not listed under Protocols is not claimed. The primitives may support more, and R34 demonstrates some.
- 10BASE-T Ethernet, USB, and any protocol whose correctness depends on analog line behavior.
- JTAG TAP target emulation, SWD target emulation, CAN FD, CAN fault confinement counters (TEC/REC, error passive, bus-off) in hardware or firmware. The host may keep them from error reports.
- Line coding in hardware (NRZI, Manchester). Programs may do it in software at rates the engines can reach.
- Physical layer: transceivers, pull-ups and level shifting are external.
- I2C 10-bit addressing, Fast-mode Plus and High-speed modes. Speeds above those stated in each requirement. UART parity and flow control as hardware features (programs may add them).
- Retaining programs across power loss or deselection (the host reloads after every reset).
- Several engines executing the same IMEM bank at once.
- SRAM built-in self-test and bit-masked writes (the 64x16 macro has neither).
- A CPU core, DMA, or on-chip non-volatile memory.
- Recording changes closer than K clks apart, capturing more than DMEM holds unless the host drains it, and triggering on analog levels (R37).
- Any R7 case.
