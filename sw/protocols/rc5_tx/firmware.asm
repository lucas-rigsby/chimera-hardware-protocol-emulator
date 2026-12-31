; RC-5 IR transmitter (Manchester in software), baseband LED drive on GPIO8
; (uo_out[2]), active high: 1 = IR burst.
; PERIOD = 44450 clks = 889 us, one half bit, at 50 MHz (bit = 1.778 ms).
; SHIFTCTRL: OUT and IN shift left.
;
; Host word: [13:0] the 14-bit frame, sent MSB first:
;   S1 (1), S2 (1, or ~C6 for RC-5X), toggle, A4..A0, C5..C0.
; A "1" is no burst then burst; a "0" is burst then no burst.
; The firmware first Manchester-encodes the frame into 28 half bits (in the
; ISR, then the OSR), so the send loop is one `out pins, 1` right after each
; `wait deadline+`: every edge is exactly on the 889 us grid.
; Frames start 128 half bits (113.778 ms) apart plus ~80 clks of encoding.
.assume period=44450
.timing half, half, 44448, 44452  ; one half bit, to one turn
    set pins, 0              ; LED off
.wrap_target
    pull
    out null, 18             ; drop the unused top bits
enc:
    out y, 1                 ; bit b
    mov x, ~y
    in x, 1                  ; first half: ~b
    in y, 1                  ; second half: b
    jmp !osre, enc           ; 14 bits (OSR count 18 -> 32)
    mov osr, isr             ; 28 half bits in [27:0]
    out null, 4
    set x, 27
    mov deadline, null       ; D = now + 1 (v4): the next clk, when the WAIT runs
half:
    wait 1 deadline+
    out pins, 1
    jmp x--, half
    wait 1 deadline+
    set pins, 0              ; idle after the last half
    set x, 99                ; 28 half bits used, 100 to go
gap:
    wait 1 deadline+
    jmp x--, gap
.wrap
