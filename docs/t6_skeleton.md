# T6 skeleton: all 10 SRAM macros on the 8x4 CMOS5L tile

Status: **T6 met.** The skeleton hardens through the Tiny Tapeout CMOS5L flow and passes precheck (run 3, 2026-12-03). See "Status" at the end.

This is the schedule gate of spec T6 and the mitigation run for risks R-2 and
R-8 in `docs/microarch.md`. It shows that all 10 SRAM macros of the design fit,
get power, and route through the Tiny Tapeout IHP CMOS5L flow and precheck.
It is not the engine core.

## What was built

The Tiny Tapeout project is in `asic/t6_skeleton/`, laid out as the root of a
`ttihp-verilog-template` repository. `asic/t6_skeleton/export.sh` copies it
into its own repository, which is where the Tiny Tapeout GitHub actions run:
private repo `lucas-rigsby/tt-t6-sram-skeleton`.

| Part | File |
|------|------|
| Top `tt_um_lucas_rigsby_t6_skeleton` | `src/tt_um_lucas_rigsby_t6_skeleton.v` |
| Macro black boxes for synthesis and lint (`ifndef SIM`) | `src/sram_bb.v` |
| Reset and input synchronizers (links to `rtl/sync/`) | `src/rst_sync.v`, `src/sync_2ff.v` |
| LibreLane config, generated from the placement table | `scripts/gen_config.py` → `src/config.json` |
| PDN config without the per-macro grid | `src/pdn_cfg.tcl` |
| Custom steps (stripes onto SRAM columns, SRAM pin diodes, netgen fix) | `librelane_plugin_t6.py`, `scripts/odb_stripes.py`, `scripts/odb_sram_diodes.py` |
| SRAM views (GDS, LEF, lib, CDL) | `macros/` |
| SRAM behavioral models | `test/ihp_sram/` |
| cocotb test | `test/test.py`, `test/tb.v`, `test/Makefile` |

### Macros and tie-offs

| Instances | Macro | Role |
|-----------|-------|------|
| `imem{0..3}_lo`, `imem{0..3}_hi` | `RM_IHPSG13_1P_64x16_c2` (236.80 × 64.36 µm) | IMEM banks 0-3; `_lo` holds bits 15:0, `_hi` bits 31:16; a pair shares address and controls |
| `dmem0`, `dmem1` | `RM_IHPSG13_1P_512x32_c2_bm_bist` (416.64 × 191.34 µm) | DMEM |

Tie-offs as in `docs/sram_integration.md`: `A_DLY = 1`, `A_MEN = A_REN | A_WEN`
(REN and WEN are never both high), and on the 512x32 `A_BM` all ones and every
`A_BIST_*` input 0. All requests come straight from flip-flops.

### Skeleton logic

The logic only keeps each macro alive and observable:

- **Host port.** A byte-wide port on `ui_in` with strobe, command and view on
  `uio_in[3:0]` (2-FF synchronized). It reads and writes any word of any
  target (0-3 IMEM banks, 4-5 DMEM). A read word comes out byte by byte on
  `uo_out`. Protocol in `asic/t6_skeleton/docs/info.md`.
- **March BIST.** It writes an address-unique pattern to all 1280 words, reads
  them back at one read per clock, then repeats with the complement. Status
  (done, fail, busy, first failing target) appears on `uo_out`. The back-to-back
  reads put the SRAM clock-to-output in a real register-to-register path:
  macro `A_DOUT`, 6:1 × 32-bit mux, 32-bit compare, flag register.

Every `A_DOUT` bit reaches `uo_out` through the read-data mux and the compare,
so synthesis cannot remove any macro.

### Simulation

`make test BLOCK=t6_skeleton` (root Makefile) or `cd asic/t6_skeleton/test && make`.
It uses the PDK behavioral models (`-DSIM -DFUNCTIONAL`):

1. random data written to every word of all 10 macros through the host port,
   then all 1280 words read back and compared;
2. the BIST passes (done, no fail);
3. with IMEM bank 2's read data forced to 0, the BIST reports a fail on target 2.

All three pass (4 s in Icarus 13, cocotb 2.1).

## Toolchain decision

Nothing for LibreLane is installed on the development Mac (no Docker, no Nix).
The official Tiny Tapeout flow now supports an 8x4 CMOS5L tile
(`tt-support-tools` main, `tt_block_8x4_pgvdd.def`), so hardening runs in
GitHub Actions with the template's workflows at tag `ttihp27a`:

