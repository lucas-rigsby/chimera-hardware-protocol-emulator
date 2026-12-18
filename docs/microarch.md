# protocol_emulator — microarchitecture

This document bridges `docs/spec.md` and the RTL. Every structure cites the
requirement it serves. No reference model exists yet: the widths below are
fixed by the spec, and the reference model (`sw/iss`, R33) must follow this
document's cycle behavior.

Timing estimates assume about 0.3 ns per logic level at the slow corner
(1.08 V, 125 °C). This is a planning number to replace with real data from the
first synthesis run. SRAM clock-to-data-out is 5.05 ns at the same corner (PDK
datasheet).

## 1. Block diagram

```mermaid
flowchart LR
  pins_in["ui_in[7:0], uio_in[7:0]"] --> isync["in_sync<br/>2-FF x16"]
  rstn["rst_n"] --> rsync["rst_sync"]
  isync -- "host_sck/cs_n/mosi (3)" --> host["host_spi"]
  isync -- "gpio_sync[18:0]" --> gpio["gpio<br/>loopback + owner mux<br/>+ output flops"]
  gpio -- "gpio_in_eng[31:0]" --> eng0["engine 0"]
  gpio -- "gpio_in_eng[31:0]" --> eng1["engine 1..3"]
  host -- "reg bus: addr[7:0], wdata[31:0], we, re" --> csr["csr<br/>global regs + read mux"]
  csr -- "per-engine cfg" --> eng0
  csr -- "per-engine cfg" --> eng1
  csr -- "rdata[31:0]" --> host
  host -- "imem port: addr[7:0], wdata[31:0], we, re" --> imem["imem<br/>4 banks x 2 SRAM 64x16"]
  csr -- "IMEM_MAP[7:0]" --> imem
  eng0 -- "fetch_addr[7:0]" --> imem
  imem -- "instr[31:0], fetch_ok" --> eng0
  eng1 <--> imem
  host -- "push/pop e, wdata[31:0]" --> fifo["fifo x4<br/>8x32 each, split/join"]
  eng0 <-- "pull/push, data[31:0], full/empty" --> fifo
  eng1 <--> fifo
  fifo -- "rdata[31:0], levels" --> host
  eng0 -- "irq set/clr[7:0]" --> irq["irq_flags + host_irq"]
  eng1 --> irq
  irq -- "flags[7:0]" --> eng0
  irq -- "HOST_IRQ" --> uo1["uo_out[1]"]
  eng0 -- "pin_out_next/oe_next[31:0]" --> gpio
  eng1 --> gpio
  gpio -- "uo_out[7:2], uio_out, uio_oe" --> pins_out["pads"]
  host -- "MISO" --> uo0["uo_out[0]"]
  cyc["cycle_ctr 32b"] --> csr
  cyc -- "CYCLE[31:0]" --> eng0
  cyc -- "CYCLE[31:0]" --> eng1
  eng0 -- "dmem addr[9:0], wdata[31:0], we, re" --> dmem["dmem<br/>2 banks x SRAM 512x32"]
  dmem -- "rdata[31:0]" --> eng0
  host -- "dmem port: addr[9:0], wdata[31:0], we, re" --> dmem
  csr -- "DMEM_MAP[3:0]" --> dmem
```

| Module | Serves | Contents |
|--------|--------|----------|
| `rst_sync` | R1 | 2-FF reset synchronizer: async assert, sync deassert |
| `in_sync` | R2, R10 | 2-FF synchronizer on each of ui_in[7:0] and uio_in[7:0] (16 independent 1-bit levels) |
| `host_spi` | R2, R4, R5 | oversampled SPI target, command FSM, byte and word assembly, MISO shift register |
| `csr` | register map, R1, R6 | global registers, per-engine config storage, debug read mux, cycle counter |
| `imem` | R3, P12 | 4 banks; each bank is 2 × `RM_IHPSG13_1P_64x16_c2` (or the flip-flop build option); per-bank port mux |
| `dmem` | R36, P15 | 2 banks of `RM_IHPSG13_1P_512x32_c2_bm_bist` (A_BM tied to all ones, BIST tied off, A_DLY = 1); per-bank port mux between the owning engine and the host |
| `engine` ×4 | R8–R14, R23–R26, R35, R36 | fetch/execute, X, Y, ISR, OSR, deadline D + PERIOD accumulator, STAMP, SNAP, DPTR + DMEM prefetch buffer, clock divider, CRC, stuffing, pattern, side-set, pin state |
| `fifo` ×4 | R4, R25, P3 | 8 × 32 storage per engine, split 4+4 or joined 8 |
| `irq_flags` | R6, R8, P8 | 8 shared flags with set/clear arbitration, HOST_IRQ |
| `gpio` | R11, R27, P1, P13 | loopback wired-AND, owner mux, output flops |

## 2. Pipeline

### Engine: fetch and execute share one cycle

The fetch loop is one cycle. The SRAM samples `fetch_addr` on clk edge k and
returns `instr` about 5 ns later. In cycle k the engine decodes and executes
`instr`, computes `next_pc` combinationally, and presents it as `fetch_addr`
for edge k+1. All engine state updates at edge k+1. This gives one instruction
per clk with no jump penalty (R9).

The invariant is **`instr` during cycle k = IMEM[pc] where pc is the register
value during cycle k**, provided `fetch_ok` = 1 (P12). Each bank re-reads every
cycle, even while stalled or disabled, so `instr` is always fresh.

