# Chimera: a protocol emulator you can reprogram

What if your chip could learn a protocol after it was made?

Chimera is a small chip with four engines that run short programs to read and drive pins
at the right moment. No protocol is built into the silicon, so UART, SPI, I2C, CAN, JTAG
and the rest are all programs that you can load, change or replace.

![The finished layout](docs/figures/layout.png)

It is an entry for the Jane Street Protocol Emulator ASIC competition, built for IHP's
130 nm SG13CMOS5L process on a Tiny Tapeout 8x4 tile at 50 MHz. The write-up,
**[Building a chip that speaks any protocol](docs/writeup.md)**, explains how it works,
how we checked it, and what went wrong on the way.

The finished layout is in its own repository,
**[tt-protoemu](https://github.com/lucas-rigsby/tt-protoemu)**, where Tiny Tapeout's
GitHub actions check it.

## What it does

- **Four engines at once**, each with its own program, pins, FIFOs and timers.
  They share one datapath and take turns in a fixed order, so one engine never
  disturbs another's timing. There is also a fast mode, in which two engines run at
  twice the rate and the other two are off.
- **Drift-free deadlines:** a program waits for an absolute time on the chip's clock,
  with a period that can include a fraction, so timing errors don't add up from bit to
  bit.
- **General helpers in place of protocol blocks:** a configurable CRC unit, bit
  stuffing, multi-pin pattern waits, edge timestamps and engine-to-engine FIFOs.
- **Record and replay** of pin traffic into 4 KB of on-chip memory, with every
  edge within one engine turn.
- **A simple host link:** a microcontroller loads programs and moves data over SPI.

35 firmware programs cover serial, debug, PS/2, automotive, lighting, sensor, media,
industrial and video protocols. Modbus RTU, DShot, HD44780 and VGA were written after
the hardware was frozen. The full list, with the independent decoder that judges each
one, is in [sw/protocols/README.md](sw/protocols/README.md).

## Try it

The **[playground](https://lucas-rigsby.github.io/chimera-hardware-protocol-emulator/playground/)**
runs the assembler and the reference model in your browser, so you can edit a program, run
it and look at the pins without having the chip. The first example runs four
protocols at once, one per engine, and the second draws a VGA picture. Its source is in `site/playground/`, and
`make site` builds a local copy. If you want to write a program of your own,
[docs/assembler.md](docs/assembler.md) is the place to start.

## Find your way around

| Path | Contents |
|---|---|
| [docs/spec.md](docs/spec.md) | What the chip must do: numbered requirements |
| [docs/isa.md](docs/isa.md) | The instruction set and its encodings |
| [docs/regmap.md](docs/regmap.md) | Host registers |
| [docs/writeup.md](docs/writeup.md) | Start here: the story of the design, how it was checked, and what we can't show |
| [docs/microarch.md](docs/microarch.md) | How the hardware is built, and its layout results |
| [docs/layout_history.md](docs/layout_history.md) | The log of every trial layout |
| `rtl/` | Verilog source |
| `sw/asm`, `sw/iss` | Assembler and cycle-exact reference model |
| `sw/protocols` | Protocol firmware, bus models and tests |
| `tb/`, `formal/` | cocotb testbenches and formal proofs |
| `asic/protoemu/` | The Tiny Tapeout project; `layout/` has the final layout's signoff results |
| `asic/t6_skeleton/` | The SRAM floorplan test that came first; also holds the SRAM macros |

## Run the checks

The tests need Python 3.12 with cocotb and pytest in `.venv`, Icarus Verilog,
`sigrok-cli`, and the OSS CAD Suite in `~/eda/oss-cad-suite`.

```sh
make lint      # Verilator
make test      # RTL against the reference model, cycle by cycle
make formal    # SymbiYosys proofs
make models    # reference model and all protocols, in both modes
make coverage  # which lines and branches of the RTL the tests reach
make mutate    # plants small bugs in copies of the RTL and counts how many are caught
```

The reference model defines the correct behavior, and the RTL must match it on every clock
cycle. Protocol firmware is judged by sigrok's decoders wherever one exists, so that we
aren't relying on our own code to check itself.

## License

Apache License 2.0: see [LICENSE](LICENSE). Third-party files, mainly the SRAM macros
from IHP's open PDK, are listed in [NOTICE](NOTICE).
