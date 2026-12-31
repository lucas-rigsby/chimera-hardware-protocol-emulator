# Chimera: a protocol emulator you can reprogram

What if your chip could learn a protocol after it was made?

Chimera is a small chip with four engines that do one thing: run short programs that
read and drive pins at the right moment. No protocol is built into the silicon. UART,
SPI, I2C, CAN, JTAG and the rest are programs you can load, change or replace.

![The finished layout](docs/figures/layout.png)

**[Building a chip that speaks any protocol](docs/writeup.md)** tells the whole story:
how it works, how we checked it, and what went wrong on the way.

It is an entry for the Jane Street Protocol Emulator ASIC competition, built
for IHP's 130 nm SG13CMOS5L process on a Tiny Tapeout 8x4 tile at 50 MHz.

## What it does

- **Four engines at once**, each with its own program, pins, FIFOs and timers.
  They share one datapath and take fixed turns, so one engine never disturbs
  another's timing. A fast mode gives two engines twice the rate.
- **Drift-free deadlines.** A program waits for an absolute clock cycle with a
  fractional period, so bit timing does not accumulate error.
- **General helpers in place of protocol blocks:** a configurable CRC unit, bit
  stuffing, multi-pin pattern waits, edge timestamps and engine-to-engine FIFOs.
- **Record and replay** of pin traffic into 4 KB of on-chip memory, with every
  edge within one engine turn.
- A host microcontroller loads programs and moves data over SPI.

33 firmware programs cover serial, debug, PS/2, automotive, lighting, sensor, media
and industrial protocols. Three of them (Modbus RTU, DShot, HD44780) were written after
the hardware was frozen. The full list, with the independent decoder that judges each
one, is in [sw/protocols/README.md](sw/protocols/README.md).

## Try it

The playground in `site/playground/` runs the assembler and the reference model
in a browser: edit a program, run it and look at the pins. Build it with
`make site`. To write a program of your own, start with
[docs/assembler.md](docs/assembler.md).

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

The reference model is the contract. The RTL must match it on every clock cycle,
and protocol firmware is judged by sigrok's decoders where one exists, not by
our own code.

## License

Apache License 2.0: see [LICENSE](LICENSE). Third-party files, mainly the SRAM macros
from IHP's open PDK, are listed in [NOTICE](NOTICE).
