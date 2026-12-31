# protocol_emulator — microarchitecture

This document bridges `docs/spec.md` and the RTL. Every structure cites the
requirement it serves. The reference model (`sw/iss`, R33) follows the same
cycle behavior, and lockstep tests hold the two together.

Timing estimates assume about 0.3 ns per logic level at the slow corner
(1.08 V, 125 °C). This is a planning number to replace with real data from the
first synthesis run. SRAM clock-to-data-out is 5.05 ns at the same corner (PDK
datasheet).

## 1. Block diagram

The diagram shows the four engines as the program sees them. In the RTL they are
four states around one datapath (`engine.v`, §2).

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
| `slot_sched` | R9 | which engine is in which stage, mode changes, held host writes |
| `latch_word`, `clk_gate` | — | latch storage for configuration and FIFO words, and its clock gate |
| `engine` (one, shared by 4 states) | R8–R14, R23–R26, R35, R36 | fetch/execute, X, Y, ISR, OSR, deadline D + PERIOD accumulator, STAMP, SNAP, DPTR, clock divider, CRC, stuffing, pattern, side-set, pin state |
| `fifo` ×4 | R4, R25, P3 | 8 × 32 storage per engine, split 4+4 or joined 8 |
| `irq_flags` | R6, R8, P8 | 8 shared flags with set/clear arbitration, HOST_IRQ |
| `gpio` | R11, R27, P1, P13 | loopback wired-AND, owner mux, output flops |

## 2. Pipeline

Adopted 2026-12-30 (R9): one datapath, shared by the four engines in turns.
Before that, each engine had its own datapath and ran one instruction per clk;
the measurements that led here are in the implementation status below.

### Turns

An instruction takes two clks. The engine in stage 1 and the engine in stage 2
are different ones, so the datapath starts and finishes one instruction per clk.

| Stage | Isa §3 name | Work | Results go to |
|-------|-------------|------|---------------|
| 1 | sample clk | IMEM word, FIFO and DMEM words, operand select, static jump conditions, deadline compare | `q_*` flops |
| 2 | commit clk | shift, ALU, CRC, pins, stall decision, next PC | engine state, pins, `fetch_addr` |

`slot_sched` decides who is where from CYCLE[1:0] (`ph`) and the FAST bit:

| Mode | Stage 2 engine | Stage 1 engine | Turn |
|------|----------------|----------------|------|
| normal | `ph` | `ph` + 1 | 4 clks |
| fast (0x0A bit 1) | `ph[0]` | `~ph[0]` | 2 clks; engines 2 and 3 are parked |

Engine state is a four-place ring, `r -> b -> c -> a -> r`: `a` is stage 1, `r`
is stage 2, and the other two wait. In fast mode `a` and `r` swap while `b` and
`c` hold. The mode changes only as `ph` goes to 0, where both orders agree.

- **Fetch:** stage 2 computes the next PC and the IMEM bank reads it at the edge.
  The word is used in that engine's next stage 1, so a jump costs no extra turn.
- **Configuration:** the stage 2 select is registered one clk early as a one-hot
  copy per word (`sel4` in `core.v`), because it used to start the slowest path.
- **Host writes** to engine state land in the engine's stage 2: in the same clk,
  or held in `wd_q`/`wa_q` for up to 3 clks. Writes must be 4 clks apart (R2).
- **Match stamp (R35):** runs in `core.v` on every clk for all four engines.
- **CRC:** `crc_unit` is a module of its own with `keep_hierarchy`, or Yosys puts
  the stall logic in front of the CRC steps.
- **Storage:** configuration and FIFO words are latches (`latch_word`, clock
  gated by `clk_gate`), 45 % smaller than flops.

Latencies, checked against the spec:

| Path | Cycles | Spec |
|------|--------|------|
| Instruction rate at CLKDIV = 1.0 | 1 per turn (4 clks, 2 in fast mode), including taken JMP, wrap, OUT/MOV PC, EXEC | R9 |
| Instruction committed at edge k → pin visible | right after edge k+1. The output flops take the owner-muxed *next* pin value, so outputs stay registered | R10, P2 |
| Pad input change → first sync flop captures at edge j → visible to the instruction committed at edge j+1 | 2-FF; `set pins` → `wait pin` = 3 clks, then the next turn: 4 clks | R10 |
| SCK rise at pin → next MISO bit valid at pin | 50.5–70.5 ns (5 pad + ≤ 20 align + 20 + 20 + 0.5 + 5 pad) | R2: ≤ 75 ns, ≥ 40 ns hold |
| RX_POP streaming throughput at 8 MHz | 7.94 Mbit/s for 64 words | R5: ≥ 6 |
| Source change → HOST_IRQ | 1 (registered OR of registered sources) | R6: ≤ 2 |
| Host register read | registered on the last address bit, then shifted out after the dummy byte (≥ 1 µs later) | R2 |

