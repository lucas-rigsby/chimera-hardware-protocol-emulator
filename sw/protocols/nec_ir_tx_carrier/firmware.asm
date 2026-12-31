; NEC IR transmitter with the 38 kHz carrier made in firmware: drives an IR LED
; directly on GPIO8 (uo_out[2]), active high. The LED is a 1-bit optional
; side-set (SIDE_BASE = 8).
; PERIOD = half a carrier cycle: 50e6 / 76 000 = 657.89 clks = 657 + 229/256.
; Carrier 38.000 kHz, 50 % duty. One NEC unit = 21 carrier cycles = 42 halves
; = 552.6 us (nominal 562.5 us: -1.75 %, inside the usual +/-5 %).
; SHIFTCTRL: OUT and IN shift right; PULL_THRESH = 32 (counts the 32 bits).
;
; Host word, as nec_ir_tx:
;   [7:0] address, [15:8] command, [16] 1 = repeat code instead.
; Frame (units): AGC burst 16, space 8 (repeat: 4), 32 bits of burst 1 +
; space 1 ("0") or 3 ("1"), stop burst 1; then padded to 195 units = 107.8 ms.
; Every carrier edge is the instruction right after a `wait deadline+`.
.side_set 1 opt
.assume period=50e6/76000
.timing cy1, cy1, 1312, 1316      ; one carrier cycle = 1315.8 clks, to one turn
    nop                 side 0   ; LED off
.wrap_target
    pull
    mov x, ~osr
    in osr, 8
    in x, 8
    out null, 8
    in osr, 8
    mov x, ~osr
    in x, 8                  ; ISR = ~cmd : cmd : ~addr : addr
    out null, 8
    out y, 1                 ; repeat flag
    mov osr, isr             ; frame bits (OSR count 0; 32 after the last bit)
    mov isr, y               ; keep the repeat flag in the ISR
    set y, 15                ; AGC: 16 units
    set x, 7
    mov deadline, x          ; D = now + 8: when the first WAIT runs, or just after
bu1:
    set x, 20                ; 21 carrier cycles per unit
cy1:
    wait 1 deadline+
    nop                 side 1
    wait 1 deadline+
    jmp x--, cy1        side 0
    jmp y--, bu1
    mov x, isr
    set y, 7                 ; frame: 8-unit space
    jmp !x, sp1
    set y, 3                 ; repeat: 4-unit space
sp1:
    set x, 41                ; 42 halves per unit
sw1:
    wait 1 deadline+
    jmp x--, sw1
    jmp y--, sp1
    mov x, isr
    jmp !x, bits
    jmp stop
bits:
    set x, 20                ; 1-unit burst
cy2:
    wait 1 deadline+
    nop                 side 1
    wait 1 deadline+
    jmp x--, cy2        side 0
    out y, 1
    jmp !y, sp2              ; "0": 1-unit space
    set y, 2                 ; "1": 3-unit space
sp2:
    set x, 41
sw2:
    wait 1 deadline+
    jmp x--, sw2
    jmp y--, sp2
    jmp !osre, bits
stop:
    set x, 20                ; stop burst, 1 unit
cy3:
    wait 1 deadline+
    nop                 side 1
    wait 1 deadline+
    jmp x--, cy3        side 0
    mov x, isr
    set y, 73                ; frame: 121 units so far, 74 to go
    jmp !x, gap
    set y, 173               ; repeat: 21 units so far, 174 to go
gap:
    set x, 41
gw:
    wait 1 deadline+
    jmp x--, gw
    jmp y--, gap
.wrap
