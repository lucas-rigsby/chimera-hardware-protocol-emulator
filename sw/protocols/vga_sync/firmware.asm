; VGA 640x480 at 60 Hz, sync half: HSYNC and VSYNC. Runs beside vga_pixels on a second engine.
; Written after the rtl-freeze tag (R34).
;
; Pins (push-pull, both active low): HSYNC = GPIO8, VSYNC = GPIO9. SET window base 8, count 2.
; PERIOD = one line: 1600 clks = 800 pixel clocks of 25 MHz. The standard's clock is
;          25.175 MHz, so the picture runs 0.7 % slow: 31.25 kHz lines, 59.52 Hz frames.
; CLKDIV = 4, so the delays are the same in normal and fast mode.
; No host words: enable it in the same CTRL write as vga_pixels and it runs forever.
;
; A frame is 525 lines. VSYNC is low for the first 2, and falls together with HSYNC.
; HSYNC is low for 96 pixel clocks = 192 clks = 48 slots.
.assume period=1600, clkdiv=4
.timing line, line, 1600, 1600
.timing sync, back, 192, 192
    set pins, 3                 ; both idle high
    set y, 16
    irq set 0                   ; vga_pixels counts from here
    mov deadline, y             ; first line: 17 clks from here
.wrap_target
    set y, 1
vline:
    wait 1 deadline+
    set pins, 0 [31]            ; HSYNC and VSYNC low
    nop [15]
    set pins, 1                 ; HSYNC high
    jmp y--, vline
    set x, 522                  ; the other 523 lines
line:
    wait 1 deadline+
sync:
    set pins, 2 [31]            ; HSYNC low, VSYNC high
    nop [15]
back:
    set pins, 3
    jmp x--, line
.wrap