| Stage | Computed in cycle k | Registers at edge k+1 | Est. depth |
|-------|---------------------|------------------------|-----------|
| F/E (fetch loop) | SRAM read (5.05 ns) → bank select (pc[7:6]) → field select → condition (X≠Y, X==0, PIN, !PIN, PATTERN, TIMEOUT, STUFFERR, STUFFED, !OSRE) → stall resolve → next_pc mux (pc+1, wrap, jmp target, OUT/MOV PC, host write, RESTART) → fetch_addr | pc, delay_cnt, state | 5.05 ns + ~21 levels ≈ 12.3 ns incl. setup |
| F/E (datapath) | src mux → 32-bit barrel shift (IN/OUT n = 1–32) → ISR/OSR/X/Y/D next; CRC ≤ 8 steps (R13); DMEM write data = pushed ISR → SRAM A_DIN | X, Y, ISR, OSR, shift counts, T, CRCVAL | ≈ 10.8 ns; CRC path ≈ 14.5 ns |
| F/E (pins) | OUT/SET/MOV/side-set → pin window rotate and mask → per-engine pin_next/oe_next → owner mux | engine pin state **and** top-level output flops | ≈ 10.8 ns |

Latencies, checked against the spec:

| Path | Cycles | Spec |
|------|--------|------|
| Instruction issue rate at CLKDIV = 1.0 | 1 per clk, including taken JMP, wrap, OUT/MOV PC, EXEC | R9 |
| Instruction issued at edge k → pin visible | right after edge k+1. The output flops take the owner-muxed *next* pin value, so outputs stay registered | R10, P2 |
| Pad input change → first sync flop captures at edge j → visible to the instruction issued at edge j+1 | 2-FF; round trip `set pins` → `wait pin` = 3 clks | R10 |
| SCK rise at pin → next MISO bit valid at pin | 50.5–70.5 ns (5 pad + ≤ 20 align + 20 + 20 + 0.5 + 5 pad) | R2: ≤ 75 ns, ≥ 40 ns hold |
| RX_POP streaming throughput at 8 MHz | 7.94 Mbit/s for 64 words | R5: ≥ 6 |
| Source change → HOST_IRQ | 1 (registered OR of registered sources) | R6: ≤ 2 |
| Host register read | registered on the last address bit, then shifted out after the dummy byte (≥ 1 µs later) | R2 |

### Issue slots, delay and stalls

- `slot_en` comes from the clock divider (R9). The divider has a 16-bit
  integer down-counter plus an 8-bit fractional accumulator, `acc += f`. At
  each slot it reloads N−1, plus 1 when `acc` carries. So slots are N or N+1
  clks apart and average N + f/256. CLKDIV = 1.0 gives slot_en = 1 every clk.
  N = 0 behaves as 65536 (the spec does not use it).
- An engine **issues** in a cycle when `state==RUN && slot_en && fetch_ok`, or
  when STEP or INSTR is applied. Side-set is applied at issue even if the
  instruction then stalls (matches PIO).
- Delay counts down in slots after the instruction completes. A stalled
  instruction re-evaluates its condition each slot. `next_pc` = pc while
  stalled or delaying, and the SRAM re-reads the same word.
- **EXEC** (MOV/OUT EXEC) loads `exec_reg`. The next slot executes `exec_reg`
  instead of `instr`, and the PC is not advanced by the exec'd slot unless the
  exec'd instruction changes it.
- **INSTR** (host): the written word is injected into the next issue slot in
  place of `instr`, ahead of any pending SRAM instruction. If the engine is
  disabled, it runs as a one-slot STEP (R14).
- **STEP** (R26): on a disabled engine, gives exactly one issue opportunity at
  the next cycle with `fetch_ok`, ignoring `slot_en`. A stalled instruction
  stays stalled, and a delay counts down by one.

## 3. Datapath widths

| Bus | Width | Why |
|-----|-------|-----|
| `instr` | 32 | R8. Spare argument bits hold assembler-generated **predecode** fields (see risk R-1). |
| `pc`, `fetch_addr`, jump target, wrap top/bottom | 8 | 256 words (R3) |
| bank select | 2 = pc[7:6] | 4 banks of 64 (R3) |
| SRAM A_ADDR per macro | 6 = pc[5:0] | 64 words |
| X, Y, ISR, OSR, CRCVAL, CRCPOLY | 32 | R8, R13 |
| D (deadline), STAMP, CYCLE | 32 | R12, R35; "D reached" = MSB of (CYCLE − D) is 0 |
| PERIOD / its accumulator | 24 + 8 / 8 | R12 |
| SNAP | 19 | R35 (masked GPIO) |
| DPTR / DMEM address | 10 | R36: 1024 words; bank = DPTR[9] |
| DMEM prefetch buffer | 32 + valid | R36 read clk |
| ISR/OSR shift counters | 6 (0–32) | R8 autopush/autopull thresholds 1–32 |
| delay counter | 5 | R8 (delay field 5 bits) |
| side-set field | 5 | R8 |
| CLKDIV | 16 int + 8 frac | R9 |
| CRC width config | 5 (W−1) | R13: W = 1–32 |
| CRC bits per instruction | ≤ 8 | R13 (8 unrolled steps, risk R-3) |
| stuff run length / counters | 4 each (N 1–8, counts 0–8) | R23 |
| GPIO vector (engine view) | 32, indices 19–31 tied 0 | pin windows wrap modulo 32 |
| GPIO physical | 19 | pin table |
| PATMASK / PATVAL | 32 stored, 19 used | R24 |
| GPIO_OWN | 19 × 3 | register map |
| FIFO storage | 8 × 32 per engine | R4 |
| FIFO level | 4 (0–8) | R4 |
| IRQ flags | 8 | R6, R8 |
| cycle counter | 32, wraps | register map |
| host SPI bit counter / byte counter | 3 / 8 | R2 |
| reg bus address / data | 8 / 32 | register map up to 0x6F |

**Reset scope (R1):** reset clears every control and state register,
including X, Y, ISR, OSR, D, PERIOD accumulator, STAMP, SNAP, DPTR, DEND, CRCVAL, delay, pin state and exec_reg. This keeps
the RTL in lockstep with the ISS (R33). It does not clear FIFO storage words,
which can't be observed once the pointers are reset, or the SRAM.

## 4. FSMs

### Host SPI command FSM (`host_spi`)