### Issue slots, delay and stalls

- The clock divider (R9) has a 17-bit down-counter plus an 8-bit fractional
  accumulator, `acc += f`. It counts down by T (the turn length) once per turn.
  When less than one turn is left, the turn is a slot, and the counter adds
  N − T, plus 1 when `acc` carries. So a slot is less than T clks late and the
  average stays N + f/256. N < T gives a slot every turn. N = 0 behaves as 65536.
- An engine **issues** in its stage 2 when it is enabled, the turn is a slot and
  `fetch_ok` = 1, or when STEP or INSTR is applied. Side-set is applied at issue
  even if the instruction then stalls (matches PIO).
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
  the engine's next turn with `fetch_ok`, ignoring `slot_en`. A stalled instruction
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
| engine ↔ imem | Stage 2 drives `fetch_addr[7:0]` (next PC), sampled at the edge. The bank holds the word until that engine's next stage 1, where `instr` and `fetch_ok` are captured. `fetch_ok` = 1 if the bank at pc[7:6] is mapped to this engine and the host did not take it at the edge before. An engine does not issue on a turn with `fetch_ok` = 0. |
| engine ↔ dmem | Each bank's port serves its DMEM_MAP owner, or the host while that owner is disabled (P15). A push drives `addr = DPTR`, `wdata = ISR`, `we` in its commit clk. Otherwise the bank reads the owner's DPTR, and the word is captured in stage 1. In normal mode the read always fits between two turns. In fast mode a pull waits one turn after a DPTR write or its own push; in both modes it waits if the host used the bank just before the sample clk (R36). |
| engine ← cycle_ctr | One shared 32-bit CYCLE, registered. "D reached", `in time` and `in delta` read it. "D reached" depends only on registers (CYCLE, D), so it is computed at the start of the cycle in parallel with the SRAM read and stays off the fetch-loop critical path. |
| engine ↔ imem (SRAM) | Each bank's port reads its IMEM_MAP owner's `fetch_addr` (= next PC) at every edge, so `instr` = bank `dout` selected by pc[7:6] after the edge, one-cycle registered read. The map used is the one that holds after the edge (a same-edge IMEM_MAP write takes effect at once). |
| host ↔ imem | 1-cycle write or read strobe with addr and data. It takes the bank's port for that edge. A write is legal only while the bank's engine is disabled (R7). Read data (`imem_rdata`) is valid in the cycle after the strobe. core **drops** a host read of a bank whose owner engine is enabled (no port taken, `fetch_ok` unaffected): host_spi's read-ahead (§4) would otherwise steal an engine's fetch. Writes are not filtered (R7). |
| host ↔ dmem | Same rules as IMEM, per DMEM bank (DMEM_MAP). Each bank port serves, in priority order: the host; the owner engine's push write at DPTR; otherwise a read of the owner's next DPTR (`dmem_next`). The DMEM_FRESH and busy rules of R36 mean no write-to-read bypass is needed. Host reads of an enabled owner's bank are dropped as for IMEM. |
| engine → fifo (push) | `push` with `data` in cycle k, accepted at edge k+1 when `!full`. The target is the engine's RX FIFO, or the next engine's TX FIFO when CHAIN[e] = 1. A blocking push stalls on full. A non-blocking push on full drops the word and sets RXOVF. |
| fifo → engine (pull) | Level, empty and head are captured in stage 1; `pull` pops in stage 2. A blocking pull stalls on empty. A non-blocking pull copies X to OSR. |
| host ↔ fifo | `push`/`pop` 1-cycle strobes from host_spi. Full and empty are checked in the same cycle. Overflow sets TXOVF. RX_POP reads the head (`h_rxpop_data`, 0 if empty) and `h_rx_empty` at the peek, then sends either `h_rxpop` or `h_rxunf` (sets RXUNF, no pop) at the commit (§4). |
| FIFO arbitration | Each FIFO end has one writer and one reader: the TX write end belongs to the host or the chained engine (R7 forbids both), the TX read end to the engine, the RX write end to the engine, and the RX read end to the host. So no FIFO end ever has two users in a cycle. |
| reg bus | `we`/`re` are 1-cycle strobes with addr and wdata. `rdata` is combinational from csr and captured by host_spi at the next edge. Writes to engine config while the engine is enabled are R7-illegal, except CTRL, PC and INSTR. |
| engine ↔ irq_flags | Each engine drives `set[7:0]` and `clr[7:0]` for one cycle. Next flag = (flag & ~(clr_eng \| clr_host)) \| set_eng, so **set wins** a same-cycle conflict. If several engines are waiting on a flag with clear-on-match, they all release in the same cycle (P8). |
| engine → gpio | `pin_next[31:0]`, `oe_next[31:0]` and `pin_q`/`oe_q` (current). The output flops capture owner-mux(pin_next). Loopback uses the registered values. |
| csr → engines | Static config while the engine is enabled (R7), so the fetch loop does not depend on host timing. |

