; DShot motor-control transmitter (DShot150/300/600; DShot1200 in fast mode).
; Written after the rtl-freeze tag (R34).
;
; Pin (push-pull, idles low): GPIO8 (uo_out[2]); OUT and SET windows base 8, count 1.
; PERIOD = one eighth of a bit: 50e6 / (8 * rate), DShot600: 10.4167 clks.
; SHIFTCTRL: IN right, OUT right, no auto push or pull.
; CRCCFG = 0x83 (W = 4, LSB rule, source OUT), CRCPOLY = 0x8 (x^4 + 1): this
; "CRC" is the XOR of the nibbles, DShot's checksum.
;
; Host word per frame: bits 11:1 throttle or command (0-2047), bit 0 telemetry
; request. The firmware appends the checksum and sends 16 bits, MSB first.
; A 1 is high for 6/8 of the bit and a 0 for 3/8. At least 8 bit times of low
; separate two frames.
.wrap_target
    set pins, 0
    pull
    mov y, osr
    mov crc, null
    out null, 8
    out null, 4             ; crc = checksum of the 12 bits
    mov x, crc
    in x, 4
    in y, 12                ; ISR[31:16] = value, checksum
    mov osr, ::isr          ; frame MSB now leaves first
    set x, 15
    mov deadline, null
bit:
    wait 1 deadline+        ; 0/8
    set pins, 1
    wait 1 deadline+        ; 1/8
    wait 1 deadline+        ; 2/8
    wait 1 deadline+        ; 3/8: a 0 falls here
    out pins, 1
    wait 1 deadline+        ; 4/8
    wait 1 deadline+        ; 5/8
    wait 1 deadline+        ; 6/8: a 1 falls here
    set pins, 0
    wait 1 deadline+        ; 7/8
    jmp x--, bit
    set x, 63
gap:
    wait 1 deadline+
    jmp x--, gap
.wrap
