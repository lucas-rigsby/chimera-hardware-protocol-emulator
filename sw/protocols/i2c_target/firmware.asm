; I2C target, 7-bit programmable address, 100 and 400 kHz (R19).
;
; Pins (open drain: out values stay 0; pindir 1 pulls low, pindir 0 releases):
;   SDA = GPIO0  (OUT and SET window, IN_BASE)
;   SCL = GPIO1  (side-set on pindirs; JMP_PIN; read as `pin 1`)
; PATMASK = PATVAL = 0b11 (SDA and SCL both high), for START/STOP detection.
; No PERIOD or CLKDIV: the target follows the controller's SCL edges.
;
; Host TX words:
;   first word: own 7-bit address (bits [6:0]); then
;   one word per byte the controller reads, byte in [7:0].
; Host RX words: one per byte the controller writes, byte in [7:0].
;
; Behavior:
;   - ACKs only its own address (any other address: no ACK, back to idle).
;   - Write: ACKs every byte and pushes it. Holds SCL low while the RX FIFO is
;     full.
;   - Read: holds SCL low (clock stretch) while the TX FIFO is empty, at the
;     start of every byte. The controller's NACK ends the read.
;   - STOP and repeated START are detected at the first bit of every written
;     byte. A START is detected from any state through `idle`.
; Data changes about 3 clks (60 ns) after SCL falls (tHD;DAT >= 0) and, at the
; first bit of a read byte, at least 16 clks (320 ns >= tSU;DAT 250 ns) before
; SCL is released.
.side_set 1 opt pindirs
    pull
    mov y, osr                       ; own address
idle:
    set pindirs, 0     side 0        ; release SDA and SCL
    wait 1 pattern                   ; bus: SDA and SCL both high
idle_poll:
    jmp pattern, idle_poll           ; still both high
    jmp pin, start                   ; SDA fell while SCL high: START
    jmp idle                         ; SCL fell first: not a START
start:
    mov isr, null
    set x, 6
    wait 0 pin 1                     ; START hold ends
abit:
    wait 1 pin 1
    in pins, 1                       ; address bits, MSB first
    wait 0 pin 1
    jmp x--, abit
    mov x, isr
    jmp x!=y, idle                   ; not our address: leave SDA released (NACK)
    mov isr, null
    wait 1 pin 1
    in pins, 1                       ; R/W
    wait 0 pin 1
    set pindirs, 1                   ; ACK
    mov x, isr
    wait 1 pin 1
    wait 0 pin 1                     ; end of the ACK clock
    jmp !x, wbyte                    ; R/W = 0: controller writes
; ---------------------------------------------------- read: we transmit
rbyte:
    pull               side 1        ; stretch SCL while the TX FIFO is empty
    mov osr, ~osr      side 1        ; a 0 bit pulls SDA low
    out null, 24       side 1        ; byte to the top; the bit after it is 0 (release)
    set x, 7           side 1
rbit:
    out pindirs, 1     side 1 [15]   ; data bit, setup before SCL is released
    nop                side 0
    wait 1 pin 1                     ; controller samples
    wait 0 pin 1
    jmp x--, rbit
    set pindirs, 0                   ; release SDA for the controller's ACK
    mov isr, null
    wait 1 pin 1
    in pins, 1                       ; 0 = ACK (more), 1 = NACK (done)
    mov x, isr
    wait 0 pin 1
    jmp !x, rbyte
    jmp idle
; ---------------------------------------------------- write: we receive
wpush:
    push               side 1        ; hold SCL low while the RX FIFO is full
wbyte:
    set pindirs, 0     side 1        ; release SDA (ACK) first, still holding SCL
    mov isr, null      side 0
    wait 1 pin 1                     ; first bit
    in pins, 1
    mov x, isr
    jmp !x, w0
w1:
    jmp pattern, w1                  ; both high
    jmp pin, start                   ; SDA fell, SCL high: repeated START
    jmp wrest
w0:
    jmp pattern, idle                ; SDA rose, SCL high: STOP
    jmp pin, w0
wrest:                               ; SCL is low: an ordinary first bit
    set x, 6
wbit:
    wait 1 pin 1
    in pins, 1
    wait 0 pin 1
    jmp x--, wbit
    set pindirs, 1                   ; ACK
    wait 1 pin 1
    wait 0 pin 1
    jmp wpush
