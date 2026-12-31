# Industrial family: findings (Modbus RTU, DShot, HD44780)

Written after the `rtl-freeze` tag, so nothing here can change the RTL. These are
the limits a user of the firmware should know.

- **One CRC source at a time.** `CRCCFG.SOURCE` is IN or OUT, and firmware cannot
  change it. Modbus needs the CRC in both directions. It works because every OUT is
  fed, whatever its destination: a received byte goes through `mov osr, isr` and
  `out null, 8`.
- **Parity and CRC compete.** The UART corpus uses the CRC unit for parity, and Modbus
  needs it for CRC-16. So the client uses 8N2, which the Modbus serial-line standard
  allows when parity is off, and not the default 8E1.
- **`set` stops at 65535.** Modbus's 1750 us silence is 87 500 clks, so the host sends
  it as a word with each request.
- **Not checked in Modbus:** a gap of more than 1.5 characters inside a reply, and the
  stop bits. Both would normally show up as a CRC error.
- **DShot1200 needs fast mode.** An eighth of a bit is 5.2 clks, and each eighth takes
  up to two turns. DShot600 (10.4 clks) fits normal mode.
- **HD44780 runs at CLKDIV = 4,** so its delays are the same in both modes. The host
  splits each byte into nibbles. Reading display memory back is not implemented.
