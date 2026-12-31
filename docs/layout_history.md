# Layout history

The working log from the first area numbers to the final layout, kept as it was
written. For the result, read `docs/microarch.md` §8 and
`asic/protoemu/layout/README.md` instead.

Names: `oN` are full four-engine layouts, `vN` floorplan variants, `cap-*` and `D`/`D2`
two-engine diagnostics ("calibration build"). "This document" means
`docs/microarch.md`, where this log used to be.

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

**Interleave prototype (2026-12-09), in the git history under the tag `rtl-freeze`, `experiments/interleave/`, not adopted.** Four engine contexts on two shared datapaths, each engine on every second clk, with latches for config and FIFO storage. Same flow as the area numbers above:

| Design | Area (µm²) | Cells | Flops |
|---|---|---|---|
| 4 engines, full rate (the first design) | 657k | 51.1k | — |
| 4 engines interleaved, latch storage | 468k | 32.7k | 2 734 (+ 1 964 latches) |
| 2-engine diagnostic | 425k | 31.1k | — |

Lockstep and chip-level tests pass against a model copy with the two-clk slot; the protocol corpus passes after retuning (161 passed, 1 xfail). The spec changes it proposed are in its README. Hardening: TT repo branch `ilv-4eng` (Metal1 routing, `GRT_ADJUSTMENT` 0).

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
- Next run: no clock double spacing (`CTS_APPLY_NDR` none, so global routing ends after one round and reports) and hold repair margin 0.03 instead of 0.1. Pushed as da46792 (run 48640152023), but **not started**: GitHub refused the job over the account's billing or spending limit. Run locally instead (2026-12-14, the project notes), same commit:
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
  - **4 engines on 1 datapath** (2026-12-24, **adopted 2026-12-30 and now in `rtl/`**; each engine every 4th clk, or two engines every 2nd clk in a fast mode that CAN uses). Yosys area 390 177 µm², against 467 065 for the 2-datapath interleave and 420 950 for the calibration build (same script). On the v3 floorplan: global-route wirelength **3.28 m** (v3 5.02, calibration 3.59), Metal3 use **58 %** (81 %, 66 %), overflow 70 (5 712, 57). Post-route-repair minimum period (OpenROAD `report_clock_min_period`) 21.49 ns, so 20 ns is not met yet.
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
  - **Clock fault in o15–o19:** OpenROAD's clock tree synthesis leaves the `CLK` pin of one of the 72 clock gates on no net (engine 0 FIFO word 3 in o15–o18, engine 2 CLKDIV in o19), so that word could never be written. Its log shows it (`clk` reaches 81 of 82 sinks) but nothing fails until the disconnected-pin check after detailed routing. o1–o14 are not affected. It reproduces in the clock tree step alone, and clustering size, clustering diameter and post-processing settings do not change it; the cause inside the tool is not known. Fix: a flow step after the clock tree (`asic/protoemu/scripts/odb_clock_gates.py`) puts a lost gate on the clock branch of the nearest gate, and stops the flow if any other standard-cell input or SRAM clock is open. Tested on a good tree, a faulty tree, a placement without clock tree, and a tree with three pins cut on purpose. The o15–o18 timing figures leave out the paths through that one gate.
  - o19 (o18 with nine `PL_SOFT_OBSTRUCTIONS` strips, 7 µm of every 28 µm, in the two patches: initial placement leaves them empty and later buffers may use them): highest mid-die pin density 0.16 per µm² (o18 0.18), overflow 3 with 10 % held back before the post-route repair, the same as o18. Stopped there because of the clock fault.
  - o20 (o19's placement with the clock gate connected, and antenna repair margin 30 instead of 10) was stopped in the post-route repair: worst slack stayed near −2.05 ns (including the 0.3 ns margin) for hundreds of iterations.
  - **Buffer chains:** the cause in o20 is OpenROAD's setup repair after the clock tree. It put runs of 42, 30, 25, 11, 10 and 8 `rebuffer*` cells in series between cells 27 to 97 µm apart (838 µm walked for 39 µm in the worst case). The 42-buffer run is in the worst path and takes about 5 ns of it. o14 has runs of 49, 43 and 39, and o18's post-route repair added one of 39 (797 µm for 20 µm); o15, o16 and o6 have none. Fix: `asic/protoemu/scripts/odb_buffer_chains.py`, a flow step before global routing, shortens a run to its first buffer if it walks more than 1.5 times the straight distance. The first version removed runs whole: on o20's state 6 runs (126 buffers), and all 122 754 other pins kept the same source (separate check, which catches a planted swap). Keeping one buffer matters, see o22. Runs that cross real distance (`wire*`, about 800 µm) stay.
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