```mermaid
stateDiagram-v2
  [*] --> IDLE
  IDLE --> CMD: CS_n low
  CMD --> ADDR: byte = 01..06
  CMD --> WDATA: byte = 10..13 (TX_PUSH)
  CMD --> DUMMY: byte = 20..23 (RX_POP)
  CMD --> IGNORE: other byte
  ADDR --> ADDR: DMEM high byte
  ADDR --> WDATA: WRITE_REG / _IMEM / _DMEM
  ADDR --> DUMMY: READ_REG / _IMEM / _DMEM
  DUMMY --> RDATA: 8 bits
  WDATA --> WDATA: every 32 bits = one word
  RDATA --> RDATA: every 32 bits = one word
  IGNORE --> IGNORE
  note right of IGNORE: any state goes to IDLE when CS_n rises
```

- **Encoding:** 3-bit binary, IDLE = 0. Seven states are used. The unused
  code does nothing until CS_n rises, like IGNORE, so CS_n rising always
  recovers to IDLE.
- **Reset state:** IDLE.
- **Synchronizers:** SCK through 3 flops (the third for edge detection),
  CS_n and MOSI through 2. CS_n is used as a level.
- **Addresses** increment after every complete word for REG, IMEM and DMEM
  (10 bits). R2 states the increment for REG and IMEM; DMEM does the same.
- **Partial words:** a partial word at CS_n rise is dropped (R2).
- **Write actions** fire one cycle after the 32nd bit of a word: reg write,
  IMEM or DMEM write (bank port taken for 1 cycle), or TX FIFO push (on full:
  drop and set TXOVF). The address steps in the cycle after the strobe.
- **Read actions.** The word goes into the MISO shift register at the word
  boundary (the SCK rising edge that completes the dummy byte or the previous
  word). MISO is that register's MSB, a flop, so it changes 2–3 clk after the
  SCK rising edge reaches the pad (40–60 ns, R2).
  - READ_REG takes core's combinational `reg_rdata` at the boundary.
  - READ_IMEM / READ_DMEM strobe the memory read at the SCK rising edge before
    the boundary and capture the word the cycle after (one-cycle SRAM latency).
  - RX_POP **peeks** at the FIFO head at the boundary (0 if empty) and
    **commits** at the word's first SCK rising edge, when the host takes its
    MSB: it pops the word, or, if the FIFO was empty at the peek, sets RXUNF
    (`h_rxunf`) without popping.
- **Read-ahead.** Every read ends with one more boundary after its last word,
  because the FSM cannot know the host will raise CS_n. Its effects are
  harmless: a READ_REG of the next address has no side effect (no register
  has a read side effect), an RX_POP peek is never committed so no word is
  lost, and core drops an IMEM/DMEM read of a bank whose owner engine is
  enabled, so the read-ahead never takes an engine's port (§6).

### Engine issue control (`engine`)

```mermaid
stateDiagram-v2
  [*] --> DISABLED
  DISABLED --> RUN: EN=1
  RUN --> STALL: wait/irq-wait false, blocking PUSH full or PULL empty
  STALL --> RUN: condition met (or timeout)
  RUN --> DELAY: completes with delay > 0
  STALL --> DELAY: completes with delay > 0
  DELAY --> RUN: delay_cnt reaches 0
  RUN --> DISABLED: EN=0
  STALL --> DISABLED: EN=0 (stall remembered)
  DELAY --> DISABLED: EN=0 (delay remembered)
```

- **Encoding:** a 1-bit `enabled` plus a 2-bit phase {RUN = 0, STALL = 1,
  DELAY = 2}. Phase 3 is unused and decodes as RUN. DISABLED remembers the
  phase so enabling resumes exactly where it stopped (R14).
- **Reset state:** disabled, phase RUN.
- **RESTART** forces phase RUN, delay_cnt = 0, pc = WRAP_BOTTOM, and clears
  the ISR/OSR counts and stuff counters.

The clock divider, CRC, stuff counters and FIFO pointers are counters with no
unused states. FIFO pointers are 3-bit and wrap modulo 8, so every value is
legal.

## 5. Clocks, resets, crossings

| Domain | Clock | Frequency | Reset |
|--------|-------|-----------|-------|
| core | clk | 50 MHz | `rst_n` → `rst_sync` (async assert, 2-FF sync deassert) → `rst_core_n` |

The SRAM macros run on `clk`. The A_CLK pin is driven from the clock tree, not
gated.

| Signal | Width | From → to | Mechanism | Why safe |
|--------|-------|-----------|-----------|----------|
| ui_in[7:0], uio_in[7:0] | 16 × 1 | pads (async) → core | 2-FF per bit (`rtl/sync/sync_2ff.v`) | Each pin is an independent level. Multi-pin patterns (R24) can see bits move up to 1 clk apart, which is acceptable because every claimed protocol has setup/hold ≫ 20 ns between its signals (see risk R-6). |
| HOST_SCK/CS_n/MOSI | 3 of the above | pads → host_spi | same 2-FF, plus a third flop on SCK and CS_n for edge detection | R2 timing guarantees ≥ 3 samples per SCK phase |
| rst_n | 1 | pad → core | `rst_sync` | async assert, sync deassert |

The design has no other crossings.

## 6. Interfaces between blocks

