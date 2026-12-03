## How it works

This is the T6 schedule-gate skeleton of a protocol emulator ASIC. It holds the
10 SRAM macros of the full design: 8 x `RM_IHPSG13_1P_64x16_c2` as 4 banks of
64 x 32-bit instruction memory (two macros per word) and 2 x
`RM_IHPSG13_1P_512x32_c2_bm_bist` as data memory. A byte-wide host port reads
and writes any word, and a march self-test writes an address-unique pattern
and its complement to all 1280 words and reads them back at one word per clock.

Targets: 0-3 = instruction memory banks 0-3 (64 words), 4-5 = data memory 0-1
(512 words).

## How to test

All `uio` pins are inputs and pass through a 2-FF synchronizer. Set `CMD`
(`uio[2:1]`) and the data byte (`ui_in`), raise `STB` (`uio[0]`), then lower
it. Commands:

| CMD | Name | Action |
|-----|------|--------|
| 0 | LOAD | shift `ui_in` into the 56-bit command register |
| 1 | EXEC | run the command: bit 55 write, bits 50:48 target, bits 40:32 address, bits 31:0 data |
| 2 | BSEL | `ui_in[1:0]` picks which byte of the last read word appears on `uo_out` |
| 3 | BIST | start the march test (about 5120 clocks) |

Load 7 bytes most significant first, then EXEC. With `VIEW` (`uio[3]`) high,
`uo_out` shows the status: bit 7 done, bit 6 fail, bit 5 busy, bits 2:0 the
first failing target.

## External hardware

None. Any microcontroller with 12 GPIOs can drive the host port.
