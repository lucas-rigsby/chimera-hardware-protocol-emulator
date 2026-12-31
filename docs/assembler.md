# Writing a program

To teach the chip a new protocol, you write a text file of at most 64 instructions. The
assembler (`sw/asm`) turns that file into 32-bit words, and the host writes those words
into an engine's instruction memory. You can do all of this without having the chip,
because the reference model runs the same programs.

This page takes you as far as a running program, and [isa.md](isa.md) covers every
instruction in full detail.

## A first program

A UART transmitter is a good place to start. This one sends 8 data bits with no parity,
and you can find it in `sw/protocols/uart_tx`:

```
    set pins, 1          ; the line idles high
    set y, 7
.wrap_target
    pull                 ; wait for a byte from the host
    mov deadline, y      ; first deadline: 8 clks from now
    set x, 7             ; 8 data bits
    wait 1 deadline+     ; wait for the deadline, then add one bit period to it
    set pins, 0          ; start bit
bit:
    wait 1 deadline+
    out pins, 1          ; next data bit
    jmp x--, bit
    wait 1 deadline+
    set pins, 1          ; stop bit
    wait 1 deadline+
.wrap
```

The most important instruction here is `wait 1 deadline+`. It releases on the engine's
first turn at or after the deadline, and then moves the deadline on by one period. The
instructions between two waits can therefore take as long as they need, provided that they
fit within the bit, and the next edge doesn't move. The
[write-up](writeup.md#never-count-always-look-at-the-clock) explains why this works better
than counting cycles.

## Does it fit in the bit?

This is worth checking for every loop you write. An engine runs one instruction every
4 clks (80 ns), or every 2 clks in fast mode, where only engines 0 and 1 run. The
instructions between two waits have to fit into one bit period. At 3 Mbaud, for example, a
bit lasts about 16 clks, which leaves room for 4 instructions.

You can also have the assembler check this for you. These two lines are at the top of the
UART program:

```
.assume period=50e6/115200
.timing start, stop, 3904, 3908   ; start bit to stop bit = 9 periods = 3906.2 clks
```

`.timing from, to, min, max` states how many clks are allowed between two labels. The
assembler works out the shortest and the longest time over every path through the program,
and it rejects the program if either one is outside the limits. If you give the same label
twice, the limit applies to one pass of the loop around it.

Those times depend on settings that the host makes, so `.assume` states which ones the
limits are meant for. It takes `period=`, `clkdiv=` and `mode=fast`, and without it the
assembler expects CLKDIV 1 and normal mode. It doesn't configure anything on the chip.

There are two things to keep in mind when you choose the limits:

- The time of a label is the turn in which its instruction takes effect. Turns are 4 clks
  apart, so a bit of 434.03 clks takes either 432 or 436, and the limits have to allow
  for both.
- The assembler can't know how long the outside world takes, so it counts a `pull`, or a
  `wait` for a pin, as if it never had to wait.

## Assemble it

From the repository root:

```python
import sys; sys.path.insert(0, "sw")
from asm.asm import assemble

p = assemble(open("sw/protocols/uart_tx/firmware.asm").read())
print(len(p.words), "words:", [f"{w:08x}" for w in p.words])
```

You can also do it from the command line, which lists the time of every loop as well:

```sh
PYTHONPATH=sw python3 -m asm sw/protocols/uart_tx/firmware.asm
```

## Run it on the chip

No chips have been made yet, but once they are, you will load a program over the SPI host
link in five steps (the register numbers are in [regmap.md](regmap.md)):

1. Write the words to the engine's instruction memory with WRITE_IMEM.
2. Set the engine's wrap addresses, pins, shift options and PERIOD.
3. Give it its output pins with GPIO_OWN.
4. Enable it with CTRL.
5. Send data with TX_PUSH and read it back with RX_POP.

For a complete example, `asic/protoemu/test/test.py` does exactly this for UART, SPI and
I2C at the same time.

## Run it without a chip

The quickest way is the browser playground. Run `make site` and serve the `site/` folder,
then paste your program in, press Run and look at the pins.

If you prefer Python, `sw/proto/bench.py` connects a program to models of the device at the
other end of the bus. Once your program works,
[sw/protocols/README.md](../sw/protocols/README.md) explains how to add it as a protocol
with its own test.