| Interface | Rule |
|-----------|------|
| engine ↔ imem | `fetch_addr[7:0]` is combinational in cycle k−1 and sampled at edge k. `instr` and `fetch_ok` are valid ≈ 5 ns into cycle k. `fetch_ok` = 1 if the bank at pc[7:6] is mapped to this engine and was not taken by the host at edge k. Engines do not issue when `fetch_ok` = 0. |
| engine ↔ dmem | Each bank's port serves its DMEM_MAP owner, or the host while that owner is disabled (P15). A push drives `addr = DPTR`, `wdata = ISR`, `we` in its issue cycle. The engine keeps a 1-word prefetch buffer holding DMEM[DPTR]: after a pull it reads DPTR+1 in the same cycle, so back-to-back pulls never stall. In the cycle after a DPTR write, its own push, or a host access, the buffer is stale and is refilled, so a pull issued then waits one clk (R36 read clk). |
| engine ← cycle_ctr | One shared 32-bit CYCLE, registered. "D reached", `in time` and `in delta` read it. "D reached" depends only on registers (CYCLE, D), so it is computed at the start of the cycle in parallel with the SRAM read and stays off the fetch-loop critical path. |
| engine ↔ imem (SRAM) | Each bank's port reads its IMEM_MAP owner's `fetch_addr` (= next PC) at every edge, so `instr` = bank `dout` selected by pc[7:6] after the edge, one-cycle registered read. The map used is the one that holds after the edge (a same-edge IMEM_MAP write takes effect at once). |
| host ↔ imem | 1-cycle write or read strobe with addr and data. It takes the bank's port for that edge. Legal only while the bank's engine is disabled (R7). Read data (`imem_rdata`) is valid in the cycle after the strobe. core **drops** a host read of a bank whose owner engine is enabled (no port taken, `fetch_ok` unaffected): host_spi's read-ahead (§4) would otherwise steal an engine's fetch. Writes are not filtered (R7). |
| host ↔ dmem | Same rules as IMEM, per DMEM bank (DMEM_MAP). Each bank port serves, in priority order: the host; the owner engine's push write at DPTR; otherwise a read of the owner's next DPTR (`dmem_next`). The DMEM_FRESH and busy rules of R36 mean no write-to-read bypass is needed. Host reads of an enabled owner's bank are dropped as for IMEM. |
| engine → fifo (push) | `push` with `data` in cycle k, accepted at edge k+1 when `!full`. The target is the engine's RX FIFO, or the next engine's TX FIFO when CHAIN[e] = 1. A blocking push stalls on full. A non-blocking push on full drops the word and sets RXOVF. |
| fifo → engine (pull) | `pull` in cycle k with `!empty`. The head word is combinational and the pop happens at edge k+1. A blocking pull stalls on empty. A non-blocking pull copies X to OSR. |
| host ↔ fifo | `push`/`pop` 1-cycle strobes from host_spi. Full and empty are checked in the same cycle. Overflow sets TXOVF. RX_POP reads the head (`h_rxpop_data`, 0 if empty) and `h_rx_empty` at the peek, then sends either `h_rxpop` or `h_rxunf` (sets RXUNF, no pop) at the commit (§4). |
| FIFO arbitration | Each FIFO end has one writer and one reader: the TX write end belongs to the host or the chained engine (R7 forbids both), the TX read end to the engine, the RX write end to the engine, and the RX read end to the host. So no FIFO end ever has two users in a cycle. |
| reg bus | `we`/`re` are 1-cycle strobes with addr and wdata. `rdata` is combinational from csr and captured by host_spi at the next edge. Writes to engine config while the engine is enabled are R7-illegal, except CTRL, PC and INSTR. |
| engine ↔ irq_flags | Each engine drives `set[7:0]` and `clr[7:0]` for one cycle. Next flag = (flag & ~(clr_eng \| clr_host)) \| set_eng, so **set wins** a same-cycle conflict. If several engines are waiting on a flag with clear-on-match, they all release in the same cycle (P8). |
| engine → gpio | `pin_next[31:0]`, `oe_next[31:0]` and `pin_q`/`oe_q` (current). The output flops capture owner-mux(pin_next). Loopback uses the registered values. |
| csr → engines | Static config while the engine is enabled (R7), so the fetch loop does not depend on host timing. |

## 7. Risks

| ID | Risk | Plan if it bites |
|----|------|------------------|
| R-1 | **Fetch-loop timing (T1).** The SRAM's 5.05 ns plus decode, condition, stall resolve and next-PC mux is estimated at ≈ 12.3 ns of 20 ns. Uncertainty: the gate delay estimate and the unpublished SRAM setup time. | (a) The assembler emits predecode fields into spare instruction bits (one-hot opcode class, next-PC source select), which cuts decode levels at no area cost. (b) Run synthesis plus STA on the engine early (week 1). (c) Last resort: drop to 40 MHz, which would be a spec change to T1, R9 and protocol rates. |
| R-2 | **SRAM integration (T6).** 8 macros, power-stripe plugin, antenna diodes, DRC waivers. The 64x16 macro itself is not silicon-proven. | Skeleton hardening run by 2026-12-15. The flip-flop IMEM option is behind the same `imem_bank` interface and tested in the same regression (R3). |
| R-3 | **CRC over n = 1–32 bits in one cycle.** A 32-step unrolled CRC with variable POLY, width and rule is ≈ 37 ns deep and roughly 25k cells for 4 engines, so it misses T1 and T2. | Limit the CRC unit to ≤ 8 bits per IN/OUT. Bits are taken straight from OSR/source low or high bits, with no barrel shift, giving ≈ 14.5 ns. Every claimed protocol feeds the CRC 1 bit at a time. Adopted in R13 and R7. |
| R-4 | **Area (T2).** Re-estimated for v3 at ≈ 3,830 flops: 472 per engine before v3, minus the 32-bit T, plus about 166 for D, the PERIOD accumulator, PERIOD, STAMP, SNAP, DPTR and the prefetch buffer, giving ≈ 606 per engine. Add 264 per FIFO pair and ~350 global. Logic is ≈ 0.52 mm², against ≈ 0.944 mm² of the 1.225 mm² tile left after the 0.281 mm² of macros: about 55 %, inside the 65 % budget. | Measure at the first synthesis. Area levers: share one barrel shifter between IN and OUT per engine; drop PERIOD to 16+8 bits; cut FIFO depth to 2+2 (would be a spec change to R4). |
| R-8 | **10 macros in one tile (T6).** 8 × 64x16 for IMEM plus 2 × 512x32 for DMEM (416.64 × 191.34 µm each). That means more power-stripe and pin interactions, and the 512x32 is the same macro PRISM integrated. | Copy PRISM's 512x32 tie-offs and PDN connections. The T6 skeleton run includes all 10 macros. If DMEM integration fails, R36 falls back to flip-flop DMEM of 2 × 64 words. That would be a spec change, cutting record capacity to 63 changes. |
| R-5 | **Host MISO hold margin (R2).** The worst case of 70.5 ns is only 4.5 ns inside the 75 ns limit. | Launch MISO from the first sync flop's edge detect, saving one clk (20 ns), at the cost of using a single-flop-synchronized SCK. Alternatively, relax R2 to ≤ 90 ns, which still gives ≥ 30 ns setup at 8 MHz. |
| R-6 | **Multi-pin sampling skew (R24, R27).** Independently synchronized pins can appear one clk apart. | Document it in docs/isa.md. Protocol programs confirm patterns by re-checking after 1 slot where it matters (e.g. I2C START). Each protocol model randomizes edge phase, so the tests exercise this. |
| R-7 | **Verification of cycle-exact lockstep (R33).** The ISS must model slot_en, stalls, side-set-on-stall, EXEC, INSTR/STEP, and the FIFO and IRQ arbitration rules exactly as written here. | Write the ISS from this document. Any RTL/ISS mismatch is resolved by changing this document first. |