- GDS: the steps of `TinyTapeout/tt-gds-action@ttihp27a` written out in the
  repo's `gds.yaml` (with progress logging and an unconditional log upload),
  LibreLane 3.1.0.dev4 in its container, PDK `ihp-sg13cmos5l` via ciel,
  tt-support-tools pinned at `76fd03a5`;
- precheck: `TinyTapeout/tt-gds-action/precheck@ttihp27a`, IHP-Open-PDK
  `89d42ee6d2fd9b50b86a1aada6fee6673c3e6008`;
- the macro views and behavioral models are vendored from that same PDK commit.

The custom steps load as a LibreLane plugin from the repository root, both on
the runner and inside the LibreLane container (it mounts the working directory
and runs `python3 -m librelane`). PRISM hardens locally and publishes with
`custom_gds`; here LibreLane runs on the Actions runner instead, which T3 allows.

## Macro placement

All positions come from `PLACEMENT` in `scripts/gen_config.py`. Tile:
1724.16 × 710.64 µm, core x 2.88-1721.28, y 3.78-706.86. The Metal4 signal
pins sit at the top left (x 29.8-191.0).

| Instance | x (µm) | y (µm) | Orientation | Pin edge |
|----------|--------|--------|-------------|----------|
| dmem0 | 3.36 | 3.78 | FS | top, y 195.12 |
| dmem1 | 3.36 | 340.20 | N | bottom, y 340.20 |
| imem0_lo / imem0_hi | 542.88 | 3.78 / 302.40 | FS / N | lo up (y 68.14), hi down (y 302.40) |
| imem1_lo / imem1_hi | 812.64 | 3.78 / 302.40 | FS / N | same |
| imem2_lo / imem2_hi | 1082.40 | 3.78 / 302.40 | FS / N | same |
| imem3_lo / imem3_hi | 1352.16 | 3.78 / 302.40 | FS / N | same |

![Run 3 layout](t6_skeleton_layout.jpg)

The render (from the TT action) is drawn with y pointing down. The DMEM
macros are at the left, the IMEM rows are on the right, the logic sits in the
channel between them, and the upper half of the tile is free for the engines.

Rules behind it:

- Every x is 3.36 + 44.96k (the Jane Street FAQ prefers 3.36 + 11.24n; 44.96
  is 4 × 11.24). The 1P macros' left-array power columns repeat every
  11.24 µm, so the tile's VPWR/VGND pairs (2.1 µm wide, 3.52 µm apart) land on
  VDD!/VSS! column pairs.
- The IMEM x positions are the phase of that grid (k a multiple of 6) that puts
  the most 64x16 pins on the 0.48 µm Metal2 track grid. 15 of its 43 pins are
  off-grid at any x (the router reaches them anyway, as it does on the 512x32,
  which has the same pin pattern). At k = 11 it is 23.
- Macros sharing an x range are the same macro at the same x. The power
  stripes run the full core height, so a stripe on one macro's column must hit
  the same column in every macro it crosses.
- Every pin edge faces open space. Bank b's `_lo` macro (bottom row, pins up)
  and `_hi` macro (second row, pins down) face a 234 µm channel that holds the
  logic.

Halos: 2.0 µm horizontal, 0.48 µm vertical. Routing obstructions on Metal2-4
cover each macro except the 2.6 µm strip at its pin edge.

## Power

