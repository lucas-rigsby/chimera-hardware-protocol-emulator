# Gaps found writing the sensor and bus protocols

Firmware: `onewire_controller` (31 instructions), `wiegand_tx` (30),
`microwire_controller` (18), `sent_tx` (44), `sdi12_sensor` (61). Tests:
`test_sensors.py`. All five work; nothing here blocks a protocol. These are
the places where the ISA made the firmware longer, slower or odder than it
should be.

## G1. The CRC unit feeds on every IN (or OUT), and limits them to 8 bits

CRCCFG.SOURCE is a host register, so firmware cannot pause the CRC. While it is
on, every IN (or OUT) feeds it, including `in null` and `out null`, and n > 8
is an R7 case. Three protocols paid for this:

- **1-Wire.** A Read ROM check must cover only the 64 ROM bits, but the engine
  also samples the 0x33 it writes, and the presence bit. The firmware needs a
  host op ("push CRCVAL, then clear it") between the command and the ROM, which
  costs a host round trip on the wire timeline.
- **Wiegand.** Two parity bits over 12 data bits each take `out null, 6` twice
  per half, where one `out null, 12` would do.
- **SDI-12.** Right-aligning a received 9-bit character takes
  `in null, 8; in null, 8; in null, 7`, where `in null, 23` would do. And
  because the source is IN for the receive parity check, the transmit parity
  has to be computed by shifting the character through IN (`in osr, 7`) before
  sending it.

Cheapest fix: `null` as the IN source or OUT destination does not feed the
CRC, and has no 8-bit limit. Better: a firmware-settable CRC enable, for
example a spare `set stuff` bit, so a program can open and close a CRC window.

## G2. No input inversion

SDI-12 is a UART with inverted logic. The engine cannot invert what `in pins`
reads, so the RX FIFO word holds the inverted wire bits (the host undoes it),
and the firmware compares a received character against an inverted constant
(`'!'` is 0xDE on the wire, parity included). An input-invert per GPIO, or an
`in ~pins` form, would remove this. Output inversion is free: `mov osr, ~osr`
before shifting out.

## G3. Three working registers are tight for pulse-width protocols

SENT encodes each nibble as a pulse of 12 + v ticks. X counts the ticks of the
current nibble, Y holds the CRC seed, and OSR holds the frame, which leaves no
register for a nibble loop counter. The firmware unrolls the eight nibbles
(4 instructions each, 44 in all). A 12-nibble frame, or one with a slow-channel
message, would not fit. A down-counter loaded from an OUT field, or a fourth
scratch register, would fix it.

## G4. The R13 MSB rule is the direct CRC form: J2716 seeds change

SAE J2716 specifies its CRC-4 in table (augmented) form: seed 0101, the data
nibbles, then one zero nibble. The R13 MSB rule is the direct form, which needs
no augmentation: it gives the same result with seed 0011 (the table entry for
0101), and no zero nibble. This is correct, not a gap, but anyone porting a
standard's CRC from table code should know about it. The first version of
`sent_tx` used seed 0101 and an augmenting nibble, and failed against the
J2716 table CRC in `SentReceiver`. Suggest adding a note to R13 in the spec.

## G5. Output-only pins reset low

GPIO8-13 (uo_out) are always driven, from out_q, which resets to 0. An
active-low protocol on those pins shows a short pulse on both lines before the
first `set pins` (the Wiegand decoder reads it as "invalid"). `wiegand_tx` uses
open-collector uio pins (GPIO0-1) instead, which is also how real readers drive
D0 and D1. A reset value for out_q, or a host-written initial pin state, would
allow active-low outputs on uo_out.

## G6. A long wait with a timeout needs a constant wider than 8 bits

SDI-12 break detection wanted `wait 0 pin 0, timeout` with D = now + 10 ms
(500 000 clks). `set` takes 8 bits, so the constant would take a host config
word or several instructions to build in ISR. `sdi12_sensor` instead sets
PERIOD to half a bit and samples the line 24 times (a low glitch shorter than
half a bit between samples would be missed; a real character can't contain
one). The same issue would hit any protocol that needs a wide timeout, such as
the 1-Wire 480 us reset (which uses CLKDIV 50 and delay loops instead).

## G7. Microwire status check has no timeout

`microwire_controller` waits for DO = 1 with a plain `wait 1 pin`. If the
device never becomes ready, the engine hangs until the host restarts it. A
timeout needs D set to a wide constant (G6). Not fixed here.

## G8. Half-duplex UART: easy to re-arm in the wrong place

SDI-12 sends and receives on one wire, so the sensor must know where the
datalogger's character ends. Two bugs, both found by the tests, came from
reacting at the parity-bit sample instead of at the stop bit: re-arming
`wait 1 pin` (start edge) during a high parity bit, and driving marking over the
rest of the datalogger's parity bit. Both fixes cost one `wait 0 pin`. This is
not an ISA gap. Any half-duplex firmware should wait for the stop level before
it acts.

## Scope notes (not ISA gaps)

- **SDI-12** firmware handles one command per break. It doesn't do the rule
  that a datalogger may address the same sensor again within 87 ms without a
  break. It doesn't filter addresses: the host sees every command character
  and answers. If the host answers with a 0 word, the sensor stays silent,
  which is what a sensor does for another address. The host must answer within
  about 8 ms, before the marking period ends.
- **Simulation time.** The ISS runs about 40 000 clks/s. Wiegand (28 ms) takes
  about 35 s, and SDI-12 (75 ms at 1200 baud) about 90 s. Both use the real
  protocol timing; neither is scaled down.
- **1-Wire** is standard speed only. Overdrive would need 1 us low pulses, so
  CLKDIV 50 would have to become about 12.5, and the delay loops longer.
