# PS/2 (R30, R31): ISA gaps found while writing the firmware

Both protocols fit: `ps2_device` uses 64/64 instructions and `ps2_host` 49/64.
PS/2 runs at 10–16.7 kHz, so cycles per bit are never the problem (each bit is
3000–5000 clks). Every gap below is about instruction count or missing
constants.

## 1. IN/OUT of more than 8 bits is illegal while the CRC is enabled (R13/R7)

Parity uses the CRC unit (W=1, LSB, POLY=1, source IN). Because of that, every
`in` in the program is limited to 8 bits, including `in null` and `in x`,
which never carry protocol data. Costs:
- Right-aligning a 9-bit or 12-bit received frame takes `in null, 8` ×3
  instead of one `in null, 23` (+2 instructions, in both programs).
- Building the transmit word (data, parity, ones) takes `in x, 8` ×3 instead
  of one `in x, 24` (+2 instructions, in both programs).

The device is at exactly 64 instructions, so these 4 are what stand between it
and a free slot.
**Suggestion:** feed the CRC only from `in pins` / `out pins|pindirs` (the
instructions that carry line bits), or add a CRCCFG bit to exclude
`null`/`x`/`y` sources. Then the n ≤ 8 limit would apply only to those.

## 2. One CRC source per engine

The device needs parity on transmit and on receive, but CRCCFG.SOURCE selects
IN or OUT, not both. Workaround: transmit parity is computed ahead of time by
feeding the byte through `in y, 8` (source IN), and the parity bit is then
built into the OSR frame. Cost: 1 instruction plus the frame build above.
**Suggestion:** SOURCE = 3 (both IN and OUT) instead of reserved. A program
that uses only one direction at a time would get the same rule.

## 3. Only one long constant (PERIOD) for deadlines

`set` has an 8-bit immediate, so any delay longer than 255 clks must come from
PERIOD. The pattern is `mov deadline, null` then `wait 1 deadline+`, which
releases at once and arms D = now + PERIOD. Each program gets one such
constant:
- The device uses PERIOD as its quarter-bit tick.
- The host uses PERIOD for the 120 µs inhibit. So the host has **no timeout on
  a device frame that stops halfway**. Its `wait pin` calls would need a second
  constant (about 150 µs per edge). A truncated frame stays pending until the
  next frame's edges complete it, and that frame then gets reported as a
  framing or parity error.

**Suggestion:** a second PERIOD-like register (e.g. TIMEOUT_PERIOD for `wait
..., timeout`), or `out deadline` with a 16-bit immediate.

## 4. JMP PIN only tests for 1

The device checks for host inhibit after every clock release with
`jmp pin, ok` / `jmp abort` (2 instructions, ×1 in the loop). A `!pin`
condition (cond 12 is reserved) would make it one, and would also shorten the
idle-bus check.

## 5. No subroutine call

The CLK low/high pulse (`wait deadline+ side 1`, `wait deadline+`,
`wait deadline+ side 0`) appears 5 times in the device program: TX loop, TX
clock 11, RX loop, RX clock 10 and clock 11. A call/return using one link
register would save about 8 instructions. A related design note: the device
fits only because its TX loop covers 10 clocks with a single OSR frame word.

## 6. Spec note: input synchronizer resets to 0 (R10)

At enable, the synchronizer flops read 0, so for 2 clks an open-drain bus that
idles high looks low. The host program's idle loop then sees "CLK low" and
starts receiving one edge early. Every later frame was misaligned until the
fix, a one-time `wait 1 pin 1` before the idle loop. Any open-drain protocol
(I2C target, 1-Wire, PS/2) needs the same guard.
**Suggestion:** make R10 say that the synchronizer resets to 0, or reset it to
the pad's level (1 for uio with pull-ups), and mention this in the contributor
guide.

## Test-harness note (not an ISA gap)

sigrok's `ps2` decoder in libsigrokdecode 0.5.3 emits a frame only on the
12th CLK falling edge, and throws that edge away. `test_ps2.py` decodes each
clock burst on its own with one synthetic flush pulse appended. See its
docstring.
