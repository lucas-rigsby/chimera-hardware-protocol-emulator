; I2C controller, write transfers, 100 kHz standard mode (R18, partial: write only).
;
; Pins (open drain: out value stays 0, pindir 1 pulls low, pindir 0 releases):
;   SDA = GPIO0  (OUT and SET window, IN_BASE)
;   SCL = GPIO1  (side-set on pindirs)
; PERIOD = 125 clks = a quarter of the 10 us bit at 50 MHz.
;
; Host words (OUT shifts left, MSB first):
;   [31]    START before this byte
;   [30]    STOP after this byte
;   [29:22] byte (address byte is (addr << 1) | R/W)
; Each byte's ACK bit is pushed to the RX FIFO (0 = ACK, 1 = NACK).
;
; Timing (quarters of 2.5 us): SCL low 2q = 5 us (>= 4.7), SCL high 2q = 5 us
; (>= 4.0), START hold 2q = 5 us (>= 4.0), STOP setup 2q = 5 us (>= 4.0), data
; set 1q = 2.5 us before SCL rises (>= 0.25).
.side_set 1 opt pindirs
.assume period=125
.timing bit, bit, 476, 500        ; 100 kHz; the first SDA change of a byte is up to 24 clks late
next:
    pull
    out x, 1                     ; START flag
    jmp !x, byte
    mov deadline, null           ; re-arm the quarter clock at each START
    set pindirs, 0     side 0    ; release SDA and SCL (bus idle)
    wait 1 deadline+
    wait 1 deadline+
    set pindirs, 1               ; SDA falls while SCL is high: START
    wait 1 deadline+
    wait 1 deadline+             ; START hold: 2 quarters
byte:
    out y, 1                     ; STOP flag
    mov osr, ~osr                ; invert: out pindirs pulls low for 0 bits
    set x, 7
bit:
    out pindirs, 1     side 1    ; SCL low, then SDA = data bit
    wait 1 deadline+
    nop                side 0    ; SCL released (rises)
    wait 1 deadline+
    wait 1 deadline+
    nop                side 1    ; SCL low
    wait 1 deadline+
    jmp x--, bit
    set pindirs, 0               ; release SDA for the ACK bit
    wait 1 deadline+
    nop                side 0    ; SCL high
    wait 1 deadline+
    in pins, 1                   ; sample ACK in the middle of SCL high
    push
    wait 1 deadline+
    nop                side 1    ; SCL low
    wait 1 deadline+
    jmp !y, next                 ; no STOP: next byte
    set pindirs, 1               ; SDA low
    wait 1 deadline+
    nop                side 0    ; SCL high
    wait 1 deadline+
    wait 1 deadline+             ; STOP setup: 2 quarters
    set pindirs, 0               ; SDA rises while SCL is high: STOP
    wait 1 deadline+
    jmp next
