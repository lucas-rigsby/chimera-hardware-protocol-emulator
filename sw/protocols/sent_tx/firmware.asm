; SENT (SAE J2716) transmitter, fast channel: sync, status, six data nibbles,
; CRC nibble, pause pulse. The CRC is the R13 unit: CRC-4, x^4+x^3+x^2+1, over
; the six data nibbles (not the status). J2716 JAN2010's "recommended" CRC uses
; seed 0101 and then one augmenting zero nibble in its table form; the R13 MSB
; rule is the direct form, which needs no augmentation, and the same result
; comes from seed 0011 (= the table entry for 0101).
;
; Pins (push-pull, idle high):
;   SENT = GPIO0  (SET window base 0, count 1)
; CLKDIV = 150: one slot = one 3 us tick at 50 MHz.
; SHIFTCTRL: OUT left (MSB first).
; CRCCFG = 0xA3 (W=4, MSB rule, source OUT), CRCPOLY = 0xD.
;
; Host TX word: [31:28] status nibble, [27:4] data nibbles D1..D6 (D1 first),
;               [3:0] ignored.
; RX word per frame: the CRC nibble sent (bits 3:0).
;
; Every pulse starts with 5 ticks low (>= 4); a nibble of value v lasts 12 + v
; ticks, falling edge to falling edge. Sync = 56 ticks. The pause pulse lasts
; 12 ticks when the next frame is already queued; it stretches while the TX
; FIFO is empty (the line stays high).
.assume clkdiv=150
.timing sync, status, 8400, 8400  ; 56 ticks of 3 us
    set pins, 1
    set pindirs, 1
.wrap_target
    pull
sync:
    set pins, 0        [4]       ; sync: 5 ticks low
    set pins, 1                  ; 51 ticks high
    set y, 3           [31]
    nop                [17]
status:
    set pins, 0
    out x, 4                     ; status nibble (fed to the CRC, then discarded:
    mov crc, y         [2]       ;  the seed is loaded after it)
    set pins, 1        [5]
s_hi:
    jmp x--, s_hi                ; v + 1 ticks: 12 + v in all
    set pins, 0                  ; data nibble D1
    out x, 4           [3]
    set pins, 1        [5]
d1_hi:
    jmp x--, d1_hi
    set pins, 0                  ; data nibble D2
    out x, 4           [3]
    set pins, 1        [5]
d2_hi:
    jmp x--, d2_hi
    set pins, 0                  ; data nibble D3
    out x, 4           [3]
    set pins, 1        [5]
d3_hi:
    jmp x--, d3_hi
    set pins, 0                  ; data nibble D4
    out x, 4           [3]
    set pins, 1        [5]
d4_hi:
    jmp x--, d4_hi
    set pins, 0                  ; data nibble D5
    out x, 4           [3]
    set pins, 1        [5]
d5_hi:
    jmp x--, d5_hi
    set pins, 0                  ; data nibble D6
    out x, 4           [3]
    set pins, 1        [5]
d6_hi:
    jmp x--, d6_hi
    set pins, 0                  ; CRC nibble
    mov x, crc         [3]
    set pins, 1        [5]
c_hi:
    jmp x--, c_hi
    set pins, 0                  ; pause pulse
    mov isr, crc
    push noblock       [2]
    set pins, 1        [5]
.wrap