## Implementation status (2026-12-04)

| Block | File | State |
|-------|------|-------|
| `engine` | `rtl/engine.v` | ISA v4 plus the R35 match stamp, complete. One always block mirrors `System._eval_engine` / `_execute` rule for rule. Pin state is 19 bits (GPIO 19–31 do not exist). The divider counter is 17 bits so INT = 0 behaves as 65536 exactly. |
| `core` | `rtl/core.v` | 4 engines, FIFOs, IRQ flags, sticky flags, register file and read mux, GPIO owner mux, output flops, loopback, input synchronizers, cycle counter. IMEM and DMEM through the wrappers below. |
| `imem`, `imem_bank` | `rtl/imem.v`, `rtl/imem_bank.v` | 4 banks, each 2 × `RM_IHPSG13_1P_64x16_c2` (`FLOP_MEM` = 0) or a flip-flop array with the same registered read (`FLOP_MEM` = 1, the R3 build option). Per-bank port mux: host, else owner's fetch address. |
| `dmem`, `dmem_bank` | `rtl/dmem.v`, `rtl/dmem_bank.v` | 2 banks, each one `RM_IHPSG13_1P_512x32_c2_bm_bist` (BM all ones, BIST off) or flip-flops. Port mux: host, push write, prefetch read. |
| `host_spi` | `rtl/host_spi.v` | Complete (§4). |
| top level | `rtl/tt_um_lucas_rigsby_protoemu.v` | `rst_sync`, `host_spi`, `core`; pinout as in spec.md. Hardening project in `asic/protoemu` (T6 floorplan). |

