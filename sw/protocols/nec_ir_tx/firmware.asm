; NEC IR transmitter, baseband LED drive on GPIO8 (uo_out[2]), active high:
; 1 = IR burst (an LED driver gates a 38 kHz carrier onto it).
; The LED pin is a 1-bit optional side-set (SIDE_BASE = 8).
; PERIOD = 28125 clks = 562.5 us, the NEC unit, at 50 MHz.
;
; Host word (OUT shifts right, IN shifts right):
;   [7:0]   address
;   [15:8]  command
;   [16]    1 = send a repeat code instead (address and command ignored)
; The firmware sends address, ~address, command, ~command, LSB first.
;
; Frame (units of 562.5 us): AGC burst 16 (9 ms), space 8 (4.5 ms), 32 bits of
; burst 1 + space 1 ("0", 1.125 ms) or 3 ("1", 2.25 ms), stop burst 1.
; Repeat code: burst 16, space 4 (2.25 ms), stop burst 1. Each frame and repeat
; code is then padded to 192 units = 108 ms, the NEC repeat period (the
; padding assumes 16 ones in 32 bits, which the inverses guarantee).
; Every edge is made by the instruction right after a `wait deadline+`, so
; every edge is exactly D + 1: intervals are exact multiples of the unit.
.side_set 1 opt
.assume period=28125
.timing agc, agc, 28124, 28128    ; one unit per AGC loop pass, to one turn
    nop                 side 0   ; LED off
.wrap_target
    pull
    mov x, ~osr              ; X[7:0] = ~address
    in osr, 8                ; ISR fills from the top
    in x, 8
    out null, 8              ; OSR[7:0] = command
    in osr, 8
    mov x, ~osr
    in x, 8                  ; ISR = ~cmd : cmd : ~addr : addr
    out null, 8
    out y, 1                 ; repeat flag
    mov osr, isr             ; the 32 frame bits, sent LSB first
    mov deadline, null       ; D = now + 1 (v4): the next clk, when the WAIT runs
    wait 1 deadline+         ; frame start
    set x, 14           side 1   ; AGC burst
agc:
    wait 1 deadline+
    jmp x--, agc             ; 15 units
    set x, 2                 ; repeat: 3 + 1 space units
    wait 1 deadline+         ; 16th unit
    jmp y--, space      side 0   ; space. Y: 1 -> 0 (repeat), 0 -> ~0 (frame)
    set x, 6                 ; frame: 7 + 1 space units
space:
    wait 1 deadline+
    jmp x--, space
    jmp !y, rep
    set y, 31
    wait 1 deadline+         ; last space unit
bit:
    out x, 1            side 1   ; bit burst
    wait 1 deadline+
    jmp !x, zero        side 0   ; bit space
    wait 1 deadline+         ; "1": two more units
    wait 1 deadline+
zero:
    wait 1 deadline+
    jmp y--, bit        side 1   ; next bit's burst, or the stop burst
    set x, 70                ; frame: 121 units so far; 71 more
    jmp stop
rep:
    wait 1 deadline+         ; last space unit
    set x, 170          side 1   ; stop burst; repeat: 21 units so far; 171 more
stop:
    wait 1 deadline+
    nop                 side 0   ; stop burst ends
gap:
    wait 1 deadline+
    jmp x--, gap
.wrap
