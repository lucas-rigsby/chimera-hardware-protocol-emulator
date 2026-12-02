; CAN 2.0A/B node, engine 1 of 2: frame parser (R32).
;
; Input: engine 0 chains (R25) one word per accepted, destuffed bus bit (0/1).
; CRC-15 (R13, MSB, 0x4599, source IN) runs over SOF..CRC. Its D stays 0, so a
; `wait ..., timeout` is a poll (valid while CYCLE < 2^31).
;
; RX FIFO words to the host, per frame (MSB = first bus bit of the field):
;   std: [SOF ID11 RTR IDE r0]            (15 bits)
;   ext: [SOF ID11 SRR IDE] [ID18 RTR r1 r0]  (14, 21 bits)
;   [DLC] (4 bits), then one word per data byte (min(DLC,8), none if RTR)
;   [CRC15 delim ACK ackdelim EOF7]       (25 bits; ACK bit 0 = acknowledged)
;   status: ~code with bit 31 set; code 0 ok, 1 form error, 2 CRC error.
; On an error the stream stops early and the status word follows.
; Stuff errors are detected by engine 0 (IRQ flag 6); the host restarts this
; engine and reports them.
.define GO 0
.define ACK 1
.define ERR 2
.define OWN 4
.define FRM 7

s:
    wait 1 irq FRM
    mov crc, null
    set x, 12
h1:
    pull
    in osr, 1
    jmp x--, h1              ; SOF, ID11, RTR/SRR
    mov y, osr               ; Y = RTR (std)
    pull
    in osr, 1                ; IDE
    mov x, osr
    jmp !x, std
    push                     ; ext: SOF..IDE
    set x, 17
h2:
    pull
    in osr, 1
    jmp x--, h2              ; ID17..0
    pull
    in osr, 1
    mov y, osr               ; Y = RTR (ext)
    pull
    in osr, 1                ; r1
std:
    pull
    in osr, 1                ; r0
    push
    set x, 3
dl:
    pull
    in osr, 1
    jmp x--, dl              ; DLC
    mov osr, isr
    push
    jmp !y, df
    jmp crcf                 ; remote frame: no data
df:
    mov y, osr               ; Y = DLC
    out null, 3
    out x, 1
    jmp !x, dbg
    set y, 8                 ; DLC 9..15 carry 8 bytes
    jmp dbg
byte:
    set x, 7
bt:
    pull
    in osr, 1
    jmp x--, bt
    push
dbg:
    jmp y--, byte
crcf:
    set x, 13
cr:
    pull
    in osr, 1
    jmp x--, cr
    pull
    in osr, 1                ; CRC bit 15
    irq set GO               ; engine 0: stuffing off after the delimiter
    mov y, crc               ; 0 when the CRC is correct
    jmp !y, ck
    jmp dlm
ck:
    wait 0 irq OWN, timeout
    jmp timeout, dlm         ; our own frame: no ACK
    irq set ACK
dlm:
    pull
    in osr, 1                ; CRC delimiter
    mov x, osr
    jmp !x, ferr
    pull
    in osr, 1                ; ACK slot
    pull
    in osr, 1                ; ACK delimiter
    jmp !y, okc
    set y, 2                 ; CRC error (flag after the ACK delimiter)
    jmp err
okc:
    mov x, osr
    jmp !x, ferr
eof:
    set x, 5
eo:
    pull
    in osr, 1
    mov y, osr
    jmp !y, ferr
    jmp x--, eo              ; EOF bits 1..6
    irq set FRM
    irq wait GO              ; engine 0 ends the frame after EOF bit 7
    pull
    in osr, 1
    push
    set y, 0
    jmp st
ferr:
    set y, 1
err:
    irq set ERR
    irq wait GO              ; engine 0 sends the error flag
    pull                     ; the bit it sampled before seeing ERR
st:
    mov isr, ~y
    push
    jmp s
