# Protocol corpus

Every protocol the chip claims is firmware in this directory, verified the same
way:

1. The firmware runs on the cycle-exact reference model (`sw/iss`, the contract
   the RTL is checked against, R33).
2. A peer device model drives the other end of the bus (`sw/proto/bench.py`).
3. The resolved pin levels are decoded by **sigrok's protocol decoders**
   (`sw/proto/sigrok.py`): third-party code, independent of our firmware and our
   peer models.
4. The test passes only when sigrok's decode, the firmware's own FIFO results,
   and the peer's view all agree.

```sh
brew install sigrok-cli                       # once
python3 -m pytest -q sw/protocols/            # whole corpus
```

## Adding a protocol

1. Create `sw/protocols/<name>/firmware.asm`. The header comment says:
   - which pins it uses;
   - the host word format for TX and RX;
   - the PERIOD or CLKDIV it expects;
   - the requirement ID it serves, if any (R15–R32, R37).
2. Add `.timing` limits for the protocol's critical intervals (R38), and an `.assume` line
   with the PERIOD, CLKDIV or fast mode they are meant for. The assembler rejects a program
   that can break one ([docs/assembler.md](../../docs/assembler.md)).
3. In `test_corpus.py`, or a `test_<name>.py` beside it, build a `Bench(cfg)`.
   `cfg` is the same dict the playground uses: `source`, `pins`, `shift`,
   `period`, `own`, `tx`, `idle`. Then:
   - add peers from `proto/bench.py`, or write a new `Peer`;
   - `run()` it;
   - decode with `sigrok.decode(cap, "<decoder>", {channel: gpio}, {options}, "<ann>")`.
4. **Assert three things:**
   - sigrok's decoded values;
   - the RX FIFO contents;
   - the peer's received data.

   Cite the R-number in the test docstring, so `spec_trace.py` counts it.
5. **Prove the test has teeth:** break the firmware once (wrong period, missing
   edge) and confirm the test fails. Then restore it.
6. Optionally, add it to `site/playground/examples.json`.

Run `sigrok-cli -L` to see the 140 decoders, and `sigrok-cli -P <dec> --show`
for a decoder's channels, options and annotation classes.

## Rules for contributors (and parallel sessions)

- **Do not edit** `sw/iss/`, `sw/asm/`, `docs/spec.md`, `docs/isa.md` or
  `docs/regmap.md`. They are the contract.
- If a protocol cannot be written well, write down why in `GAPS_<family>.md` in
  this directory: which primitive is missing, and the cycles per bit you needed.
  Examples: an instruction would help, or a FIFO is too shallow. Those notes
  feed spec changes, and they are how the corpus tests the ISA before the RTL
  freezes.
- Peer models must follow the protocol standard, not the firmware. When a
  sigrok decoder exists, sigrok is the referee.
- Model real bus conditions:
  - Open-drain lines idle high (the default). Push-pull clocks idle at their
    mode's level: set `idle` in the cfg.
  - The 2-flop input synchronizer and 1-clk peer reaction are already in the
    bench.
- Keep the firmware within its bank: 64 instructions per engine (R3). CAN is
  the exception: it runs as a whole-chip mode with all 4 banks (R32).

## Status

35 firmware programs, all passing on the reference model (`sw/iss`). The
lockstep test (`tb/test_core_lockstep.py`, R33) replays the protocol tests on the RTL. "Words" is the
assembled size; one IMEM bank holds 64 (R3). "Referee" is the sigrok decoder,
or the peer model where sigrok has none. Each family's `GAPS_<family>.md`
says what the ISA made hard, and [`docs/isa_review.md`](../../docs/isa_review.md)
collects those findings in one list.

