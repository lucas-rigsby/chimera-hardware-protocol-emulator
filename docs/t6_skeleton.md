# T6 skeleton: all 10 SRAM macros on the 8x4 CMOS5L tile

Status: **DRAFT, hardening in progress** (see "Status" at the end).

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

- GDS: `TinyTapeout/tt-gds-action@ttihp27a`, LibreLane 3.1.0.dev4 in its
  container, PDK `ihp-sg13cmos5l` via ciel;
- precheck: `TinyTapeout/tt-gds-action/precheck@ttihp27a`, IHP-Open-PDK
  `89d42ee6d2fd9b50b86a1aada6fee6673c3e6008`;
- the macro views and behavioral models are vendored from that same PDK commit.

The custom steps load as a LibreLane plugin from the repository root, both on
the runner and inside the LibreLane container (it mounts the working directory
and runs `python3 -m librelane`). PRISM hardens locally and publishes with
`custom_gds`; this run uses the stock GDS action instead, which T3 allows.

## Macro placement

All positions come from `PLACEMENT` in `scripts/gen_config.py`. Tile:
1724.16 × 710.64 µm, core x 2.88-1721.28, y 3.78-706.86. The Metal4 signal
pins sit at the top left (x 29.8-191.0).

| Instance | x (µm) | y (µm) | Orientation | Pin edge |
|----------|--------|--------|-------------|----------|
| dmem0 | 3.36 | 3.78 | FS | top, y 195.12 |
| dmem1 | 3.36 | 340.20 | N | bottom, y 340.20 |
| imem0_lo / imem0_hi | 497.92 | 3.78 / 109.62 | FS / N | facing, 41.5 µm channel |
| imem1_lo / imem1_hi | 497.92 | 215.46 / 321.30 | FS / N | facing |
| imem2_lo / imem2_hi | 812.64 | 3.78 / 109.62 | FS / N | facing |
| imem3_lo / imem3_hi | 812.64 | 215.46 / 321.30 | FS / N | facing |

Rules behind it:

- Every x is 3.36 + 44.96k. The 1P macros' left-array power columns repeat
  every 11.24 µm, a quarter of the 44.96 µm stripe pitch, so the tile's
  VPWR/VGND pairs (2.1 µm wide, 3.52 µm apart) land on VDD!/VSS! column pairs.
- Macros sharing an x range are the same macro at the same x. The power
  stripes run the full core height, so a stripe on one macro's column must hit
  the same column in every macro it crosses.
- Each IMEM bank's two macros face their pin edges across a channel, as PRISM
  does with its two 512x32.
- The top 320 µm (y > 386) and the right 670 µm (x > 1050) hold the logic and
  the routes to the pins.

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
- Magic DRC is off (it does not understand the SRAM bit cells); KLayout DRC
  with the PDK's CMOS5L deck is on.
- `ERROR_ON_ILLEGAL_OVERLAPS` 0: Magic extracts the SRAM from its LEF abstract,
  whose Metal4 OBS has a bar at the VDD!/VDDARRAY! break that VPWR stripes cross.
  PRISM waived 22 such overlaps; the count here is in the results below.

## Results

_Filled in from the hardening runs._

## Problems hit

_Filled in from the hardening runs._

## Reproduce

```bash
make test BLOCK=t6_skeleton                     # behavioral simulation
python3 asic/t6_skeleton/scripts/gen_config.py  # after a placement change
asic/t6_skeleton/export.sh <checkout of lucas-rigsby/tt-t6-sram-skeleton>
```

Then commit and push in that checkout; the `gds` workflow hardens, runs
precheck and the gate-level test. Its `GDS_logs` artifact holds `runs/wokwi`.

## Status

Hardening in progress.