**Verification (R33).** `tb/test_core_lockstep.py` runs `core` in lockstep with `sw/iss`: after every clk edge it compares 35 registers in each of the 4 engines, the FIFO levels, IRQ flags, sticky flags, registered pins and HOST_IRQ.
- Random legal programs on all engines (the model's `rand_word`, `rand_engine_cfg`), a stuffing-biased set, and every config in `boundary_engine_cfgs`.
- `tb/iss_trace.py` records any model run (host operations and pad levels per cycle) and replays it into the RTL. All 20 spec examples in `DIRECTED` pass this way: CRC, DMEM, chaining, EXEC/INSTR, STEP, loopback, record/replay.
- One sigrok-refereed run per claimed protocol (R15–R19, R28–R32) also passes in lockstep, about 320 000 cycles.
- Three deliberate RTL bugs (deadline arming, `jmp stuffed`, wrap) each made the suite fail.
- The suite runs twice: `make core` on the IHP SRAM behavioral models (`-DSIM -DFUNCTIONAL`) and `make core_ff` on the flip-flop build option. `lockstep_host_memory` adds 300 random host IMEM/DMEM writes, reads and map changes, and the twin checks every host read word.
- `tb/test_top.py` (`make top`) drives the chip only through its pins: a mode-0 SPI controller with 61 ns phases that checks MISO stays stable 38 ns after each SCK rise. A monitor mirrors every host strobe into the ISS, which runs in lockstep as above. Tests: registers, memories, the echo and blink programs with FIFOs, and random transactions. A bit-shift mutant in `host_spi` and a pop-on-empty mutant each made it fail.
- `asic/protoemu/test` is the standalone pin-level test that the hardening project also runs at gate level.

**First area numbers (2026-12-02).** Yosys 0.71 `synth` + ABC mapped to the IHP `sg13cmos5l_stdcell` slow-corner library (1.08 V, 125 °C; IHP-Open-PDK `2bbec755`. Tiny Tapeout precheck pins `89d42ee6` (`tt-gds-action` `precheck/action.yml`), whose standard-cell liberty files are byte-identical, so these numbers hold for it; its cell Verilog only adds optional power pins for gate-level simulation), before placement, buffering or CTS. Memories excluded: the chip uses SRAM macros.

| Block | Cells | Area (µm²) | × count | Total (µm²) |
|-------|-------|-----------|---------|-------------|
| `engine` | 13 054 (437 flops) | 141 767 | 4 | ≈ 571 000 |
| `pe_fifo` (8 × 32) | — | 27 950 | 4 | ≈ 112 000 |
| `core` glue: config and global registers (1 465 flops), muxes, read mux | — | ≈ 138 000 (152 788 minus the 4-word token memories) | 1 | ≈ 138 000 |
| **Total** | | | | **≈ 821 000** |

That is **87 % of the 0.944 mm² left after the macros**, against the 65 % budget in T2 (≈ 613 000 µm²), before `host_spi` is added. **R-4 has bitten: about 210 000 µm² (25 %) has to go.**

Where the engine's area goes (ablations, same flow):

| Stubbed out | Engine area | Saved |
|---|---|---|
| nothing | 141 767 | — |
| the 8-step CRC unroll (R13) | 94 774 | **46 993 (33 %)** |
| the pin-window writer (OUT/SET/MOV pins, pindirs, side-set) | 131 626 | 10 141 (7 %) |
| both | 84 044 | 57 723 (41 %) |

Each CRC step selects the MSB tap from a variable-width register, re-applies the width mask and picks its data bit by variable index; the unroll repeats that 8 times. Levers, cheapest first:
1. **CRC restructure, RTL only, same semantics:** keep the register left-aligned in MSB mode (fixed tap at bit 31, no per-step mask), align the poly once, pre-order the ≤ 8 data bits with one small shift. Lockstep proves equivalence.
2. **Pin windows as rotate-and-mask:** one 32-bit rotate of the value and of the count mask instead of 19 variable-index muxes per call site.
3. **Config storage:** PATMASK/PATVAL to 19 bits (104 flops); R-4's PERIOD 16 + 8.
4. **Spec changes, if 1–3 fall short:** CRC at ≤ 4 or 1 bit per IN/OUT (R13), or FIFO 2 + 2 (R4).

**After levers 1 and 2 (same flow, same day).** Both are done: one shared CRC instance (the IN and OUT paths used to have one each) on a left-aligned datapath, and rotate-and-mask pin windows. The lockstep suite still passes, plus a new randomized CRC test over every width, rule and shift source (`lockstep_crc_random`, which caught a deliberate bit-order mutant).

| Block | Before (µm²) | After (µm²) |
|---|---|---|
| `engine` | 141 767 | ≈ 113 900 (−20 %) |
| 4 × `engine` | ≈ 571 000 | ≈ 455 800 |
| `pe_fifo` × 4 | ≈ 112 000 | ≈ 112 000 |
| `core` glue | ≈ 138 000 | ≈ 138 000 |
| **Total** | **≈ 821 000** | **≈ 706 000** (75 % of 0.944 mm²) |

**Lever 3 (narrower config storage, regmap change).** PATMASK and PATVAL hold [18:0], one bit per GPIO; PERIOD is 16.8 fixed point (regmap.md, R12). Every protocol in the repo fits: the longest PERIOD is RC5 at 44 450 clks. Synthesized core: 720 343 → 707 013 µm² (−13 300), so the total is now **≈ 693 000 µm² (73 %)**, about 80 000 µm² over the 65 % budget.

Is 65 % the right line? T2 marks it *assumed*: it is headroom for buffering, resizing, CTS and hold repair (typically +10–25 % on this number), for `host_spi`, and for routing around the macros. The real test is a trial hardening run of the core at its current size, which says whether more cuts (lever 4, a spec change) are needed at all.

**Whole chip (2026-12-04).** Same flow on `tt_um_lucas_rigsby_protoemu` with the SRAM wrappers, `host_spi` and `rst_sync`: **695 099 µm²**, 55 493 cells, macros excluded. That is 74 % of the 0.944 mm² left after the macros (by T6's measure the macros take 23.3 % of the 1.208 mm² core, leaving 0.927 mm², so 75 %). The token-sized flip-flop memories are gone, which offsets `host_spi`.

**Trial hardening (2026-12-04), `asic/protoemu` on the T6 floorplan, private repo `tt-protoemu`.** It does not fit yet.

| Run | Change | Result |
|---|---|---|
| 1 | — | Yosys check: the clocked block in `core.v` shared loop indices with combinational blocks (conflicting drivers). Fixed: the clocked block has its own. |
| 2 | — | LibreLane's default `DELAY 4` ABC script ends in `buffer -c -N 8` plus upsizing: 1.29 mm² of cells (0.46 mm² of buffers), 157 % utilization, global placement refuses. |
| 3 | `SYNTH_STRATEGY` = `AREA 0` | Synthesis 706 417 µm² (matches the local number). Global placement at 91.7 %. After CTS: 807 559 µm² of standard cells, **87 % of the ≈ 927 000 µm² left after the macros**, 87 000 µm² of it timing-repair buffers. Post-CTS repair then fails detailed placement (DPL-0036): no room. |
| 4 | engine: one shared pin-window writer for PINS/PINDIRS and one for side-set, one DL adder, one IN/MOV source mux (−7 000 µm² per engine, lockstep unchanged); `MAX_FANOUT_CONSTRAINT` 16 | Synthesis 684 000 µm². After CTS: 780 192 µm² (84 %), still 83 000 µm² of repair buffers. Post-CTS setup repair: worst slack −11.7 → −3.7 ns, 340 endpoints left, worst paths from IMEM `A_DOUT` (the fetch loop, R-1). Hold repair: 3 988 endpoints under the 0.1 ns margin (plus 0.25 ns clock uncertainty), 4 261 hold buffers (+6.5 %), then detailed placement fails again. |
| D | **diagnostic only** (TT repo branch `diag-2eng`): engines 2 and 3 replaced by a stub with all outputs 0, FIFOs kept | Synthesis 444 775 µm². Placement, CTS, repair and global routing complete at 62 % utilization (571 621 µm² of cells, 111 785 of them repair buffers). Detailed routing ran into the 6-hour job limit. Global routing: **Metal3 at 127 % of capacity** (66 453 overflow), Metal2 89 %, Metal4 48 %; total wirelength 4.35 m. Timing after global routing: fast corner +9.05 ns slack; `report_clock_min_period` over all corners 26.50 ns (**37.7 MHz**); worst paths start at IMEM `A_DOUT` (fetch loop). 1 184 max-slew violations remain after repair. |
| D2 | diagnostic, floorplan v2: IMEM `hi` row moved from y 302 to the top edge (y 638.82), so the logic area is one open region | Metal3 127 % → **124 %** (61 949 overflow), Metal2 86 %, Metal4 46 %; `period_min` 27.03 ns (37.0 MHz). The macro wall was not the cause: Metal3 demand exceeds its capacity summed over the whole tile. |

**Routing capacity is the binding limit.** CMOS5L has Metal1–Metal4 (0.48 µm pitch) and TopMetal1 (3.28 µm). Signals route on Metal2 (V), Metal3 (H) and Metal4 (V), so Metal3 is the only fine horizontal signal layer. In the 2-engine diagnostic its demand (244 725 tracks) is 124 % of the derated capacity (`GRT_ADJUSTMENT` 0.3) and 87 % of the raw capacity, with half the engines. The 4-engine chip needs roughly twice the logic, so it cannot route on this tile as specified, whatever the floorplan.

**Capacity runs (2026-12-08)** on the D2 design, TT repo branches `cap-*`. TT precheck forbids only TopMetal1 on CMOS5L, so Metal1 (horizontal, 0.42 µm track pitch, the same as Metal3) may carry signals. Global-routing usage is demand over resource; resource is derated by `GRT_ADJUSTMENT`.

| Run | Change | Metal1 | Metal2 | Metal3 | Metal4 | Total overflow | `period_min` |
|---|---|---|---|---|---|---|---|
| D2 | none (`RT_MIN_LAYER` Metal2, adjustment 0.3) | — | 86 % | 124 % | 46 % | 65 378 | 27.03 ns |
| `cap-m1` | `RT_MIN_LAYER` Metal1 | 103 % | 82 % | 99 % | 46 % | 45 237 | 26.77 ns |
| `cap-adj0` | `GRT_ADJUSTMENT` 0 | — | 75 % | 77 % | 35 % | 11 309 | 26.56 ns |
| `cap-m1-adj0` | both | 33 % | 69 % | 70 % | 30 % | 3 267 | 27.76 ns |

Only Metal1 plus raw capacity brings global routing close to converging (3 267 overflow, global routing 33 min instead of 70–90). All three runs reached detailed routing and hit the 6-hour limit inside its first pass: `cap-m1-adj0` was at 60 % of pass 0 after 3 h 21 min with 111 108 violations (`cap-m1` 48 198 at 40 %), so convergence is unknown. On the 2-core GitHub runner detailed routing of this design does not finish in one job. fmax is unchanged at ~36–38 MHz: the fetch loop, not wiring, sets it.

Extrapolation to 4 engines (≈ 1.5× the wiring, from 673.6k vs 444.8k µm² synthesized): horizontal demand on Metal1 + Metal3 in `cap-m1-adj0` is 225k of 350k tracks (64 %); × 1.5 ≈ 96 % of raw horizontal capacity. Not routable; 3 engines (≈ 80 %) is marginal.

**Interleave prototype (2026-12-09), `experiments/interleave/`, not adopted.** Four engine contexts on two shared datapaths, each engine on every second clk, with latches for config and FIFO storage. Same flow as the area numbers above:

| Design | Area (µm²) | Cells | Flops |
|---|---|---|---|
| 4 engines, full rate (this document) | 657k | 51.1k | — |
| 4 engines interleaved, latch storage | 468k | 32.7k | 2 734 (+ 1 964 latches) |
| 2-engine diagnostic | 425k | 31.1k | — |

Lockstep and chip-level tests pass against a model copy with the two-clk slot; the protocol corpus passes after retuning (161 passed, 1 xfail). The proposed spec changes are in `experiments/interleave/README.md`. Hardening: TT repo branch `ilv-4eng` (Metal1 routing, `GRT_ADJUSTMENT` 0).

- Run 48437810705 (2026-12-10): looped in post-CTS repair until the job limit. Latches that borrow time report exactly 0 slack, so the default 0.05 ns setup margin never ends; −0.001 ns fixes it.
- Run 48484783767 (2026-12-10): same RTL, setup margin −0.001. Canceled at the job limit inside global routing, with **no congestion report**: four full rounds of 50 iterations (~26 min each) ended with overflow left, each followed by dropping the clock double-spacing rule on a few nets. Post-CTS repair took 3 h 23 min, most of it on hold.

| Before global routing | 2 engines, full rate (`cap-m1-adj0`) | 4 engines interleaved (48484783767) |
|---|---|---|
| `period_min` after post-CTS repair | 26.15 ns | 20.30 ns (49.3 MHz) |
| Hold slack after repair, fast corner | — | +0.10 ns |
| Placed instances, area utilization | 44 673, 69.7 % | 47 078, 75.2 % |
| Timing-repair buffers | 104.5k µm² | 96.1k µm² |
| Estimated wirelength | 2.53 m | 3.04 m (+20 %) |
| Clock nets | 257 | 891 |

  Timing is on wiring estimated from placement. The interleaved design has 20 % more wire than the 2-engine build, which itself ended global routing with 3 267 overflow and was never shown to route. Scaling that build's Metal1 + Metal3 demand (64 %) by 1.2 gives ~77 %, against ~80 % for 3 full-rate engines and ~96 % for 4: an estimate, not a routing result.
- Next run: no clock double spacing (`CTS_APPLY_NDR` none, so global routing ends after one round and reports) and hold repair margin 0.03 instead of 0.1. Pushed as da46792 (run 48640152023), but **not started**: GitHub refused the job over the account's billing or spending limit. Run locally instead (2026-12-14, `docs/handoff.md`), same commit:
  - Steps were much faster than CI: post-CTS repair 41 min, global routing 10 min, design repair after global routing 21 min.
  - Global routing: Metal1 40 %, Metal2 80 %, Metal3 83 %, Metal4 48 %, total overflow **23 974** (2-engine `cap-m1-adj0`: 3 267), wirelength 5.50 m (4.39 m).
  - `period_min`: 20.28 ns before global routing, **23.30 ns (42.9 MHz)** on global-route parasitics; hold −0.12 ns at the fast corner.
  - Detailed routing: pass 0 took 3 h 30 min and ended with 622 319 violations; pass 1 had **755 932 at 90 %** after 9 h 37 min, rising, not converging. Stopped by the user's choice on 2026-12-15. **The interleaved 4-engine design does not route on 8x4 as it stands.**
  - Where the overflow sat (congestion report binned at 72 µm): about 28 % in gcells over the two DMEM macros (left edge, under the I/O pin corner), the rest in a band at x ≈ 720–1220 µm; the right 135 µm of the core held no cells (85 % target density against 67 % utilization).
- Layout tuning, no RTL or spec change (local runs to global routing, 2026-12-15):

  | Variant | GRT overflow | Wirelength | `period_min` before GRT |
  |---|---|---|---|
  | baseline (density 85 %) | 23 974 | 5.50 m | 20.28 ns |
  | v1: `PL_TARGET_DENSITY_PCT` 70 | 18 691 | 5.69 m | 20.10 ns |
  | v2: v1 + DMEM bank 1 flipped (FS, pins up) | 17 930 | 5.29 m | 20.13 ns |
  | v3: DMEM on the right edge (col 28: bank 0 bottom FS, bank 1 top N at y 510.30), IMEM at cols 4/10/16/22, density 70 | **5 712** | 5.02 m | 20.40 ns |
  | v4: v3 at density 62 | 6 081 | 5.09 m | 20.91 ns |
  | 2-engine `cap-m1-adj0` (reference) | 3 267 | 4.39 m | — |

  In v2 the right third of the core is free of overflow; what remains sits over the DMEM macros (still under the I/O pin corner) and in the middle band. Moving DMEM away from the I/O corner (v3) removes the overflow over the macros: what is left is 93 % horizontal (Metal3 3 977, Metal1 1 193), in a vertical stripe at x ≈ 650–1080 µm. v3 caveats: IMEM cols 4/10/16/22 leave the pin-friendly phase (x = 3.36 + 134.88 m), and the bank 0 hi macro starts at x 183.2, under the last I/O pin (x 191.0). A full local run of v3 through detailed routing started on 2026-12-16.
  - v3 detailed routing: 314 347 → 304 106 → 289 886 → 265 301 → 254 219 → 245 067 violations over passes 0–5 (about 2.5 h each, −4 % per pass). Stopped: it would not converge.
  - Calibration (2-engine diagnostic RTL `cap-m1-adj0` on the v3 floorplan and flow settings): global-routing overflow **57** (3 267 on the old floorplan). Detailed routing running.
  - Measurement only, built outside the repo: FIFO 2 + 2 and CRC ≤ 4 bits per IN/OUT on v3. Synthesized area 482 058 → 444 603 µm² (−7.8 %), Metal3 use 81 → 75 %, but overflow **5 958** (v3: 5 712). The overflow is a local hotspot, not total area.
  - The hotspot (x ≈ 650–1080 µm) holds the architectural state of all four engines (X, Y, DL, STAMP, ISR, OSR, SNAP, 85–93 % of their pins) between the datapath logic on the left (x ≈ 35–1200) and the four FIFOs, which the placer put in the free channel between the DMEM banks on the right (median x ≈ 1550).
  - Filling that channel with a hard placement blockage (`FP_OBSTRUCTIONS`) is much worse: v5 (y 255–450 blocked, density 80) overflow 92 764, wirelength 7.14 m; v6 (y 215–490, density 82) 77 140, 6.79 m. Rejected.
  - Calibration detailed routing: pass 0 140 534, pass 1 123 314 violations. Even with 57 global-route overflow, pass 0 starts above 100 000, so pass-0 counts say little; the trend over passes is the measure. On the v3 floorplan 82 pins of DMEM bank 1 (N at y 510.30) and 20 per IMEM lo macro are off the routing grid (`DRT-0418`), against 0 and 15 on the old floorplan.

Two limits, not one. **Routing:** signals use Metal2–Metal4 only, so Metal3 is the one horizontal layer, on a tile 1 724 µm wide; with two engines it is already 27 % over capacity. **Timing:** the fetch loop runs at about 38 MHz at the worst corner even in the 2-engine build. Cutting logic area alone fixes neither.

Pre-repair timing is not meaningful yet: the worst paths are dominated by unbuffered nets (one flop drives 1 034 loads, adding 11 ns plus 28.6 ns on its inverter); the logic depth on them is about six gates. The fetch loop (IMEM `A_DOUT` → engine flops) is the worst endpoint group, as R-1 predicted.

To leave room for repair and routing (≈ 70–75 % final), synthesized logic has to come down to about **570 000 µm², a cut of ≈ 135 000 µm² (19 %)**. The library has no plain D flop (`dfrbpq_1`, 49 µm², is the smallest), so flop area only shrinks with flop count. Measured levers (local Yosys, same mapping):

| Lever | Saves (4 engines) |
|---|---|
| CRC ≤ 4 bits per IN/OUT (R13) | ≈ 21 000 |
| CRC 1 bit per IN/OUT (R13) | ≈ 42 000 |
| FIFO 2 + 2 instead of 4 + 4 (R4) | ≈ 32 000 (estimate) |
| one engine fewer | ≈ 150 000 (engine, its FIFO, config) |

Timing (T1) comes with the first run that completes.

The lockstep run found one reference-model bug: a stalled cycle reverted the R35 match stamp, contrary to isa.md §7 ("stalled or not"). The model was fixed to match the ISA; CAN, the only user, still passes.

## Spec issues found (resolved 2026-12-01)

1. **R10 off by one.** The spec now says an input captured by the first
   synchronizer flop at edge k is visible to the instruction issued at edge
   k+1. This matches the 2-FF design and the 3-clk round-trip example.
2. **CRC bits per instruction (R13).** The spec now limits IN/OUT to ≤ 8 bits
   while the CRC is enabled. Larger n is an R7 case (risk R-3).

## Structural check

**Top level (2026-12-04):** `domains.py --strict` on `tt_um_lucas_rigsby_protoemu` (SRAM build, macros as black boxes) reports 1 domain (posedge `clk`), 4 177 flip-flop bits, 0 crossings, 0 latches. The pads and `rst_n` enter through 2-flop synchronizers inside the domain, so the tool sees them as ordinary inputs. (The tool needs a deeper Python recursion limit for this netlist.)

**`core` (2026-12-02):** `domains.py --strict` reports 1 domain (posedge `clk`), 0 crossings, 0 latches, 4 257 flip-flop bits. It ran on a wrapper that sets `IMEM_WORDS` = `DMEM_WORDS` = 4, because the full-depth flip-flop memories run the check out of memory (it was killed). The pads enter through `core`'s own 2-flop synchronizers, so the tool sees them as ordinary inputs of the one domain. `engine` alone: 1 domain, 437 flops, 0 latches.
