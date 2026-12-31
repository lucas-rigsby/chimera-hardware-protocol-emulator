# Building a chip that speaks any protocol

*30 December 2026 · Lucas Rigsby*

> **AI disclosure:** Claude, Anthropic's AI model, wrote much of the Verilog,
> firmware, tests and documents. I set the goals and made the decisions. 
When this page says "we", that is who it means.
> There is a [whole section](#so-who-actually-built-this) on how that worked.

What does it take to build a chip that can speak a protocol nobody told it about?

That is the question behind the Jane Street Protocol Emulator competition, and
Chimera is my answer: a small chip, 1.7 by 0.7 mm, whose only job is to drive pins
at the right moment. UART, SPI, I2C, CAN, JTAG and everything else it can speak are
programs. None of them is in the silicon. 

It took a month and 26 numbered layouts. This page explains how it works, how we
checked it, and what went wrong on the way.

![The finished layout](figures/layout.png)

*The finished chip. The eight small blocks along the edges hold the programs, the two
big ones on the right are data memory, and everything in between is logic and wire.*

**Contents:**
[Why not just use a microcontroller?](#why-not-just-use-a-microcontroller) ·
[Never count, always look at the clock](#never-count-always-look-at-the-clock) ·
[Four engines, one datapath](#four-engines-one-datapath) ·
[How do you know it works?](#how-do-you-know-it-works) ·
[Getting it onto the tile](#getting-it-onto-the-tile) ·
[Isn't this just PIO?](#isnt-this-just-pio) ·
[So who actually built this?](#so-who-actually-built-this) ·
[What comes next?](#what-comes-next)

## Why not just use a microcontroller?

You can. Set a pin, wait a bit, set it again: this is called bit-banging, and it works
well until the processor has something else to do.

Then an interrupt arrives, an edge moves by a microsecond, and the device on the other
end drops your byte.

The classic fix is to put the protocol in hardware. Most microcontrollers have a UART
block, an SPI block and an I2C block, and each of them does exactly one
thing. If you need something its designer didn't think of, you are back to setting pins
by hand.

Chimera sits between the two. It has four small processors, which we call engines, and
they do nothing but run short pin programs on exact clock cycles. If a protocol is
missing, you write it, even after the chip is made.

## Never count, always look at the clock

If you take one idea from this page, take this one.

Say you want to send a UART byte at 115,200 baud. Our clock runs at 50 MHz, so one bit
lasts 434.03 clock cycles. The obvious way to time it is to count: set the pin, wait
434 cycles, set the pin again.

But what about the 0.03?

It is a tiny error, except that you make it again on every bit, and always in the same
direction. The errors add up.

So Chimera programs don't count. Each engine has a **deadline**, an absolute time on
the chip's clock, and a **period** that may have a fraction:

```
bit:
    wait 1 deadline+     ; wait for the deadline, then move it one period on
    out pins, 1          ; next data bit
    jmp x--, bit
```

`wait 1 deadline+` waits until the deadline has passed, then adds 434 + 7/256 to it. It
doesn't matter how long the instructions in between took, as long as they fit in the
bit. The next edge stays where it was always going to be.

![Edge error against bit number: with deadlines it stays within about one turn, while counting 434 clks drifts to 556 ns after 1,000 bits](figures/drift.svg)

*Blue: measured in our reference model, relative to the first edge. Orange: calculated.*

Notice that the blue line isn't perfectly flat. An engine only gets to act every
fourth cycle, as the next section explains, so an edge can be about 80 ns off.
What matters is that it is just as close on bit 1,000 as on bit 1.

### What else goes in the hardware?

Everything else had to pass one test: useful to many protocols, specific to none.

That rules out a CAN block. It does not rule out these:

- a **CRC unit** with a polynomial you choose, because so many protocols end
  with a checksum;
- **bit stuffing**, the trick of adding an extra bit after a long run so the receiver
  doesn't lose count;
- a **wait on a pattern** across several pins;
- **timestamps** on edges, so a program can react late and still know when it happened;
- **FIFOs**, little queues to the host and between engines.

## Four engines, one datapath

![Block diagram: four sets of engine state take turns on one datapath, which connects to program memory, data memory, FIFOs and pins; the host reaches everything over SPI](figures/blocks.svg)

I wanted four engines, so that four protocols can run at once. That requirement was
fixed from the start, and it shaped everything else.

Our first full design gave every engine its own datapath, the part that does the
actual work of shifting, comparing and adding. Each engine ran one instruction per
clock cycle. It was fast, but it did not fit.

The surprise was *why*. You would expect to run out of area. We ran out of wire.

A chip is wired in layers, with each layer running mostly in one direction. In this
process, only one of the fine layers runs horizontally. So every signal that needs to go
left or right competes for the same layer, and four datapaths need a great many of them.

| Design | Area after synthesis | What happened |
|---|---|---|
| 4 engines, 4 datapaths | 657,000 µm² | Needs about 96% of all horizontal tracks (estimate): too large |
| 3 engines, 3 datapaths | | About 80% (estimate): marginal, and one engine short |
| 4 engines, 2 shared datapaths | 468,000 µm² | The router never finished |
| **4 engines, 1 shared datapath** | **390,000 µm²** as first built | **It routes** |

*Areas are from Yosys, before layout. The first two rows were set up slightly
differently from the others, so compare them roughly.*

So the four engines share one datapath. Each keeps its own registers and program, and they
take turns: engine 0, 1, 2, 3, then 0 again. The order never changes, so what one
engine does can never disturb another's timing. That property is worth a lot when your
whole job is timing.

### What did that cost?

Speed. Each engine now runs one instruction every 4 cycles instead of every cycle.

Our SPI controller with chip select went from 6.25 MHz to 3.125 MHz. Recorded edges
are now replayed to within 80 ns, where the first design managed 20.

Most protocols never notice, because most protocols are slow. For those that do
notice, there is a fast mode: park two engines, and the other two get a turn every 2
cycles. CAN needs it, and with it still runs at its full 1 Mbit/s.

## How do you know it works?

Software can be fixed after it ships. A chip can't: a bug found after manufacturing
stays in every copy.

So checking the design was a project of its own.

**Write the answer down first.** Before any Verilog existed, we wrote a *reference
model*: a plain Python program that says what every register holds on every clock cycle.
Then we ran the hardware next to it and compared the two, cycle by cycle, on random
programs and on recorded protocol traffic. If they ever disagree, one of them is wrong.

Once, it was the model. A stalled instruction was undoing a timestamp. The instruction
set document settled the argument, and the model was fixed.

**Get a referee.** Here is a trap: if you write both the UART program and the UART
test, and you have misunderstood UART, the test passes. So the judge is
[sigrok](https://sigrok.org), an open-source logic analyzer that we didn't write. It
looks at the pins and says what it sees, for every protocol it has a decoder for.

There are 33 programs. Their tests give 179 passes in normal mode and 180 in fast mode.
There is also one expected failure in each: CAN at 1 Mbit/s with a 90% sample point,
which our own specification rules out.

**Freeze it, then add protocols.** Any chip can claim to be general. To test the claim,
we froze the hardware, tagged it `rtl-freeze`, and only then wrote three more
protocols:

| Written after the freeze | Instructions | The hard part |
|---|---|---|
| Modbus RTU client | 48 | An industrial bus where silence means something |
| DShot | 27 | Drone motors, with a 4-bit checksum |
| HD44780 | 23 | The classic character display: a parallel bus that talks back |

Hardware changes needed: none.

**Prove the tricky blocks.** For small, tricky blocks we didn't test, we proved. A formal
tool searched for *any* sequence of inputs that breaks the FIFOs, the turn scheduler or
the latch storage, and there is none. When we restructured the engine to make it
faster, Yosys proved the new version equal to the old at all 2,404 compare points. We
also planted a bug, to check that the proof could fail. It did.

**Run the real gates.** The netlist from the finished layout runs UART, SPI and I2C at
the same time on three engines, and we decode all three at the pins.

### But who tests the tests?

With everything passing and the hardware frozen, we finally measured *coverage*: which
lines of the design do our tests actually reach? Our random tests and quick examples
missed 8% of the engine's lines. They never let a data stream run off the end of its
buffer. They never jumped to an address held in a register. The host never restarted a
program while it was running.

Slower replays of recorded traffic touched some of this, but nothing had ever thrown it
together at random. And the layout was already finished.

So we wrote a new random test aimed at exactly those cases, and ran it.

It passed. Coverage of lines, branches and conditions in the design is now 100%, except
for one arm that catches illegal instructions and two lines that only keep a tool quiet.

But reaching a line is not the same as checking it. So next came *mutation testing*:
make a copy of the design, break one small thing in it, and see if any test complains.
Then do it again, many times.

| | First round | Second round, new bugs |
|---|---|---|
| Bugs planted | 149 | 78 |
| Caught | 128 | 67 |
| Missed, but nobody could ever notice them | 16 | 9 |
| **Missed, and real** | **5** | **2** |

The third row is made of changes with no effect, such as a different starting value
for a register that is always written before it is read. We went through those by hand.

The last row is the useful one. The first round showed that we barely tested
instructions run from data. We fixed the tests, then planted bugs they had never seen,
because scoring them on the same ones again would prove nothing. The second round
caught 67 of the 69 that matter, and exposed one more gap we cared about: no random
test had loaded one engine's program while another engine was running.

The tests now catch all seven. The design itself passed every new test, so the frozen
hardware did not change.

### What we can't tell you

- Nothing here has run on silicon, or even on an FPGA. Every result is simulation or
  proof.
- The gate-level tests use cells with zero delay. Our timing rests on static analysis.
- The proofs cover three blocks, not the whole chip. The engine is checked by
  simulation against the model.
- The mutation rounds are random samples, so a few gaps in the tests probably remain.
- Coverage leaves out the two slowest replays, and it doesn't say that every
  *combination* of states has been tried.

## Getting it onto the tile

A working design still has to become a layout: every cell placed, every wire drawn.
Timing and wiring took longer than all of the logic design.

### Why were the estimates wrong?

Signals take time to cross a wire, so the tools estimate how long before the wires
exist. One of our builds looked like it needed 21.0 ns per cycle, close to the
20 ns target.

With real wires, it needed 26.6 ns.

The estimate had left out *coupling*, the way neighboring wires drag on each other when
they switch. In our layout, that was 55% of the total. We measured a finished layout and
fed the numbers back in. The next estimate said 20.05 ns, and the real answer was 20.01.

### The 48-buffer chain

When a signal arrives too late, the timing tool can add a buffer to push it along
faster. Here it added 48 of them, in a row, between cells a few micrometers apart.

The router then had to fit all of that into a spot of 24 by 39 µm. It couldn't. Of the
last 755 routing errors on the whole chip, 754 were in that one spot.

A full routing run took about 14 hours, which is also more than twice what a GitHub
runner will give you, so all of this happened on a laptop. And each new run may lose
whatever the last one got right.

So we stopped rerunning and repaired the layout instead. We cut the chain out of the finished
layout, pulled up only the 119 nets around it, and routed just those again. Under two
hours later, the error count was zero.

A second, smaller repair rerouted nine wires to add four delay cells and one antenna
diode, which bleeds off the charge that builds up on long wires during manufacturing.

### Did it close?

Yes, by a small margin.

In the slowest corner, at 1.08 V and 125 °C, the chip needs 19.95 ns of its 20 ns. There
are no setup or hold violations, the layout matches the circuit, and it passes the
foundry's rules and Tiny Tapeout's precheck.

One caveat: some address pins on the memories switch more slowly than the cell
library was characterized for, so the timing there is extrapolated. That is the weakest
point of the timing result.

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

PIO is much faster per instruction. Chimera does more with each one, and needs the host
less while a frame is on the wire.

## So who actually built this?

Claude did much of the work, in Claude Code: most of the Verilog, the firmware, the
models, the tests and the documents. It also ran the layout tools and traced their
failures.

I chose what to build and made the decisions that shape the chip. Keeping four engines
was mine. So was accepting lower speed to keep them, and every change to the
specification.

The project had rules to keep it that way. The AI could not change the specification or
drop a feature to make a problem go away. It had to come back with measured options and
ask.

AI-written code has a particular way of being wrong: it looks right. So the checks lean
on things the AI did not write. sigrok's decoders, formal solvers, the foundry's rule
deck and layout-versus-circuit comparison all judge the result independently.

## What comes next?

The layout has passed Tiny Tapeout's checks, and the hardware is frozen. What is left is
more protocols. The assembler and the reference model run in a browser
[playground](../site/playground), so you can write one without the chip.

[Writing a program](assembler.md) is where to start. For how it is built, there is the
[microarchitecture](microarch.md), and for every layout that didn't work, there is the
[log](layout_history.md).

Thanks to Jane Street for the competition, to Tiny Tapeout and IHP for making open
chip design possible, and to everyone behind Yosys, OpenROAD, LibreLane, KLayout,
cocotb, SymbiYosys and sigrok.
