# Building Chimera

*Draft, 2026-12-30.*

## 1. The problem

A microcontroller can speak almost any protocol by setting pins from code, until
something else needs the processor. An interrupt arrives, an edge moves by a
microsecond, and the device at the other end drops the byte. Fixed peripherals
solve this by building each protocol into silicon, which means the chip knows
only what its designer thought of.

Chimera sits between the two. It is a chip whose only job is to run small pin
programs on exact clock cycles. UART is a program. So are SPI, I2C, CAN, JTAG
and 1-Wire. If a protocol is missing, you write it after the chip is made.

## 2. The central idea: deadlines, not delays

The usual way to time a bit is to count instructions: do some work, then wait a
fixed number of cycles. The waits add up, and so do their errors.

At 115,200 baud and 50 MHz a bit lasts 434.03 clks. Round to 434 and the error
grows with every bit. Chimera gives each engine an absolute deadline and a period
with a fraction:

```
bit:
    wait 1 deadline+     ; release at the deadline, then move it one period on
    out pins, 1          ; next data bit
    jmp x--, bit
```

`wait 1 deadline+` releases on one exact cycle and then adds 434 + 7/256 to the
deadline. However long the instructions between two waits take, the next edge does
not move, provided they fit in the bit. The error never accumulates.

Every other hardware feature had to pass the same test: useful to many protocols,
specific to none. That left a CRC unit with a configurable polynomial, a bit
stuffing unit, a wait on a pattern across several pins, edge timestamps, and FIFOs
between engines.

## 3. Four engines on one datapath

We wanted four engines, so that four protocols can run at once. The first
full design gave each engine its own datapath and one instruction per clk. It did
not fit. The process has a single fine layer for horizontal signal wires, and
even a two-engine version needed more of it than the router would allow.

| Design | Synthesized area | Outcome |
|---|---|---|
| 4 engines, 4 datapaths | 657,000 µm² | Too large; needs about 96 % of all horizontal tracks (estimate) |
| 3 engines, 3 datapaths | | About 80 % (estimate): marginal |
| 4 engines, 2 shared datapaths | 468,000 µm² | Routing did not converge |
| **4 engines, 1 shared datapath** | **390,000 µm²** as first built | **Routes** |

*Areas are from Yosys before layout. The first two rows differ slightly in setup
from the last, so compare them roughly.*

The final design keeps four engines and gives up speed. One datapath serves the
engines in turn, so each runs one instruction every 4 clks. The turn order is
fixed, so an engine's timing never depends on what the others do.

That cost real rates: an SPI controller with chip select went from 6.25 MHz to
3.125 MHz. Most protocols do not notice. For those that do, a fast mode parks two
engines and gives the other two a turn every 2 clks. CAN uses it and keeps its
full 1 Mbit/s.

The change also made record and replay coarser: edges land within 80 ns, or 40 ns
in fast mode, where the first design managed 20 ns. Nothing drifts in either.

## 4. How we know it works

**A model that is the contract.** Before any Verilog we wrote a reference model
that says what every register holds on every clk. The hardware is run beside it
and compared on each cycle, on directed tests, random programs and recorded
traffic from the protocol tests. All 17 parts pass in normal mode, 16 of 16 in
fast mode.

**A referee we did not write.** If the same person writes a protocol program and
its test, both can share one misunderstanding. So sigrok, an independent
open-source logic analyzer, decodes the pins wherever it has a decoder for the
protocol. There are 33 programs. Their tests give 179 passes in normal mode and 180
in fast mode, with one expected failure in each: CAN at 1 Mbit/s with a 90 % sample point, which the
specification excludes.

**New protocols on frozen hardware.** A chip that claims to be general should
handle protocols its designers did not plan for. So we froze the hardware, tagged it
`rtl-freeze`, and only then wrote three more programs: a Modbus RTU client on RS-485,
a DShot motor output, and a driver for the HD44780 character display, which has a
parallel two-way bus. They took 48, 27 and 23 instructions, and no hardware change.
Modbus sends and checks its CRC-16 in the engine, and the CRC unit also computes
DShot's checksum.

