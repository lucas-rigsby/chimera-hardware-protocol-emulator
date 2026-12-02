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
2. Add `.timing` annotations for the protocol's critical intervals (R38).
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
- If a protocol cannot be written well, write down why in `GAPS.md` in this
  directory: which primitive is missing, and the cycles per bit you needed.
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
- Keep the firmware within its bank: 64 instructions per engine (R3), 128 for
  CAN (R32).

## Status

| Protocol | Firmware | sigrok decoder | Test | Req |
|---|---|---|---|---|
| UART TX 115 200 | `uart_tx` | uart | `test_uart_tx_115200` | R15 |
| UART RX 115 200 | `uart_rx` | uart | `test_uart_rx_115200` | R15 |
| SPI controller, mode 0 | `spi_controller` | spi | `test_spi_controller_mode0` | R16 |
| I2C controller (write, NACK) | `i2c_controller` | i2c | `test_i2c_controller_write_100k`, `test_i2c_controller_nack` | R18 |

## Backlog, by family

The required ones come first. "Decoder" is the sigrok decoder to referee with.

| Family | Protocols | Decoder | Notes |
|---|---|---|---|
| Serial | UART other baud rates up to 3 Mbaud, SPI modes 1–3 and target, I2C read, repeated START, clock stretching, I2C target | uart, spi, i2c | finishes R15–R19 |
| Debug | JTAG controller, SWD host | jtag, swd | R28, R29 |
| Input devices | PS/2 device and host | ps2 | R30, R31 |
| Automotive | CAN 2.0A/B at 125k–1M, LIN | can, lin | R32 uses the R23 stuffing and R13 CRC-15 |
| Lighting and show | WS2812, DMX512, DALI | rgb_led_ws281x, dmx512, dali | |
| Sensors and buses | 1-Wire, Wiegand, Microwire; SENT, SDI-12 | onewire_link + onewire_network, wiegand, microwire; none for SENT or SDI-12 | SENT and SDI-12 have no sigrok decoder, so their peer model referees and the test says so |
| IR and remotes | NEC IR, RC-5 | ir_nec, ir_rc5 | RC-5 is Manchester in software |
| Audio and media | I2S or TDM transmit, MIDI, CEC | i2s, midi, cec | |
| Industrial | Modbus RTU | modbus | CRC-16/MODBUS fits the R13 LSB rule |
| Motor and misc | DShot, PWM/servo, quadrature decode, HD44780 | pwm, (own model) | where sigrok has no decoder, the peer model is the referee; say so |
| USB low-speed | packets at 1.5 Mbit/s with NRZI, stuffing, CRC-5/16 | usb_signalling, usb_packet | out of scope in the spec today: needs a spec change before it can be claimed |