The tile PDN is a single layer of Metal4 stripes, and the macros' power pins
are Metal4 columns: VSS! full height, VDD! in the periphery below
y = 38.8 µm, VDDARRAY! over the bit-cell arrays above y = 45.5 µm, and full-height
VDD! columns in the middle band. pdngen trims its stripes around macros, so it
cannot connect them. `Project.ExtendPowerStripes` (PRISM's `odb_stripes.py`)
runs right after `OpenROAD.GeneratePDN`. For each SRAM it moves the stripes
that cross it onto the macro's own columns, completes VPWR/VGND pairs in each
array and in the band, and adds a pair on every other position of each array
(`EXTEND_STRIPES_SRAM_ARRAY_EVERY_OTHER`). VPWR stripes join VDD! and
VDDARRAY!, which are separate pins on the macro. `PDN_MACRO_CONNECTIONS` ties
VDD!, VDDARRAY! and VSS! to VPWR and VGND for the netlist and LVS.

## Antenna and DRC

- The SRAM LEFs have no antenna data. `Project.DiodesOnSramPins` puts one
  `sg13cmos5l_antennanp` on every SRAM input pin before global routing, and
  rule-based antenna repair stays on (`DRT_ANTENNA_REPAIR_ITERS` 6).
- Magic DRC is off (it does not understand the SRAM bit cells). KLayout DRC
  inside the flow is off too, as in the TT template; precheck runs the full
  KLayout CMOS5L deck on the final GDS.
- `ERROR_ON_ILLEGAL_OVERLAPS` 0: Magic extracts the SRAM from its LEF abstract,
  whose Metal4 OBS has a bar at the VDD!/VDDARRAY! break that VPWR stripes cross.
  PRISM waived 22 such overlaps; this design has 292, all at that break (see Results).

## Results

Run 3, `lucas-rigsby/tt-t6-sram-skeleton` commit `aa65448` (Actions run
47142822342, 2026-12-03): the GDS job took 34 minutes, then precheck and the
gate-level test ran. LibreLane 3.1.0.dev4, IHP-Open-PDK 89d42ee6,
tt-support-tools 76fd03a5.

**Flow:** completes with no errors. Detailed routing converges in 4
iterations (116, 15, 8, 0 violations). LVS is clean (0 differences of any
kind), with 0 antenna violations after routing.

**Area** (die 1724.16 × 710.64 µm = 1.225 mm²)

| Item | µm² | Share of core (1.208 mm²) |
|------|-----|-----------------------------|
| 10 macros | 281,363 | 23.3 % |
| Standard cells (3008, incl. 540 diodes, 377 hold buffers) | 39,338 | 3.3 % |
| Utilization reported by the flow | | 26.5 % |

The skeleton logic is 230 flip-flops and about 1,500 gates. About 70 % of the
core is still free for the engines, host interface and DMEM logic, but the
free area is the upper half and the strips between the macros, not one block.

**Timing** at `CLOCK_PERIOD` 18 ns (55 MHz, the T1 synthesis target):

| Corner | Setup WNS | Hold WNS |
|--------|-----------|----------|
| nom_slow_1p08V_125C | +6.60 ns | +0.61 ns |
| nom_typ_1p20V_25C | +10.97 ns | +0.26 ns |
| nom_fast_1p32V_m40C (macro libs at −55 °C) | +12.44 ns | +0.08 ns |

The worst setup path at the slow corner is the BIST compare: `dmem0`
`A_DOUT` arrives at 7.67 ns (0.82 ns clock latency plus 6.84 ns clock-to-out),
then goes through the 6:1 × 32-bit read mux and the 32-bit compare into the fail
flag, with 6.6 ns to spare. The 64x16 IMEM clock-to-out is about 1.5 ns shorter
(5.3 ns in its .lib). For T1 this means: an SRAM read plus about 4 ns of
logic leaves about 6.6 ns at 55 MHz, or about 8.8 ns at 50 MHz.

Slew/cap: the slow-corner STA reports 70 max-slew, 35 max-cap and 16
max-fanout violations, all on the skeleton's shared high-fanout buses: one
address and data bus drives all 10 macros, and the read mux has wide selects.
The worst is 1.05 ns against the 0.75 ns limit. LibreLane reports them as
warnings. Run 4 added `RUN_POST_GRT_DESIGN_REPAIR`, which only brought them to
66 / 32 / 16. They are left as they are: this bus exists only in the skeleton.
The real design has a separate bus per bank and does not share this net
structure.

**Power grid** (`58-openroad-irdropreport/irdrop.rpt`): "All shapes on net
VPWR are connected", likewise for VGND. The worst IR drop is 0.3 mV, but that
analysis carries only standard-cell power, not the macros'. The stripe step
log shows each 64x16 getting 11 VPWR and 11 VGND stripes (array L 4 pairs,
band 2, array R 5) and each 512x32 getting 19 and 19.

**Illegal overlaps:** 292, waived with `ERROR_ON_ILLEGAL_OVERLAPS` 0. All
292 are in the five y bands where VPWR stripes cross the macros' LEF Metal4
obstruction bar at the VDD!/VDDARRAY! break: one band per IMEM row and one per
DMEM. That is the same case as PRISM's 22 for two 512x32. The GDS has no metal
there, and precheck DRC and LVS are clean.

**Precheck** (`precheck_reports/results.md`): all pass. That covers KLayout
SG13CMOS5L DRC, pin label overlapping drawing, zero area, KLayout checks, pin
check, boundary, layer check (it accepts the SRAM layers), cell names, analog
pins and Verilog syntax.

**Gate-level test:** on the hardened netlist with the SRAM behavioral models,
the full write and read-back of all 1280 words and the BIST pass. The third
test (fault injection) failed in run 3 only because it forced the RTL net
`dout2`, which the netlist does not have. It now forces the macros' `A_DOUT`
ports.

## Problems hit

1. **First Actions run: no visibility.** The stock action ran the hardening
   step for 4.5 h without a visible log. A job that hits the 6-hour limit skips
   the log upload, so the run was canceled. The workflow now spells out the
   action's steps with a 300-minute limit on hardening, a progress print every
   5 minutes, per-step timing and an unconditional log upload.
2. **Detailed routing never converged (run 2).** The first layout had two
   columns of four IMEM macros, each bank's pair facing across a 41 µm
   channel. Every step up to routing took 2 minutes; detailed routing then
   swung between 1,200 and 6,000 Metal2/Metal3 shorts for 5.7 h. The 86 pins
   per channel could only escape sideways (Metal2-4 are blocked over the
   macros) into a 78 µm gap shared by both columns. Fix: the two-row layout
   above, with every pin edge facing open space. Detailed routing is now also
   capped at 40 iterations with a DRC report every 4, so a bad layout fails
   inside the job limit.
3. **"No pins on routing grid" (DRT-0418).** 15 to 23 pins per 64x16,
   depending on its x phase. These are warnings, not a blocker: the router
   reaches the pins off-grid. The x phase with the fewest off-grid pins was
   chosen.
4. **KLayout DRC inside the flow** was turned off (`RUN_KLAYOUT_DRC` 0, the TT
   template default) after run 1, on the guess that it caused the stall. Run
   2 showed the stall was detailed routing, so it can be turned back on if
   in-flow DRC is wanted. Precheck runs the full CMOS5L DRC on the final GDS
   either way.
5. **Ciel's CMOS5L PDK and the SRAM symlink.** `sg13cmos5l_sram` is a
   symlink to `sg13g2_sram` in IHP-Open-PDK, and run 2 showed ciel does
   download `sg13cmos5l_sram.tar.zst`. To stay independent of that, the macro
   views are vendored in `macros/` from the same commit.
6. **Pushes to the TT repo time out client-side.** The update still lands;
   check with `git fetch` before retrying.

## Power-stripe step: which and why

The flow uses Tiny Tapeout's official `Project.ExtendPowerStripes`
(`librelane_plugin_sram_pdn.py` and `odb_stripes.py`, unmodified from
`TinyTapeout/ttihp-cmos5l-sram-example` 15ac9bc8), as the Jane Street FAQ
recommends. Run 1 used PRISM's copy. TT's `odb_stripes.py` is byte-for-byte
PRISM's, apart from an attribution header, and its `pdn_cfg.tcl` matches ours.
So the switch changed only the pin-face margin, from PRISM's 0 to the step's
default of 3 µm, and run 3 uses the official step. TT calls this power scheme
experimental, not yet silicon-proven; the 64x16 macro itself is not
silicon-proven either (R-2). Two PRISM additions stay, in
`librelane_plugin_t6.py`: one antenna diode on every SRAM input pin (the SRAM
LEFs carry no gate-area data, so the rule-based repair cannot protect those
nets) and the netgen fix for `\VDD!`-style pin names in the LVS JSON.

## Reproduce

```bash
make test BLOCK=t6_skeleton                     # behavioral simulation
python3 asic/t6_skeleton/scripts/gen_config.py  # after a placement change
asic/t6_skeleton/export.sh <checkout of lucas-rigsby/tt-t6-sram-skeleton>
```

Then commit and push in that checkout; the `gds` workflow hardens, runs
precheck and the gate-level test. Its `GDS_logs` artifact holds `runs/wokwi`.

## Status

**T6 is met on 2026-12-03**, ahead of the 2026-12-15 gate, so the flip-flop
fallback (R3/R36) is not needed.

Run 4 (commit `9a1580f` in the TT repo, Actions run 47198203271, 43 min) is
fully green:

- `gds` passes;
- `precheck` passes all 10 checks;
- `gl_test` passes 3 of 3 on the hardened netlist: write and read-back of
  all 1280 words, the BIST, and the BIST catching a dead bank.

Run 4's numbers match run 3's within noise:

- setup WNS +6.58 / +10.97 / +12.43 ns (slow / typ / fast);
- hold WNS +0.61 / +0.29 / +0.10 ns;
- LVS clean, 0 routing DRC errors, 0 antenna violations, the same 292 waived
  overlaps;
- all VPWR and VGND shapes connected.

Open points for the real design (not T6 blockers):

- The power scheme (TT's stripe step) and the 64x16 macro are not
  silicon-proven (R-2).
- The macros' power is not part of the IR-drop analysis.
- The final layout should keep every pin edge facing open space (problem 2):
  this rules out the original "bank pair beside its engine" idea from
  `docs/sram_integration.md` unless each pair still faces open space.