## 7. Risks

| ID | Risk | Plan if it bites |
|----|------|------------------|
| R-1 | **Fetch-loop timing (T1).** (Resolved by the two-clk instruction, §2; the text below is the original risk.) The SRAM's 5.05 ns plus decode, condition, stall resolve and next-PC mux is estimated at ≈ 12.3 ns of 20 ns. Uncertainty: the gate delay estimate and the unpublished SRAM setup time. | (a) The assembler emits predecode fields into spare instruction bits (one-hot opcode class, next-PC source select), which cuts decode levels at no area cost. (b) Run synthesis plus STA on the engine early (week 1). (c) Last resort: drop to 40 MHz, which would be a spec change to T1, R9 and protocol rates. |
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
| `engine` | `rtl/engine.v` | ISA v4 with the turns of §2, complete. One always block mirrors `System._eval_engine` / `_execute` rule for rule. Pin state is 19 bits (GPIO 19–31 do not exist). The divider counter is 17 bits so INT = 0 behaves as 65536 exactly. |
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
  - Calibration (2-engine diagnostic RTL `cap-m1-adj0` on the v3 floorplan and flow settings): global-routing overflow **57** (3 267 on the old floorplan). Detailed routing: see below.
  - **4 engines on 1 datapath** (2026-12-24, `experiments/interleave4/`, **adopted 2026-12-30 and now in `rtl/`**; each engine every 4th clk, or two engines every 2nd clk in a fast mode that CAN uses). Yosys area 390 177 µm², against 467 065 for the 2-datapath interleave and 420 950 for the calibration build (same script). On the v3 floorplan: global-route wirelength **3.28 m** (v3 5.02, calibration 3.59), Metal3 use **58 %** (81 %, 66 %), overflow 70 (5 712, 57). Post-route-repair minimum period (OpenROAD `report_clock_min_period`) 21.49 ns, so 20 ns is not met yet.
  - Its detailed routing (run o1) was **stopped after pass 5; it was doing worse than the calibration build**: 159 527 (pass 0), 168 212, 160 087, 138 383, 131 565, 126 521 (pass 5), against 55 867 for the calibration build at pass 5. A pass took 1 to 3 h. At pass 5, 64 822 of the violations are Metal2 shorts and 28 718 Metal3 shorts.
  - Main cause of the o1 result: **cell crowding**. Bins of 72 µm beside the configuration latches (x 288–504, y 144–576 µm) are 62–99 % filled with cells; the left edge of the tile is nearly empty. OpenROAD's violation reports stop at about 20 000 entries, so a violation map from a pass with more than that is incomplete (o1 pass 4: 15 % listed, o3: 38 %) and is not used as evidence here. o3 below, with the crowding removed, had 52 976 violations at pass 4 against 131 565. Global placement keeps every bin at or below 69 % (target 70). Standard-cell area then grows from 415 508 to 529 471 µm² by global routing: clock-tree synthesis adds 34 000 µm² (594 `clkbuf` cells, 558 of them `buf_16`, mostly on the 72 latch-enable nets of up to 32 loads) and post-CTS repair 40 000 (2 409 hold-delay cells in the final netlist). Both land beside the configuration latches, and take bins there from about 70 % to 99 %.
  - Layout o3 (same RTL and floorplan; `PL_TARGET_DENSITY_PCT` 57, `CTS_ROOT_BUFFER` `buf_8`, `CTS_CLK_BUFFERS` `buf_4 buf_2`, `CTS_SINK_CLUSTERING_SIZE` 16): fullest 72 µm bin 81 % (o1 100 %, calibration 87 %), bins above 80 %: 1 (46, 23), standard cells 519 787 µm² after global routing (529 471, 546 486). Global routing: **overflow 0** (70, 57), wirelength 3.19 m (3.28, 3.59), Metal3 use 64 % (58, 66). Minimum period before global routing 20.05 ns. Detailed routing started 2026-12-25. Density 57 alone (o2, original clock buffers) also reaches overflow 0, but its fullest bin is 92 % and 6 bins are above 80 %, so o3 was chosen.
  - o3 detailed routing, passes 0–4: 115 764, 96 409, 90 535, 63 045, **52 976**; the calibration build had 140 534, 123 296, 113 808, 79 316, 65 548. About 20 % lower, with the same slope. Minimum period after post-route repair 21.16 ns.
  - o3 has little margin: repeating its global routing with 10 / 20 / 30 % of the tracks held back gives overflow 719 / 7 346 / 22 252, nearly all horizontal. With 10 %, almost all of it lies in a full-height band at x ≈ 650–1000 µm. At x = 800 µm, 1 260 nets cross but come from only 910 distinct sources (traced through buffers and inverters); the other 350 are buffered copies.
  - `MAX_FANOUT_CONSTRAINT` has no effect above 8 on layout repair (measured on o3 and o4; earlier builds used the same library, so the same is expected there): the cell library sets `default_max_fanout : 8` and OpenROAD applies the tighter limit. Raising the constraint from 16 to 40 (o4) gave a layout identical to o3. In o3 the pre-CTS repair fixes 713 fanout violations and inserts 4 730 buffers. Variants o5 (16) and o6 (32) use local copies of the library with that default raised to 100 through `CELL_LIBS`; slew and capacitance limits are unchanged.
  - **o6 (fanout limit 32 in effect) is the best layout so far.** Pre-CTS repair inserts 2 103 buffers (o3: 4 730). After global routing: 502 329 µm² of standard cells (519 787), fullest bin 78 % (81 %), wirelength **2.87 m** (3.19), Metal3 use 57 % (64 %), overflow 0. With 10 / 15 / 20 % of the tracks held back, overflow is **0 / 65 / 1 164** (o3: 719 at 10 %, 7 346 at 20 %). Nets crossing x = 800 µm: 1 146 (1 260). Minimum period before global routing **19.77 ns** (20.05). Adopting it means overriding a library default, which is the user's decision.
  - o5 (limit 16) is close behind: wirelength 2.96 m, Metal3 use 59 %, fullest bin 76 %, 494 375 µm², overflow 0 with 10 % held back, 1 148 nets crossing x = 800 µm, but a minimum period of 20.36 ns.
  - o3 was stopped after pass 5 (48 322; calibration build 55 867) in favor of o6. Detailed routing of o6 started 2026-12-25 from a global route with `GRT_ADJUSTMENT` 0.1 (`rungrt.sh o6`, log `o6-drt.log`).
  - **o6 is the first 4-engine build to finish the flow (2026-12-26). It is not clean.** Detailed routing ends its 40 passes at **227** violations (calibration build: 7 259); passes 0–4 were 65 445, 45 880, 43 422, 14 716, 8 966. LibreLane then inserts 81 and 15 antenna diodes and reroutes, which ends at 313 and **376**. The antenna check is clean after that. What is left is mostly Metal2 shorts beside the configuration latches (x 288–432, y 216–360 µm: 166 of the 227) and mid-die (x 720–936, y 216–432 µm: 61).
  - o7 (o6 with `CLOCK_PERIOD` 18.5 for the layout tools) ended its first 40 passes at 210, and was stopped during the antenna reroute because of the next two points.
  - **Pre-routing timing was too optimistic, for every build so far.** After extraction o6 needs **26.59 ns in the slow corner** (1.08 V, 125 °C; 16.83 ns typical, 11.12 ns fast), against 21.00 ns estimated before detailed routing. It also has 8 987 slew violations in that corner. Cause: the tools estimate wires from the capacitance in the technology LEF, which leaves out coupling to neighboring wires (55 % of the extracted capacitance). Values fitted to the extracted o6 layout (`~/eda/tt-local/ana/rcfit.py`), per µm: Metal1 0.167 fF, Metal2 0.148 fF, Metal3 0.216 fF, Metal4 0.175 fF; 0.51–0.52 Ω on Metal2–4, 0.85 Ω on Metal1. With these the pre-routing estimate for o6 becomes 25.16 ns. The same check gives o7 23.41, o8 22.97 and o9 23.33 ns: **none meets 20 ns in the slow corner.** (o7–o9 read 19.40, 19.55 and 19.60 ns with the technology LEF values.) All earlier `period_min` figures here that were taken before detailed routing are optimistic in the same way. `LAYERS_RC` passes the fitted values to the layout tools.
  - **Metal1 routing needs plain filler cells.** LVS of o6 fails with 5 030 errors: power, ground and about 5 000 signals merge into one net. The shorts are real (checked in the final GDS): filler insertion runs after routing and puts `decap` cells, which contain Metal1, under Metal1 signal wires. 4 785 of the 5 025 nets that cross a decap cell are merged, against 2 of the 220 other nets with Metal1 wires. The PDK default (`RT_MIN_LAYER` Metal2) avoids this. Fix: `DECAP_CELLS` set to `fill_8` and `fill_4`. Rerunning o6 from filler insertion this way brings LVS from 5 030 errors to **52** (0 device and 23 net-count differences), which is consistent with the routing shorts that remain. The chip then has no decoupling cells.
  - The worst paths end in the CRC registers. The slot select (`CYCLE[0]`) spends about 4 ns (extracted) before the first configuration mux. `core.v` of the prototype now registers that select one clk early, one copy per configuration word (`sel4`, 28 flops; the module needs `keep_hierarchy`, because synthesis merged the copies when they were only marked `keep`). Behavior is unchanged clk by clk: lockstep passes in both modes (17 and 16 runs), the chip-level SPI test passes 4/4, and a wrong select in any of the seven copies is caught (six by `random_systems`, the CRC polynomial's by `crc_random`).
  - Variants o8 (o7 with density 51) and o9 (o8 with `CTS_ROOT_BUFFER` `buf_4`) lower the fullest bin from 78 % to 73 % and 71 % for 4 % more wire (2.98 and 2.99 m). Overflow 0. Not routed in detail.
  - o10 (o7 settings) and o11 (o9 settings) use a 20 ns target, the fitted wire values and plain filler cells. Both reach 20.0 ns in the placement-based estimate and overflow 0, but **26.90 and 26.87 ns** in the slow corner once global-route wires are used. That is no better than o6 after extraction (26.59). Cause: for its placement-based estimates LibreLane averages the wire values over all four layers, which comes out about 30 % too low (net `net1614`: 0.034 pF, against 0.048 pF when averaged over Metal2 and Metal3). Timing repair therefore stopped too early. On o10's placed netlist the estimate is 21.82 ns with all four layers and 25.94 ns with Metal2 and Metal3 only.
  - o12 (o10 with the early select): **26.62 ns**, only 0.28 ns better than o10. Overflow 0, wirelength 2.99 m, fullest bin 83 %.
  - Cause of the remaining path (traced on o12): `engine.v` zeroed the CRC unit's inputs on a stall, so the stall decision had to settle before the 8-step CRC chain could start. About 8–9 ns pass before the CRC data is selected; the CRC chain then takes about 10 ns. The DL (deadline) register had the same pattern, plus a redundant `cycle + 1` adder. The prototype's `engine.v` now computes both without waiting for the stall, which drops the result at the end as before. Yosys proves the new engine equivalent to the old one (all 2 441 compare points, given `cycle1` = `CYCLE` + 1), and the same proof fails on two injected bugs (wrong shift direction, wrong DL base). Simulation passes too: lockstep normal 17/17, fast 16/16, chip level through SPI 4/4.
  - o13 (o12 with `SIGNAL_WIRE_RC_LAYERS` and `CLOCK_WIRE_RC_LAYERS` set to Metal2 and Metal3): **22.89 ns** in the slow corner after post-route repair, against 26.62 for o12. Wirelength 2.98 m. Overflow 4 on Metal3 with 10 % held back. 56 hold violations in fast, to −0.26 ns (the worst go to IMEM SRAM address pins).
  - o14 (o13 with the new `engine.v`): **22.60 ns** after post-route repair, 0.29 ns better than o13. Overflow 39 on Metal3 with 10 % held back, wirelength 2.96 m, 41 hold violations in fast. The gain is small because synthesis undid the change: Yosys' `share` pass merged the CRC's shifter with others in the engine and selected between them with the stall and stuffing logic. LibreLane runs `share` unconditionally (`SYNTH_SHARE_RESOURCES` is declared but not read by the 3.1.0.dev4 scripts).
  - Fix in the prototype RTL: the CRC step is its own module, `crc_unit` in `engine.v`, with `keep_hierarchy`. In the synthesized netlist every `crc_unit` input now comes directly from a register or an engine-select mux. Synthesized area 427 398 µm² against 421 543 (+1.4 %). Proven equivalent to the engine from before both changes (2 404 compare points; an injected bug fails). Simulation: lockstep normal 17/17, fast 16/16, chip level through SPI 4/4.
  - OpenROAD's setup repair inserts long `rebuffer*` chains (up to 49 `buf_1` in o14). Removing the 156 buffers in chains of 8 or more and repairing setup again takes the placement-based estimate of o14 from 20.94 to 20.01 ns; removal alone gives 20.80, and repair with `-skip_buffering` is worse (24.18). Not in the flow yet.
  - o15 (o14 with `crc_unit`): **21.69 ns** after post-route repair; 20.00 ns before global routing, where setup repair needed only 14 buffers (391 in o14). Overflow 0 with 10 % held back, wirelength 3.01 m, 21 hold violations in fast (to −0.23 ns, IMEM SRAM address pins). The worst paths now end in the DL registers (−1.69 ns), then IMEM read data into `q_srcv` (−1.21) and the CRC (−1.05).
  - o16 (o15's placement plus `RUN_POST_GRT_RESIZER_TIMING`, which repairs setup and hold with global-route wires; off by default, marked experimental in LibreLane): **20.05 ns** in the slow corner, 2 setup violations (−0.046 ns), 13 hold violations in fast (to −0.064 ns, all into IMEM SRAM pins). The step added 73 setup and 8 hold buffers and did not hang. Overflow 1 on Metal3 with 10 % held back, wirelength 3.22 m (o15 3.15). These are global-route wires, not extracted ones.
  - o17 repeated o16 exactly: its extra margins were overridden by duplicate keys later in `config.json`.
  - o18 (o16's settings with 1.0 / 0.1 ns setup / hold margin in the post-CTS repair and 0.3 / 0.15 ns after global routing, new placement): **19.86 ns** in the slow corner after post-route repair, no setup violations, 10 hold violations in fast (to −0.038 ns). It costs wire and room: wirelength 3.31 m (o16 3.22), overflow 14 on Metal3 with 10 % held back (o16 1). Global-route wires, not extracted ones. Not routed in detail.
  - o16 detailed routing: 49 217 (pass 0) → 11 341 (pass 3) → 1 776 (pass 10) → 660 (pass 19) → **174** (pass 40; o6: 227). All 174 lie in two patches; the rest of the die is clean. 71 are at x 252–355, y 217–278 µm, beside the configuration latches, where cells fill 88 % of the bin and 94 of 476 cells are `buf_8`. 103 are at x 778–861, y 265–385 µm, in the datapath, where the pin density is the highest on the die (0.19 per µm², typically 0.14). 130 of the 174 are on Metal2. o6 failed in the same two areas. Initial placement leaves both patches at 58 % or less; buffers added later fill them. LibreLane's repair of 32 antenna violations then raises the count again (still rerouting).
  - o16 after antenna repair: 219, then **243** violations at the end (0 antenna violations), in the same two patches. The flow then stopped on an open pin, see next point.
  - **o16 after extraction: 20.01 ns in the slow corner** (o6: 26.59), 12.85 ns typical, 8.77 ns fast. 2 setup violations (−0.014 ns, from a PATMASK latch), 6 hold violations in fast (to −0.10 ns, IMEM SRAM data pins), 1 capacitance and 220 slew violations in slow. The estimate before detailed routing was 20.05 ns, so the fitted wire values hold. The layout still has routing errors (next point) and the open clock pin below.
  - **o16's real error count is about 24, not 243.** The router's list keeps entries for spots it has since fixed. Restarted on the finished layout, it counts **24** (21 shorts, 3 spacing; Metal2 and Metal4), and four more passes did not remove any (stopped during the fifth). The foundry KLayout deck finds 7 markers at 3 spots, all Metal2 beside the configuration latches; an independent flat width and spacing check finds the same 3 spots, and it caught the errors planted on Metal1, Metal2 and Metal4 (none was planted on Metal3). LVS (37 errors, no device differences) comes down to **13 groups of joined nets**, one of them joined to ground, and no broken net. Earlier final counts (o6: 227 and 376) are probably too high as well. Judge a layout on the foundry deck plus LVS.
  - **Clock fault in o15–o19:** OpenROAD's clock tree synthesis leaves the `CLK` pin of one of the 72 clock gates on no net (engine 0 FIFO word 3 in o15–o18, engine 2 CLKDIV in o19), so that word could never be written. Its log shows it (`clk` reaches 81 of 82 sinks) but nothing fails until the disconnected-pin check after detailed routing. o1–o14 are not affected. It reproduces in the clock tree step alone, and clustering size, clustering diameter and post-processing settings do not change it; the cause inside the tool is not known. Fix: a flow step after the clock tree (`experiments/interleave4/layout/odb_clock_gates.py`) puts a lost gate on the clock branch of the nearest gate, and stops the flow if any other standard-cell input or SRAM clock is open. Tested on a good tree, a faulty tree, a placement without clock tree, and a tree with three pins cut on purpose. The o15–o18 timing figures leave out the paths through that one gate.
  - o19 (o18 with nine `PL_SOFT_OBSTRUCTIONS` strips, 7 µm of every 28 µm, in the two patches: initial placement leaves them empty and later buffers may use them): highest mid-die pin density 0.16 per µm² (o18 0.18), overflow 3 with 10 % held back before the post-route repair, the same as o18. Stopped there because of the clock fault.
  - o20 (o19's placement with the clock gate connected, and antenna repair margin 30 instead of 10) was stopped in the post-route repair: worst slack stayed near −2.05 ns (including the 0.3 ns margin) for hundreds of iterations.
  - **Buffer chains:** the cause in o20 is OpenROAD's setup repair after the clock tree. It put runs of 42, 30, 25, 11, 10 and 8 `rebuffer*` cells in series between cells 27 to 97 µm apart (838 µm walked for 39 µm in the worst case). The 42-buffer run is in the worst path and takes about 5 ns of it. o14 has runs of 49, 43 and 39, and o18's post-route repair added one of 39 (797 µm for 20 µm); o15, o16 and o6 have none. Fix: `experiments/interleave4/layout/odb_buffer_chains.py`, a flow step before global routing, shortens a run to its first buffer if it walks more than 1.5 times the straight distance. The first version removed runs whole: on o20's state 6 runs (126 buffers), and all 122 754 other pins kept the same source (separate check, which catches a planted swap). Keeping one buffer matters, see o22. Runs that cross real distance (`wire*`, about 800 µm) stay.
  - o21 (o20 without these chains): **20.21 ns** in the slow corner after post-route repair, 2 setup violations (−0.21 ns, IMEM output to register), **no hold violations**, overflow 1 on Metal3 with 10 % held back, wirelength 3.30 m, no open pins. The repair (5 h 12 min) added a new run of 48 buffers. Global-route wires, not extracted ones.
  - o22 (o21 with that run removed whole, routed globally again, no repair): 20.66 ns, 4 setup violations, so worse. The run shielded a critical net from two uncritical loads; hence the step now keeps one buffer. That version is checked for connectivity only, not for timing.
  - o21 after detailed routing and extraction: **meets 20 ns in the slow corner (19.95 ns)**, 12.82 ns typical, 8.78 ns fast, no setup violations; 4 hold violations in fast (to −0.036 ns), 1 capacitance and 195 slew violations in slow; no open pins. The estimate before routing was 20.21 ns.
  - o21 routing: 201 router violations after the first 40 passes, 456 and **755** after two more rounds that insert antenna diodes (13 h 47 min). 754 of the 755 are in one 72 µm bin, 96 % of them in a box of 24 × 39 µm (x 876–899, y 314–353). 40 of the 103 cells in that box belong to the 48-buffer run that the post-route repair added. The configuration-latch patch and the rest of the datapath patch are clean, so the soft strips worked. LVS 83 errors: 10 groups of joined nets, no broken net, all explained by router shorts.
    The foundry deck finds 58 width and spacing markers on Metal2 and Metal3, **all inside that box and none anywhere else on the die**.
  - o23 (o21 with that run cut to its first buffer, global routing again, no further repair): 20.29 ns in the slow corner, 4 setup violations (to −0.29 ns), no hold violations, overflow 1 (total 5), 3.30 m. Global-route wires.
  - o24 (o23 plus a post-route repair without buffering) hit its 90 min limit and gave no result.
  - o23 detailed routing was stopped in pass 37 at about 860 violations, over 90 % of them beside the configuration latches; the box that failed in o21 was clean. (The Mac also slept on battery for most of 2026-12-28 and 29.) A full new routing run can lose what the last one got right.
  - **o25 (2026-12-30): routes with 0 errors.** A local repair of o21's finished routing: the 48-buffer run is cut to one buffer in the routed layout, 119 nets around the box lose their wires and only those are routed again (17 passes, 1 h 52 min; a full route took 14 h). Extracted clock period: 19.95 ns slow, 12.81 typical, 8.78 fast. Left over: 4 hold violations in the fast corner (worst −0.054 ns) and 1 antenna violation (`net3371`, 1.26 times the limit).
  - o26 repairs those the same way: a `dlygate4sd1_1` in front of each of the 4 flip-flops (setup margin there is 8.9–12.6 ns) and one antenna diode; 9 nets are routed again. **Routes with 0 errors and 0 antenna violations; no setup or hold violations in any corner** (19.95 / 12.81 / 8.78 ns; worst hold slack +0.008 ns, fast corner). Gate-level tests 4/4, LVS matches, foundry deck 0 violations, precheck passes. **This is the final layout**; see `asic/protoemu/layout/README.md`.
  - o1–o11 use the prototype RTL from just before `slot_sched.v` was split out of `core.v`; the logic is meant to be the same.
  - Measurement only, built outside the repo: FIFO 2 + 2 and CRC ≤ 4 bits per IN/OUT on v3. Synthesized area 482 058 → 444 603 µm² (−7.8 %), Metal3 use 81 → 75 %, but overflow **5 958** (v3: 5 712). The overflow is a local hotspot, not total area.
  - The hotspot (x ≈ 650–1080 µm) holds the architectural state of all four engines (X, Y, DL, STAMP, ISR, OSR, SNAP, 85–93 % of their pins) between the datapath logic on the left (x ≈ 35–1200) and the four FIFOs, which the placer put in the free channel between the DMEM banks on the right (median x ≈ 1550).
  - Filling that channel with a hard placement blockage (`FP_OBSTRUCTIONS`) is much worse: v5 (y 255–450 blocked, density 80) overflow 92 764, wirelength 7.14 m; v6 (y 215–490, density 82) 77 140, 6.79 m. Rejected.
  - Calibration detailed routing, run 1: 140 534 (pass 0) → 15 055 (pass 16) → 9 934 (pass 24) → 8 370 (pass 32) → **7 259** (pass 40, end). Counts jump at passes 17, 25 and 33 when the router raises its costs. What is left is 5 130 shorts and 2 129 spacing violations, mostly on Metal2 and Metal3. LibreLane then inserted 70 antenna diodes and started run 2: 31 077 (pass 0) → 17 310 (pass 16) → 18 142 (pass 19). A restart of the Mac on 2026-12-24 ended it in pass 20; it was not repeated. **The 2-engine build did not route clean on this tile.**
  - Where the 7 259 are: 87 % sit in three clusters: x 576–792, y 360–648 µm (4 206); x 576–864, y 72–216 (1 288); x 1152–1296, y 432–576 (793, beside DMEM bank 1). The off-grid macro pins can explain at most the last one.
  - Cause: **Metal3 is full.** Measured from the routed wires, signals use 90–100 % of all Metal3 tracks in most 72 µm bins between x ≈ 430 and 1080 µm. Metal2 there is at 35–63 % and Metal4 at 20–66 %. The cells are not crowded: the largest cluster is only 33–60 % filled. Global routing reported 66 % Metal3 use because it averages over the die, and an overflow of 57 did not predict this result. The interleaved 4-engine build needs 5.02 m of wire against 3.59 m here (global-route estimates), so layout tuning alone is not expected to make it route.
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

**Gate-level simulation (T4, 2026-12-30).** `asic/protoemu/test` passes 4/4 on the netlists of layouts o21, o25 and o26 (zero-delay library models): registers, memories, engines, and UART TX, SPI and I2C controllers running together on engines 0–2, decoded at the pins. 

## Spec issues found (resolved 2026-12-01)

1. **R10 off by one.** The spec now says an input captured by the first
   synchronizer flop at edge k is visible to the instruction issued at edge
   k+1. This matches the 2-FF design and the 3-clk round-trip example.
2. **CRC bits per instruction (R13).** The spec now limits IN/OUT to ≤ 8 bits
   while the CRC is enabled. Larger n is an R7 case (risk R-3).

## Structural check

**Top level (2026-12-04):** `domains.py --strict` on `tt_um_lucas_rigsby_protoemu` (SRAM build, macros as black boxes) reports 1 domain (posedge `clk`), 4 177 flip-flop bits, 0 crossings, 0 latches. The pads and `rst_n` enter through 2-flop synchronizers inside the domain, so the tool sees them as ordinary inputs. (The tool needs a deeper Python recursion limit for this netlist.)

**`core` (2026-12-02):** `domains.py --strict` reports 1 domain (posedge `clk`), 0 crossings, 0 latches, 4 257 flip-flop bits. It ran on a wrapper that sets `IMEM_WORDS` = `DMEM_WORDS` = 4, because the full-depth flip-flop memories run the check out of memory (it was killed). The pads enter through `core`'s own 2-flop synchronizers, so the tool sees them as ordinary inputs of the one domain. `engine` alone: 1 domain, 437 flops, 0 latches.
