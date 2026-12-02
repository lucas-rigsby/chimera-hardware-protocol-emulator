# Gaps found writing the lighting and show protocols

Firmware: `ws2812_tx` (13 instructions), `dmx512_tx` (28), `dali_tx` (21).
Tests: `test_lighting.py`. None of these needed more than the bank, and none
missed a timing limit. The notes below are about cost and awkwardness, plus
sigrok decoder and tooling problems that a contributor will run into.

## ISA

### L1. A timed edge costs two instructions, and lands 1 clk after D

Side-set is applied when an instruction *issues*, including the slots where it
then stalls (isa.md §3.5). So `wait 1 deadline+ side 0` drives the pin at the
start of the wait, not when D is reached. Every deadline-timed edge is
therefore a pair:

```
wait 1 deadline+
set pins, 0          ; edge at D + 1
```

That is fine for DMX and DALI (all edges share the same +1 offset), but it
costs one instruction per edge kind, and loops that put a `jmp x--` between the
wait and the `set` add one more clk on that edge only (the DMX break is
44 periods + 1 clk for this reason).
**Would help:** a side-set that is applied on *completion* for `wait deadline`
/ `wait deadline+` (e.g. an EXECCTRL bit, or a `wait ... side-on-release` flag).
Then a bit cell is one instruction.

### L2. No way to read D, so a host stall forces a re-arm

`deadline` is a MOV/OUT destination but not a MOV source. If a `pull` stalls
because the host is late, D falls into the past, and every following
`wait deadline+` completes at once: the next bits come out short. `dmx512_tx`
avoids this by re-arming D after the `pull ifempty` of every slot:

```
pull ifempty
set x, 2
mov deadline, x      ; D = now + 2: the wait two instructions later lands on D
set x, 7
wait 1 deadline+
```

That is 3 extra instructions, a scratch register, a hand-counted "+2", and
6 clks (120 ns) of mark between slots that the protocol does not need
(legal for DMX, which allows 0–1 s). The same `set x, 2; mov deadline, x`
prologue opens every frame in `dmx512_tx`, `dali_tx` and `uart_tx`.
**Would help:** `wait 1 deadline+` with a "resync" option that sets
D := max(D, CYCLE) before adding PERIOD, or `mov deadline, now+k` as an
immediate form.

### L3. No minimum-interval check across a variable-length packet

E1.11 asks for at least 1204 us from break to break. A packet of fewer than 24
slots is shorter than that, so the transmitter must pad the mark before the
next break by (1204 us - packet time). With no subtract, no compare against
`time`, and only one deadline, the firmware cannot do this. The firmware header
says "send N >= 24 slots"; the host pads with zero slots.
**Would help:** a second deadline (D2) that is set at the break and waited on
before the next one, or a `jmp` condition "deadline reached" (non-blocking
test of D) so a loop can pad until a saved D.

### L4. Wasted FIFO width for 24-bit pixels

A WS2812 pixel is 24 bits. With autopull at a threshold of 24, the low 8 bits
of every TX word are thrown away: 25 % of the FIFO depth and host bandwidth.
The OSR cannot carry the 8 leftover bits into the next pixel (autopull
replaces the OSR, it does not refill it). With a 4-word FIFO the host has only
4 pixels (120 us) of slack before the line idles long enough (50 us) to latch.
**Would help:** an autopull mode that shifts the new word in behind the
remaining bits (a 64-bit OSR window), or DMEM pull (R36) for frame buffers;
the latter exists, and is the right answer for long strips.

### L5. Delays are 0-31, so a long low time needs a second instruction

`ws2812_tx` times bits with side-set and delays at CLKDIV 1, which is the
cleanest way to get 20 ns resolution (T0H 20 clks, T1H 40, T0L 43, T1L 23).
It fits only because every segment is <= 32 clks. A slower LED family
(e.g. the 400 kHz WS2811 mode: T0H 0.5 us, T0L 2.0 us = 100 clks) needs either
a CLKDIV > 1 (and coarser edges) or deadlines and the two-instruction cost of
L1.

### L6. Idle-high outputs start low

The output flops reset to 0, so an idle-high line (DMX mark, DALI idle, UART)
is low from reset until the firmware's first `set pins, 1`. On DALI a low bus
means "active" (and > 500 ms low is a system failure); the first test run of
`dali_tx` left the line low until the first frame, and only the timing check
caught it. Even with the fix there is a 1-clk low pulse after enable, which
sigrok's `dali` decoder reads as an edge (the test decodes from the first
high clk).
**Would help:** a per-pin output reset value, or letting the host preset OUT
(and OE) before the engine is enabled.

## sigrok decoders (libsigrokdecode 0.5.3)

- **dmx512 only looks for a new break after slot 512.** After a shorter
  packet, the next break is read as a slot whose stop bits are invalid, and the
  `bit == 10` branch then overwrites the `FIND BREAK` state with `MARK IFT`, so
  every later packet is garbage. The test cuts the capture in the mark before
  each break and decodes each packet alone.
- **rgb_led_ws281x decides a bit by duty cycle > 50 % (and the last bit by
  T_high >= 625 ns).** It never checks the datasheet's +-150 ns windows, so a
  badly timed stream decodes fine. `test_ws2812_teeth` shows this: a 640 ns
  T1H decodes as a 1, and only the test's own timing check fails it.
- **dali** derives the half bit from 0.8333 ms. It accepts any polarity
  mistake that is consistent, so the test also checks frame starts and run
  lengths itself.

## Tooling

- **The ISS runs about 30 000 clk/s.** One DALI bit is 41 667 clks, so a frame
  with its settling time costs about 25 s of simulation, and `test_lighting.py`
  takes about 2 min 15 s, 90 % of it the two DALI tests. A fast-forward in the bench
  (skip clks while every engine is stalled on `wait deadline` and no peer or
  host event is due) would make 1200-baud protocols cheap to test. It needs a
  change in `sw/iss` or `sw/proto`, which this session could not make.
