# Building a chip that speaks any protocol

*30 December 2026 · Lucas Rigsby*

> **AI disclosure:** Claude, Anthropic's AI model, wrote much of the Verilog,
> firmware, tests and documents. Design features and architectural decisions are all
> mine. When this page says "we", that is who it means.
>
> While an incredible tool, AI-written code can easily obscure real errors. Checks lean
> on things Claude did not write: sigrok decoders, formal solvers, the foundry rule
> deck, and layout-versus-circuit comparison all judge the result independently.

What does it take to build a chip that can speak a protocol nobody told it about?

That is the question behind the Jane Street Protocol Emulator competition. Chimera is my
answer: a small chip, 1.7 by 0.7 mm, whose only job is to drive pins at the right moment.
UART, SPI, I2C, CAN, JTAG and everything else it speaks are programs that you load into
it, and none of them is built into the silicon.

The project took about a month and 26 numbered layouts. This page explains how the chip
works, how we checked it, and what went wrong on the way.

![The finished layout](figures/layout.png)

*The finished chip. The eight small blocks along the edges hold the programs, the two
big ones on the right are data memory, and everything in between is logic and wire.*

**Contents:**
[Why not just use a microcontroller?](#why-not-just-use-a-microcontroller) ·
[Never count, always look at the clock](#never-count-always-look-at-the-clock) ·
[Four engines, one shared datapath](#four-engines-one-shared-datapath) ·
[How do you know it works?](#how-do-you-know-it-works) ·
[Getting it onto the tile](#getting-it-onto-the-tile) ·
[Isn't this just PIO?](#isnt-this-just-pio) ·
[What comes next?](#what-comes-next)

## Why not just use a microcontroller?

You can, and people do it all the time. You set a pin, wait a bit, and set it again,
which is called bit-banging. It works well until the processor has something else to do:
an interrupt arrives at the wrong moment, an edge moves by a microsecond, and the device
on the other end drops your byte.

The classic fix is to put the protocol in hardware. Most microcontrollers have a UART
block, an SPI block and an I2C block, and each of them does exactly one thing, so if you
need something its designer didn't think of, you are back to setting pins by hand.

Chimera sits between the two. It has four small processors ("engines") that do nothing
but run short pin programs on exact clock cycles. If a protocol is missing, you can
write it yourself, even after the chip is made.

## Never count, always look at the clock

Say you want to send a UART byte at 115,200 baud. Our clock runs at 50 MHz, so one bit
lasts 434.03 clock cycles. The obvious way to time it is to count: set the pin, wait 434
cycles, and set the pin again. The leftover 0.03 of a cycle looks harmless, but you make
the same error in the same direction on every bit, so it keeps adding up.

Chimera programs avoid this by not counting at all. Each engine has a **deadline**, which
is an absolute time on the chip's clock, and a **period** that may include a fraction:

```
bit:
    wait 1 deadline+     ; wait for the deadline, then move it one period on
    out pins, 1          ; next data bit
    jmp x--, bit
```

`wait 1 deadline+` waits until the deadline has passed and then adds 434 + 7/256 to it.
It doesn't matter how long the instructions in between took as long as they fit in the
bit, because the next edge is timed from the clock and not from the previous
instruction.

![Edge error against bit number: with deadlines it stays within about one turn, while counting 434 clks drifts to 556 ns after 1,000 bits](figures/drift.svg)

*Blue: measured in our reference model, relative to the first edge. Orange: calculated.*

You may notice that the blue line isn't perfectly flat. An engine only gets to act every
fourth cycle, as the next section explains, so any single edge can be about 80 ns off.
However, the error doesn't grow, and it is just as small on bit 1,000 as on bit 1.

### What else goes in the hardware?

For everything else we considered building in, the test was whether it would be useful to
many protocols without being specific to any one of them. That rules out a dedicated CAN
block, but it leaves room for these:

- a **CRC unit** with a polynomial you choose, because so many protocols end
  with a checksum;
- **bit stuffing**, adding an extra bit after a long run so the receiver
  doesn't lose count;
- a **wait on a pattern** across several pins;
- **timestamps** on edges, so a program can react late and still know when it happened;
- **FIFOs**, little queues to the host and between engines.

## Four engines, one shared datapath

![Block diagram: four sets of engine state take turns on one datapath, which connects to program memory, data memory, FIFOs and pins; the host reaches everything over SPI](figures/blocks.svg)

I wanted four engines so that four protocols can run at once, and this early requirement
determined many later design choices.

The first full design gave every engine its own datapath, which is the part that does the
actual work of shifting, comparing and adding. Each engine could run one instruction per
clock cycle, so it was fast, but it did not fit. While you would expect to run out of
area, interestingly, we ran out of wire.

A chip is wired in layers, with each layer running mostly in one direction. In this
process, only one of the fine layers runs horizontally, so every signal that needs to go
left or right competes for the same layer, and four datapaths need a great many of them.

| Design | Area after synthesis | What happened |
|---|---|---|
| 4 engines, 4 datapaths | 657,000 µm² | Needs about 96% of all horizontal tracks (estimate): too large |
| 3 engines, 3 datapaths | | About 80% (estimate): marginal, and one engine short |
| 4 engines, 2 shared datapaths | 468,000 µm² | The router never finished |
| **4 engines, 1 shared datapath** | **390,000 µm²** as first built | **Routes** |

*Areas are from Yosys, before layout.*

In the end, all four engines share one datapath. Each engine keeps its own registers and
program, and they take turns in a fixed order: engine 0, 1, 2, 3, then 0 again. Because
the order never changes, nothing one engine does can disturb another's timing.

The cost of this change was speed, since each engine now runs one instruction every 4
cycles instead of every cycle. Our SPI controller with chip select went from 6.25 MHz to
3.125 MHz, and recorded edges are now replayed to within 80 ns, where the first design
managed 20 ns.

Most protocols are slow enough that this makes no difference to them. For the ones that
do need more speed, there is a fast mode, where you turn off two engines and the other two
get a turn every 2 cycles. CAN needs this mode, and with it still runs at its full
1 Mbit/s.

## How do you know it works?

A chip can't be patched after it is manufactured, so checking the design became a project
of its own.

**Reference model.** Before any Verilog existed, we wrote a plain Python program that says
what every register holds on every clock cycle. We then ran the hardware next to it and
compared the two, cycle by cycle, on random programs and on recorded protocol traffic. If
they ever disagree, one of them is wrong, and we have to work out which.

**Referee.** If you write both the UART program and the UART test, and you have
misunderstood UART, the test will still pass. To avoid that, we let
[sigrok](https://sigrok.org), an open-source logic analyzer, be the judge. It looks at the
pins and reports what it sees, for every protocol it has a decoder for.

There are 35 programs, and their tests give 187 passes in normal mode and 187 in fast
mode. Each mode also has one expected failure, which is CAN at 1 Mbit/s with a 90% sample
point, a case that our own specification rules out.

**Freeze it, then add protocols.** Any chip can claim to be general. To test the claim, we
froze the hardware, tagged it `rtl-freeze`, and only then wrote four more protocols:

| Written after the freeze | Instructions | The hard part |
|---|---|---|
| Modbus RTU client | 48 | An industrial bus where silence means something |
| DShot | 27 | Drone motors, with a 4-bit checksum |
| HD44780 | 23 | Character display: a parallel bus that talks back |
| VGA | 55 | A 640×480 picture, where two engines have to agree to within a pixel |

![The picture a monitor model received from the simulated chip: the word Chimera above four logic traces](figures/vga.png)

*One VGA frame as the monitor model received it. The picture is 160×120 pixels from data
memory, each drawn 4×4, and it uses two of the four engines.*

All four were successfully implemented without any change to the hardware.

**Prove the tricky blocks.** For a few small but tricky blocks, we went further than
testing and proved them formally. A formal tool searched for *any* sequence of inputs that
breaks the FIFOs, the turn scheduler or the latch storage, and found that there is none.
When we restructured the engine to make it faster, Yosys also proved that the new version
was equal to the old one at all 2,404 compare points. To check that this proof was able to
fail, we planted a bug, and it was caught.

**Run the real gates.** We also simulate the netlist from the finished layout, running
UART, SPI and I2C at the same time on three engines and decoding all three at the pins.

### Who tests the tests?

With everything passing and the hardware frozen, we finally measured *coverage*, which
tells you how much of the design your tests actually reach. Our random tests and quick
examples missed 8% of the engine's lines. They never let a data stream run off the end of
its buffer, jumped to an address held in a register, or restarted a program while it was
running. Slower replays of recorded traffic touched some of this, but nothing had ever
thrown it together at random.

After the layout was finished, we wrote a new random test aimed at exactly those cases,
and the design passed it. Coverage of lines, branches and conditions is now 100%, apart
from one branch that catches illegal instructions and two lines that are only there to
keep a tool quiet.

However, reaching a line is not the same as checking it. The next step was *mutation
testing*, where you make a copy of the design, break one small thing in it, see if any
test complains, and then repeat that many times.

| | First round | Second round, new bugs |
|---|---|---|
| Bugs planted | 149 | 78 |
| Caught | 128 | 67 |
| Missed, but nobody could ever notice them | 16 | 9 |
| **Missed, and real** | **5** | **2** |

The third row is made of changes with no effect, such as a different starting value for a
register that is always written before it is read. The last row is the useful one. The
first round showed that we barely tested instructions run from data, so we improved the
tests and then planted a new set of bugs, because scoring them on the same ones again would
prove nothing.

The second round caught 67 of the 69 that matter, and it exposed one more important gap:
until then, no random test had loaded one engine's program while another engine was
running. The final tests catch all seven of the real misses. The design itself passed
every new test, so the frozen hardware did not change.

### Unknowns

- Nothing here has run on silicon, or even on an FPGA, so every result comes from
  simulation or proof.
- The gate-level tests use cells with zero delay, which means that our timing rests on
  static analysis.
- The proofs cover three blocks and not the whole chip. The engine is checked by
  simulation against the model.
- The mutation rounds are random samples, so a few gaps in the tests probably remain.
- Coverage leaves out the two slowest replays, and it doesn't say that every
  *combination* of states has been tried.

## Getting it onto the tile

A working design still has to become a layout, with every cell placed and every wire
drawn. Getting the timing and the wiring right took longer than all of the logic design.

### Why were the estimates wrong?

Signals take time to cross a wire, so the tools have to estimate that time before the
wires exist. For one of our builds, the estimate was 21.0 ns per cycle, which looked close
to the 20 ns target, but once the real wires were in place it needed 26.6 ns.

The estimate had left out *coupling*, the way neighboring wires drag on each other when
they switch, and in our layout that turned out to be 55% of the total. We measured a
finished layout and fed the numbers back into the tools. After that, the next estimate
said 20.05 ns and the real answer was 20.01 ns.

### The 48-buffer chain

When a signal arrives too late, the timing tool can add a buffer to push it along faster.
In one place it added 48 of them in a row, between cells that were only a few micrometers
apart. The router then had to fit all of that into a spot of 24 by 39 µm, which it
couldn't do. Of the last 755 routing errors on the whole chip, 754 were in that one spot.

A full routing run took about 14 hours on a laptop, which is more than twice what a GitHub
runner allows, and each new run may lose whatever the last one got right.

Instead, we repaired the layout we had. We cut the chain out, pulled up only the 119 nets
around it, and routed just those again, and in under two hours the error count was down to
zero. A second, smaller repair rerouted nine wires to add four delay cells and one antenna
diode, which bleeds off the charge that builds up on long wires during manufacturing.

### Did it close?

Yes, by a small margin. In the slowest corner, at 1.08 V and 125 °C, the chip needs
19.95 ns of its 20 ns. There are no setup or hold violations, the layout matches the
circuit, and it passes the foundry's rules and Tiny Tapeout's precheck.

The weakest point of this result is that some address pins on the memories switch more
slowly than the cell library was characterized for, so the timing there is extrapolated.

## Isn't this just PIO?

If you have used a Raspberry Pi Pico, all of this may sound familiar. Its PIO state
machines inspired our engines, and if you can read PIO, you can read our programs.

| | RP2040 PIO | Chimera |
|---|---|---|
| Program memory | 32 instructions shared by 4 state machines | 64 for each engine |
| Bit timing | Clock divider and delay cycles | Absolute deadlines with a fractional period |
| CRC and bit stuffing | In software on the processor | In the engine |
| Edge timestamps, waits on several pins | Built from instructions | Instructions |
| Instruction rate | 1 per clk per state machine | 1 per 4 clks, or 2 in fast mode |

PIO runs its instructions much faster, while Chimera does more with each one and needs
less help from the host while a frame is on the wire.

## What comes next?

The layout has passed Tiny Tapeout's checks and the hardware is frozen, so what is left is
to write more protocols. The assembler and the reference model run in a browser
[playground](https://lucas-rigsby.github.io/chimera-hardware-protocol-emulator/playground/), which means you can write one without having the chip.

If you want to try it, [Writing a program](assembler.md) is the place to start. The
[microarchitecture](microarch.md) document describes how the chip is built, and the
[layout log](layout_history.md) covers the earlier layouts, including the ones that didn't work.

Thanks to Jane Street for the competition, to Tiny Tapeout and IHP for making open
chip design possible, and to everyone behind incredible open-source software like Yosys, OpenROAD, LibreLane, KLayout,
cocotb, SymbiYosys and sigrok.
