; DALI (IEC 62386-101) forward-frame transmitter, 1200 baud, on GPIO8 (uo_out[2]).
;
; Pins:   OUT_BASE = SET_BASE = 8, one pin, to the bus interface. The pin is the
;         bus level: idle high, a 1 bit is low then high, a 0 is high then low.
; Shift:  out_right = False (MSB first), no autopull.
; PERIOD: 20833 + 85/256 clks = one half bit (Te = 416.67 us) at 50 MHz.
;
; Host word: bits 15:0 = forward frame (address byte, then data byte); bits
; 31:16 are ignored. One word per frame.
;
; Frame: start bit (1), 16 data bits MSB first, then the line stays high (the
; 2-bit stop condition) for a settling time: the next frame's start edge comes
; 33 Te + 8 clks (13.75 ms) after the end of the last data bit (IEC 62386-101
; ed.2 forward-to-forward settling, priority 1: 13.5 - 14.7 ms).
.assume period=50e6/2400
.timing half, half, 41664, 41668  ; one bit = 2 half bits = 41666.7 clks, to one turn
    set pins, 1             ; idle high from reset (a low bus reads as active)
.wrap_target
    pull
    out null, 16            ; drop the unused top half
    set x, 1
    mov deadline, x         ; D = now + 1 + 1 (v4): the wait below releases exactly at D
    set y, 15
    wait 1 deadline+
    set pins, 0             ; start bit, first half
    wait 1 deadline+
    set pins, 1             ; start bit, second half
bit:
    out x, 1
    wait 1 deadline+
half:
    mov pins, ~x            ; first half: the inverse of the bit
    wait 1 deadline+
    mov pins, x             ; second half: the bit
    jmp y--, bit
    wait 1 deadline+
    set pins, 1             ; end of the last bit: idle high (stop bits)
    set x, 32
settle:
    wait 1 deadline+
    jmp x--, settle         ; 33 Te; the next frame re-arms D (8 clks)
.wrap
