; Wiegand 26-bit transmitter (reader side): even parity, 24 data bits, odd parity.
;
; Pins (open collector, like a reader's outputs: the pin value stays 0, pindir 1
; pulls the line low, pindir 0 releases it to the pull-up):
;   D0 = GPIO0, D1 = GPIO1  (SET window base 0, count 2)
; CLKDIV = 2500: one slot = 50 us at 50 MHz. No PERIOD.
; SHIFTCTRL: OUT left (MSB first), IN left.
; CRCCFG = 0x80 (W=1, LSB, source OUT), CRCPOLY = 1: the R13 unit is a parity bit.
;
; Host TX word: [23:0] = card data, sent MSB first (26-bit format: facility code
; in 23:16, card number in 15:0). Bits 31:24 are ignored.
; RX word per frame: the 26-bit frame as sent, bit 25 first on the wire
; ([25] even parity over data 23:12, [24:1] data, [0] odd parity over data 11:0).
;
; Timing: pulse 100 us (2 slots), bit interval 1 ms (20 slots). Lines idle high.
.assume clkdiv=2500
.timing bit, bit, 50000, 50000
    set pins, 0
    set pindirs, 0               ; both lines released (idle high)
.wrap_target
top:
    pull
    mov x, osr                   ; keep the word
    out null, 8                  ; unused bits 31:24
    mov crc, null
    out null, 6
    out null, 6                  ; CRC = parity of data 23:12 (n <= 8 per OUT, R13)
    mov y, crc                   ; even parity bit
    mov crc, null
    out null, 6
    out null, 6                  ; CRC = parity of data 11:0
    mov isr, y                   ; frame = P_even
    mov osr, x
    in osr, 24                   ;       : data 23:0
    mov y, ~crc
    in y, 1                      ;       : P_odd (bit 0 of ~parity)
    mov osr, isr
    push noblock                 ; report the frame
    out null, 6                  ; left-align the 26 frame bits
    set y, 25
bit:
    out x, 1                     ; slot 0
    jmp !x, zero                 ; slot 1
    set pindirs, 2     [1]       ; slots 2-3: D1 low = a 1 bit
    set pindirs, 0     [14]      ; slots 4-18
    jmp y--, bit                 ; slot 19
    jmp top
zero:
    set pindirs, 1     [1]       ; slots 2-3: D0 low = a 0 bit
    set pindirs, 0     [14]
    jmp y--, bit
.wrap
