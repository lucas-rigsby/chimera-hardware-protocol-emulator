; I2C controller: write, read, START, repeated START, STOP, ACK/NACK, and SCL
; clock stretching honored (R18). 100 kHz and 400 kHz from the same code.
;
; Pins (open drain: out values stay 0; pindir 1 pulls low, pindir 0 releases):
;   SDA = GPIO0  (OUT and SET window, IN_BASE)
;   SCL = GPIO1  (side-set on pindirs; read back as `pin 1`)
;
; PERIOD = one timing unit u. A bit is 5u plus about 4 clks of SCL read-back:
;   100 kHz: PERIOD = 100    (bit ~504 clks, 99.2 kHz; tLOW ~6 us, tHIGH ~4.1 us)
;   400 kHz: PERIOD = 22.5   (bit 124-132 clks, about 390 kHz), or 23.5 in fast mode (124-126 clks)
;
; Host TX word (OUT shifts left, MSB first):
;   [31]    (repeated) START before this byte
;   [30]    STOP after this byte
;   [29:21] nine bits put on SDA: the byte, then the ACK bit.
;           write: (byte << 1) | 1      (release SDA so the target can ACK)
;           read:  (0xFF << 1) | ack    (release SDA for the data; ack 0 = ACK,
;                                        1 = NACK on the last byte)
; Host RX word, one per byte: the nine bits seen on SDA, [8:1] = data byte,
;   [0] = ACK bit (0 = ACK). Write: [0] is the target's ACK. Read: [8:1] is the
;   byte read.
;
; Clock stretching: every SCL release is followed by `wait 1 pin 1`, and the
; high phase is timed from when SCL is seen high, so a target holding SCL low
; (or a slower controller) stretches the bit instead of shortening it.
; Between bytes the controller holds SCL low while it waits for the host.
.side_set 1 opt pindirs
.assume period=22.5
.timing bit, bit, 124, 132        ; about 390 kHz (no stretch)
next:
    pull
    out x, 1                         ; START flag
    out y, 1                         ; STOP flag
    jmp !x, byte
    set pindirs, 0                   ; release SDA (SCL low mid-transfer, or bus idle)
    mov deadline, null
    wait 1 deadline+                 ; immediate; D = now + u
    wait 1 deadline+
    wait 1 deadline+
    wait 1 deadline+                 ; SCL low >= 3u (tLOW), SDA high before release
    nop                side 0        ; release SCL
    wait 1 pin 1                     ; stretching / bus idle
    mov deadline, null
    wait 1 deadline+
    wait 1 deadline+
    wait 1 deadline+
    wait 1 deadline+                 ; tSU;STA = 3u
    set pindirs, 1                   ; SDA falls with SCL high: (repeated) START
    wait 1 deadline+
    wait 1 deadline+
    wait 1 deadline+                 ; tHD;STA = 3u
    nop                side 1        ; SCL low
byte:
    mov osr, ~osr                    ; a 0 bit pulls SDA low (pindir 1)
    set x, 8                         ; nine bits
    mov deadline, null
    wait 1 deadline+                 ; immediate; D = now + u
bit:                                 ; SCL is low here
    wait 1 deadline+                 ; hold after the fall
    out pindirs, 1                   ; SDA = bit
    wait 1 deadline+
    wait 1 deadline+                 ; data setup 2u
    nop                side 0        ; release SCL
    wait 1 pin 1                     ; honor clock stretching
    mov deadline, null               ; time the high phase from SCL seen high
    wait 1 deadline+                 ; immediate
    wait 1 deadline+
    in pins, 1                       ; sample SDA in the middle of SCL high
    wait 1 deadline+                 ; tHIGH = 2u
    nop                side 1        ; SCL low
    jmp x--, bit
    push
    jmp !y, next                     ; no STOP: keep SCL low, next byte
    set pindirs, 1                   ; SDA low
    wait 1 deadline+
    wait 1 deadline+
    wait 1 deadline+                 ; tLOW = 3u
    nop                side 0        ; release SCL
    wait 1 pin 1
    mov deadline, null
    wait 1 deadline+
    wait 1 deadline+
    wait 1 deadline+                 ; tSU;STO = 2u
    set pindirs, 0                   ; SDA rises with SCL high: STOP
    jmp next                         ; the next START adds >= 4u of bus-free time