| Family | Firmware | Words | Referee | Tests | Req |
|---|---|---|---|---|---|
| Serial | `uart_tx` | 13 | uart | `test_corpus.py`, `test_serial.py` (115 200 baud to 3 Mbaud) | R15 |
| | `uart_rx`, `uart_rx_fe` | 13, 17 | uart | baud rates, mismatch, framing error | R15 |
| | `spi_controller`, `spi_controller_modes` | 3, 13 | spi | mode 0; modes 0–3, loopback, 1 kHz | R16 |
| | `spi_target` | 31 | spi | modes 0–3, R17 example | R17 |
| | `i2c_controller`, `i2c_controller_rw` | 39, 53 | i2c | write, NACK, read, repeated START, clock stretching | R18 |
| | `i2c_target` | 63 | i2c | read, wrong address, repeated START, stretching while TX empty | R19 |
| Debug | `jtag_controller` | 8 | jtag | `test_debug.py`: reset + IDCODE, BYPASS, long scans | R28 |
| | `swd_host` | 54 | swd | DPIDR read, WAIT, parity error, write/read back, lockout | R29 |
| PS/2 | `ps2_device` | 64 | ps2 | `test_ps2.py`: spec example, bad parity, inhibit and retry | R30 |
| | `ps2_host` | 49 | ps2 | spec examples, missing ACK, parity and framing errors | R31 |
| Automotive | `can_node` (`bit.asm` + `frame.asm`) | 127 + 89 | can | `test_can.py`: R32 example at 125k–1M, ±0.5 % offset, sample point 50–90 % (60–85 % at 1 Mbit/s, via the R35 match stamp), frame kinds, errors; 90 % at 1 Mbit/s is a strict xfail (outside R32); 2 engines, all 4 banks | R32 |
| | `lin` | 35 | uart + lin | `test_can.py`: commander publish and read, ±1 % responder baud | — |
| Lighting | `ws2812_tx` | 13 | rgb_led_ws281x | `test_lighting.py` | — |
| | `dmx512_tx` | 28 | dmx512 | | — |
| | `dali_tx` | 21 | dali | | — |
| Sensors | `onewire_controller` | 31 | onewire_link | `test_sensors.py`: Read ROM, bad CRC | — |
| | `wiegand_tx` | 30 | wiegand | Wiegand-26 | — |
| | `microwire_controller` | 18 | microwire | 93C46 write and read | — |
| | `sent_tx` | 44 | peer model (no sigrok decoder) | fast channel, 3 µs tick | — |
| | `sdi12_sensor` | 61 | uart + peer model | address query, other address silent | — |
| IR and media | `nec_ir_tx`, `nec_ir_tx_carrier` | 41, 59 | ir_nec | `test_media.py`: frame, repeat, timing, 38 kHz carrier | — |
| | `nec_ir_rx` | 37 | ir_nec | frame, repeat, short-burst rejection | — |
| | `rc5_tx` | 20 | ir_rc5 | two frames, timing | — |
| | `i2s_tx` | 22 | i2s | 24-bit 48 kHz, 16-bit | — |
| | `midi_out` | 16 | uart (31 250 baud) | notes, baud | — |
| | `cec_initiator` | 36 | cec | ACKed frame, poll NACK, timing | — |
| Industrial (R34, after the freeze) | `modbus_rtu_client` | 48 | modbus | `test_industrial.py`: published read example, ±2 % server clock, write, exception, broadcast, corrupt reply | R34 |
| | `dshot_tx` | 27 | pwm + ESC model | DShot150, 300, 600; 1200 in fast mode | R34 |
| | `hd44780_4bit` | 23 | peer model (no sigrok decoder) | reset sequence, text, busy flag, AC limits, bus contention | R34 |
| Video (R34, after the freeze) | `vga_sync` + `vga_pixels` | 16 + 39 | monitor model (no sigrok decoder) | `test_video.py`: a whole 640x480 frame, sync pulses, any enable moment, beside I2S and UART; 2 engines and both DMEM banks | R34 |
| Record/replay | `sw/programs/record.asm`, `replay.asm` | | trace comparison | `sw/iss/test_iss.py` (P14 over random traces; `--p14` runs 1000) | R37 |

"—" in the Req column means a bonus protocol: not claimed (the spec's
out-of-scope list covers protocols it does not name), and written before
`rtl-freeze`, so it cannot count toward R34. The industrial and video families were
written after the tag. See [`GAPS_industrial.md`](GAPS_industrial.md) and
[`GAPS_video.md`](GAPS_video.md).

Every test file also has "teeth" checks: each firmware was broken on purpose
once and its test failed.

## Backlog

| Family | Protocols | Decoder | Notes |
|---|---|---|---|
| Motor and misc | PWM/servo, quadrature decode | pwm, (own model) | the remaining R34 candidates; Modbus RTU, DShot and HD44780 are done |
| USB low-speed | packets at 1.5 Mbit/s with NRZI, stuffing, CRC-5/16 | usb_signalling, usb_packet | out of scope in the spec today: needs a spec change before it can be claimed |
