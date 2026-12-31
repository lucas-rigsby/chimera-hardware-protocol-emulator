# Writing a program

How do you teach the chip a new protocol? You write a text file of at most 64
instructions. You don't need the chip to try it.

The assembler (`sw/asm`) turns that file into 32-bit words, and the host writes the
words into an engine's instruction memory. This page gets you to a running program.
When you want every last detail, [isa.md](isa.md) has it.

## A first program

The simplest useful program is a UART transmitter. This one sends 8 data bits with no
parity, and lives in `sw/protocols/uart_tx`:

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

`wait 1 deadline+` is the heart of it. It releases on the engine's first turn at or
after the deadline, then moves the deadline on by one period. So the instructions
between two waits can take as long as they like, within the bit, and the next edge
doesn't move. The [write-up](writeup.md#never-count-always-look-at-the-clock) explains
why this beats counting cycles.

## Does it fit in the bit?

That is the question to ask of every loop. An engine runs one instruction every 4 clks (80 ns), or every 2 clks in fast
mode, where only engines 0 and 1 run. Budget the instructions between two waits
against the bit period: at 3 Mbaud a bit lasts about 16 clks, so 4 instructions.

`.timing from, to, min, max` states the clks allowed between two labels, and the
tools tell you when a program breaks it.

## Assemble it

From the repository root:

```python
import sys; sys.path.insert(0, "sw")
from asm.asm import assemble

p = assemble(open("sw/protocols/uart_tx/firmware.asm").read())
print(len(p.words), "words:", [f"{w:08x}" for w in p.words])
```

## Run it on the chip

No chips have been made yet. When they are, this is how to load one. Over the SPI host link (register numbers are in [regmap.md](regmap.md)):

1. Write the words to the engine's instruction memory with WRITE_IMEM.
2. Set the engine's wrap addresses, pins, shift options and PERIOD.
3. Give it its output pins with GPIO_OWN.
4. Enable it with CTRL.
5. Send data with TX_PUSH and read it back with RX_POP.

`asic/protoemu/test/test.py` does exactly this for UART, SPI and I2C at once.

## Run it without a chip

The quickest way is the browser playground (`make site`, then serve `site/`): paste the
program in, press Run and look at the pins. In Python, `sw/proto/bench.py`
connects a program to models of the other end of the bus, and
[sw/protocols/README.md](../sw/protocols/README.md) explains how to add a
protocol with its test.