**Proofs where tests are weak.** The FIFOs, the turn scheduler and the latch
storage are proved with SymbiYosys. When we restructured the engine to make it
faster, Yosys proved the new version equivalent to the old one at 2,404 of 2,404
compare points, and a planted bug made that proof fail, as it should.

**The real gates.** Tests on the netlist from the finished layout run UART, SPI
and I2C at the same time on three engines and decode all three at the pins.

**Bugs this found:**

- The model itself was wrong once: a stalled cycle undid a timestamp. The
  comparison caught it, and the instruction set document settled who was right.
- Clock tree synthesis left one clock gate with no clock. The word behind it could
  never have been written, and no tool raised an error until hours later.

### What is not shown

- Nothing has run on silicon or on an FPGA. All results are simulation or proof.
- Gate-level simulation uses zero-delay cells. Timing rests on static analysis.
- The proofs cover three blocks, not the whole chip. The engine is checked by
  simulation against the model.
- We have not measured coverage or run systematic mutation tests. Each protocol
  program was broken on purpose once, to check that its test noticed.

## 5. Getting it onto the tile

The chip shares its tile with ten SRAM macros. Timing and wiring took longer than
all the logic design.

**The estimates lied.** One build that looked like 21.0 ns before routing came
out at 26.6 ns with real wires. The tool's wire model left out coupling between
neighboring wires, which was 55 % of the total. We fitted new values to a
finished layout. The next estimate was 20.05 ns, and the real result 20.01 ns.

**The tool built a 48-buffer chain.** Timing repair can insert buffers in a long
row between cells a few micrometers apart. One such chain crowded a spot of
24 × 39 µm so badly that 754 of the last 755 routing errors sat there.

**Repair beats repetition.** A full routing run takes about 14 hours and may lose
what the last one got right. So we cut the chain out of the routed layout, removed
only the wires of 119 nets around it, and routed those again. Errors went from
2,549 to zero in under two hours. A second repair of nine wires added four delay
cells and an antenna diode, which cleared the last hold and antenna violations.

**The result.** With extracted wires, the slowest corner (1.08 V, 125 °C) needs
19.95 ns, just inside the 20 ns target. The layout has no setup or hold
violations, matches the circuit exactly, and passes the foundry's rules. The
margins are thin, and some SRAM address pins switch more slowly than the library
was characterized for, so timing there is extrapolated.

## 6. Compared with the Raspberry Pi's PIO

PIO state machines inspired the engines, and anyone who knows PIO can read our
programs. The main differences:

| | RP2040 PIO | Chimera |
|---|---|---|
| Program memory | 32 instructions shared by 4 state machines | 64 for each engine |
| Bit timing | Clock divider and delay cycles | Absolute deadlines with a fractional period |
| CRC and bit stuffing | In software on the processor | In the engine |
| Edge timestamps, waits on several pins | Built from instructions | Instructions |
| Instruction rate | 1 per clk per state machine | 1 per 4 clks, or 2 in fast mode |

PIO is much faster per instruction. Chimera does more per instruction and needs
the host less while a frame is on the wire.

## 7. How we used AI

Claude, Anthropic's AI model, did much of the work in Claude Code under a human
designer's direction. It wrote most of the Verilog, firmware, models, tests and
documents, ran the layout tools and traced their failures.

The human chose the goals and made the decisions that shape the chip. The
four-engine requirement, the choice of a shared datapath at lower rates, and
every change to the specification were theirs. Rules in the project kept it that
way: the AI could not change the specification or drop a feature without
approval, and had to bring measured options instead.

AI-written code can be wrong in ways that look right. That is why the
checks above lean on things the AI did not write: sigrok's decoders, formal
solvers, the foundry's rule deck, and layout-versus-circuit comparison.
