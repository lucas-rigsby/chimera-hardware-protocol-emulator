# protocol_emulator — register map (bit positions and reset values)

This file is part of `docs/spec.md` by reference. Every register is 32 bits.
Unlisted bits and unmapped addresses read 0 and ignore writes. The access
codes are RW (read/write), RO (read-only), W1C (write 1 to clear), WO
(write-only, reads 0) and SC (self-clearing pulse, reads 0).

## Global

| Addr | Name | Bits | Access | Reset |
|------|------|------|--------|-------|
| 0x00 | CTRL | [3:0] EN RW; [7:4] RESTART SC; [11:8] DIVSYNC SC; [15:12] STEP SC | — | 0x00000000 |
| 0x01 | FLAGS | [3:0] TXOVF; [7:4] RXUNF; [11:8] RXOVF; all W1C | W1C | 0 |
| 0x02 | FIFO_LEVEL | engine e: [8e+3:8e] TX level, [8e+7:8e+4] RX level (0–8) | RO | 0 |
| 0x03 | IRQ | [7:0] flags W1C; [15:8] IRQ_MASK RW; [19:16] RXIE RW; [23:20] TXIE RW | — | 0 |
| 0x04 | CYCLE | [31:0] cycle counter, +1 per clk, wraps | RO | 0 |
| 0x05 | GPIO_IN | [18:0] GPIO as engines see it (after LOOPBACK and sync) | RO | 0 |
| 0x06 | GPIO_OWN0 | GPIO i (0–9) owner at [3i+2:3i] | RW | 0 |
| 0x07 | GPIO_OWN1 | GPIO i (10–18) owner at [3(i−10)+2:3(i−10)] | RW | 0 |
| 0x08 | IMEM_MAP | bank b engine at [2b+1:2b] | RW | 0x000000E4 (bank b → engine b) |
| 0x09 | CHAIN | [3:0] | RW | 0 |
| 0x0A | LOOPBACK | [0] LOOPBACK; [1] FAST (fast mode, R9; write it only with all engines disabled, it takes effect when CYCLE[1:0] returns to 0) | RW | 0 |
| 0x0B | DMEM_MAP | DMEM bank b engine at [2b+1:2b], b = 0–1 | RW | 0x00000004 (bank 0 → engine 0, bank 1 → engine 1) |

Owner code: 0 = none, 1–4 = engine 0–3. Codes 5–7 also mean none.

## Engine e config (base 0x10 + 16e, k = offset)

| k | Name | Bits | Reset |
|---|------|------|-------|
| 0 | CLKDIV | [15:8] FRAC; [31:16] INT (0 means 65536). INT below 4 (below 2 in fast mode) gives a slot every turn (R9) | 0x00010000 (1.0) |
| 1 | EXECCTRL | [7:0] WRAP_BOTTOM; [15:8] WRAP_TOP; [20:16] JMP_PIN; [23:21] SIDE_COUNT (0–5); [24] SIDE_OPT; [25] SIDE_PINDIR; [26] STATUS_SEL (0 TX, 1 RX); [30:27] STATUS_N | 0x0000FF00 |
| 2 | SHIFTCTRL | [0] AUTOPUSH; [1] AUTOPULL; [2] IN_SHIFTDIR (1 = right); [3] OUT_SHIFTDIR (1 = right); [9:4] PUSH_THRESH; [15:10] PULL_THRESH (0 or ≥ 32 means 32); [16] FJOIN_TX; [17] FJOIN_RX; [18] DMEM_PUSH; [19] DMEM_PULL | 0x0000000C |
| 3 | PINCTRL | [4:0] OUT_BASE; [10:5] OUT_COUNT (0–32); [15:11] SET_BASE; [19:16] SET_COUNT (0–8); [24:20] IN_BASE; [29:25] SIDE_BASE | 0 |
| 4 | PC | [7:0]; a write jumps (isa.md §6) | 0 |
| 5 | INSTR | [31:0] WO; a write queues one instruction (isa.md §3) | — |
| 6 | CRCCFG | [4:0] WIDTH−1; [5] RULE (0 LSB, 1 MSB); [7:6] SOURCE (0 off, 1 IN, 2 OUT, 3 reserved) | 0 |
| 7 | CRCPOLY | [31:0] | 0 |
| 8 | CRCVAL | [31:0]; a write initializes it (masked to the width) | 0 |
| 9 | STUFFCTRL | [3:0] N (2–8 in mode identical, 1–8 in mode ones; other values are R7 cases); [4] MODE (0 identical, 1 ones) | 0x00000005 |
| 10 | PATMASK | [18:0], one bit per GPIO; [31:19] read as 0, writes ignored | 0 |
| 11 | PATVAL | [18:0]; [31:19] read as 0, writes ignored | 0 |
| 12 | PERIOD | [7:0] FRAC; [23:8] INT (R12, `wait deadline+`); [31:24] read as 0, writes ignored | 0 |
| 13 | DPTR | [9:0]; a write clears DEND (R36) | 0 |
| 14 | MSTAMP | [31:0] RO: CYCLE when the pattern match last began (R35, isa.md §7); writes ignored | 0 |
| 15 | reserved | — | 0 |

## Engine e debug, read-only (base 0x50 + 8e)

| k | Name | Bits |
|---|------|------|
| 0 | DBG_X | X |
| 1 | DBG_Y | Y |
| 2 | DBG_ISR | ISR |
| 3 | DBG_OSR | OSR |
| 4 | DBG_D | D (deadline) |
| 5 | DBGSTAT | [5:0] isr_count; [11:6] osr_count; [13:12] phase (0 run, 1 stall, 2 delay); [18:14] delay_cnt; [19] TIMEOUT; [20] STUFFERR; [24:21] tx_run; [28:25] rx_run; [29] exec/INSTR pending; [30] enabled; [31] DEND |
| 6 | DBG_STAMP | STAMP (R35) |
| 7 | DBG_SNAP | SNAP (R35) |

After reset, osr_count reads 32 (empty) and isr_count reads 0. These are the
only non-zero debug reset values.
