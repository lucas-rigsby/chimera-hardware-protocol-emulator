; WS2812 / WS2812B (NeoPixel) transmitter, 800 kHz class, on GPIO8 (uo_out[2]).
;
; Pins:   DIN = side-set pin 0 (SIDE_BASE = 8). Line idles low.
; Shift:  out_right = False (MSB first), autopull, pull_thresh = 24.
; CLKDIV: 1.0 (a slot every clk at 50 MHz). PERIOD = reset length in clks
;         (15000 = 300 us: meets WS2812B-V5's > 280 us and the older > 50 us).
;
; Host words, per frame:
;   1. N = number of LEDs (0 sends only a reset);
;   2. N words of color, each 0xGGRRBB00 (GRB order, as the LED shifts it in;
;      bits 7:0 are ignored).
; The host must keep the TX FIFO fed inside a frame: if it runs dry, the line
; stays low, and after 50 us the LEDs latch early.
;
; Bit cell = 32 slots = 64 clks = 1.28 us (781 kHz):
;   0: high 20 clks (T0H 0.40 us), low 44 clks (T0L 0.88 us)
;   1: high 40 clks (T1H 0.80 us), low 24 clks (T1L 0.48 us)
; Datasheet (WS2812B): T0H 0.40, T1H 0.80, T0L 0.85, T1L 0.45 us, all +-150 ns.
; The last bit of each LED is one clk longer low (the LED-count check).
.define H 9                         ; slots - 1 per 20 clks: 9 with 2-clk slots, 4 with 4-clk
.define L 10                        ; low tail: 10 with 2-clk slots, 4 with 4-clk
.side_set 1
.assume mode=fast
.timing bit, bit, 64, 66            ; one bit cell, rising edge to rising edge
.wrap_target
    pull            side 0          ; N, the LED count
    out y, 32       side 0
    jmp y--, bit    side 0          ; y = N - 1; N = 0 goes straight to reset
    jmp reset       side 0
bit:
    out x, 1        side 0          ; low (1 clk); autopulls the next LED's color
    jmp !x, zero    side 1 [H]     ; high 20 clks
    jmp tail        side 1 [H]     ; a 1 stays high 20 more
zero:
    nop             side 0 [H]     ; a 0 is low 20 extra
tail:
    jmp !osre, bit  side 0 [L]     ; low 22 (+1 for the out) ; bits left in this LED
    jmp y--, bit    side 0          ; next LED
reset:
    mov deadline, null side 0       ; D = now + 1 (v4)
    wait 1 deadline+   side 0       ; D = now + PERIOD
    wait 1 deadline    side 0       ; hold low for the reset (latch)
.wrap
