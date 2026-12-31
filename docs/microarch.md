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

## 8. Implementation and verification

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
- One refereed run per claimed protocol (R15–R19, R28–R32) and per protocol added after the freeze (R34) also passes in lockstep, about 640 000 cycles.
- Three deliberate RTL bugs (deadline arming, `jmp stuffed`, wrap) each made the suite fail.
- `lockstep_streams` and `lockstep_exec` (added after the freeze, from coverage and mutation results) cover DMEM streams that wrap, `pc` and `dptr` as destinations, `irq wait`, chained and joined FIFOs, nested EXEC, and host accesses while engines run.
- Code coverage (`make coverage`, Verilator): 100 % of lines, branches and expression terms in `rtl/`, except the `default` arm for reserved MOV destinations and two lint-only `unused_ok` wires. Replays 9 and 13 of `DIRECTED` and the protocol replays are not included.
- Mutation testing (`make mutate`): 128 of 149 planted bugs caught in a first random sample, 67 of 78 in a second one of new bugs. 25 of the 32 misses cannot be observed; tests were added for the other 7.
- The suite runs twice: `make core` on the IHP SRAM behavioral models (`-DSIM -DFUNCTIONAL`) and `make core_ff` on the flip-flop build option. `lockstep_host_memory` adds 300 random host IMEM/DMEM writes, reads and map changes, and the twin checks every host read word.
- `tb/test_top.py` (`make top`) drives the chip only through its pins: a mode-0 SPI controller with 61 ns phases that checks MISO stays stable 38 ns after each SCK rise. A monitor mirrors every host strobe into the ISS, which runs in lockstep as above. Tests: registers, memories, the echo and blink programs with FIFOs, and random transactions. A bit-shift mutant in `host_spi` and a pop-on-empty mutant each made it fail.
- `asic/protoemu/test` is the standalone pin-level test that the hardening project also runs at gate level.

The lockstep run found one reference-model bug: a stalled cycle reverted the R35 match stamp, contrary to isa.md §7 ("stalled or not"). The model was fixed to match the ISA; CAN, the only user, still passes.

**Final layout (o26, 2026-12-30).** 19.95 ns in the slow corner (1.08 V, 125 °C) with
extracted wires, 12.81 ns typical, 8.78 ns fast; no setup, hold, routing, antenna, LVS or
foundry-rule violations. Two limits shaped the design:
- **Routing.** Signals use Metal2 to Metal4, so Metal3 is the only fine horizontal layer.
  Four separate datapaths needed about 96 % of it (estimate). One shared datapath routes.
- **Timing.** The path from instruction memory back to the engine set the clock, which is
  why an instruction takes two clks (§2).

How the layout was finished is in `asic/protoemu/layout/README.md`. Every area
measurement and trial layout on the way is in `docs/layout_history.md`.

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
