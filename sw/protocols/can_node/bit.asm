; CAN 2.0A/B node, engine 0 of 2: bit timing, TX, RX sampling (R32).
;
; Pins: TXD = GPIO0 (OUT and SET window, push-pull, idles recessive 1).
;       RXD = GPIO1 (IN_BASE, JMP_PIN).
; PATMASK = 0b11, PATVAL = 0b01: "we drive recessive but the bus is dominant".
; That one pattern is both the positive-phase-error edge (R32 resync, ignored
; while we drive dominant ourselves) and arbitration loss at the sample point.
;
; Units: clks. PERIOD = bit time T. Defines (from the host):
;   WSP bit start -> sample point;  WSX  WSP - WS
;   WS  SJW * tq                  edge window after the bit start
;   WA  T - WSP - WB              sample point -> start of the early-edge window
;   WB  min(SJW*tq, T - WSP)      early-edge window before the next bit start
;   WT2 T - WSP                   sample point -> next bit start
;   T2E t2e, or t2r when WA = 0   (an address: the host assembles twice)
; Resync and hard sync use the R35 match stamp (`mov deadline, ~since`): the
; pattern above latches the exact cycle of the edge, so a late reaction costs
; no phase error.
;
; Hardware use: R23 stuffing (N=5, identical) on `out pins,1` and `in pins,1`;
; R13 CRC-15 (MSB, 0x4599) fed by IN; R12 deadlines; R24 pattern wait with
; timeout; R25 chaining: autopush threshold 1 sends each *accepted* (destuffed)
; bit to engine 1, the frame engine (frame.asm).
;
; IRQ flags: 0 GO (E1->E0 command), 1 ACK (E1: CRC ok, send ACK), 2 ERR
; (E1: error, send error flag), 3 TXP (we are sending data bits), 4 OWN (this
; frame is ours: E1 does not ACK it), 5 LOST (arbitration lost; host re-queues),
; 6 SERR (stuff error; host restarts E1), 7 FRM (frame start / frame done).
;
; Host TX format (engine 0 TX FIFO, joined 8 deep): word H = an encoded
; `out null, p` (or a nop for p = 0), then the frame from SOF to the last data
; bit, unstuffed, first bit in bit 0, preceded by p pad bits so that the frame
; ends exactly on a word boundary. One frame in flight at a time.
.define GO 0
.define ACK 1
.define ERR 2
.define TXP 3
.define OWN 4
.define LOST 5
.define SERR 6
.define FRM 7

    set pins, 1
    set pindirs, 1           ; TXD driven, recessive
    mov deadline, null
.wrap_target
ew:                          ; bus integration: 11 recessive bits (also after errors)
    set y, 10
ewl:
    wait 1 deadline+
    jmp !pin, ew
    jmp y--, ewl
idle:
    mov y, status            ; 0 when a TX frame is queued
    jmp !y, txst
    jmp pin, idle
rxst:                        ; hard sync on SOF (fs dates the edge)
    mov osr, ~null           ; receiver: drive recessive
    set stuff, 6             ; RX destuff on, TX stuff off, counters cleared
    jmp fs
txst:
    mov deadline, null       ; bit grid from the decision to send
    pull
    mov y, osr               ; `out null, p`
    pull                     ; first frame word
    mov exec, y              ; skip the pad bits
    irq set TXP
    irq set OWN
    set stuff, 7
fs:
    irq clear GO
    irq clear ACK
    irq set FRM              ; engine 1: a frame starts
    mov crc, null
    jmp pin, txgo            ; TX with the bus still idle: SOF now
    mov deadline, ~since     ; RX, or another node's SOF came first: hard sync
                             ; on that edge, dated by the R35 match stamp
bsU:                         ; bit start, no resync this bit
    wait 1 deadline
    out pins, 1
bsC:
    jmp !osre, bsU1
    set y, bsU1              ; where refill returns to
refill:                      ; OSR used up: D (the bit start) is past, so a
    wait 0 irq TXP, timeout  ; `wait ..., timeout` is a poll. TIMEOUT = 1 if we are
    jmp timeout, txr         ; sending data bits
    mov osr, ~null           ; receiver, or after the CRC: recessive
    mov pc, y
txr:
    mov x, status
    jmp x--, txe             ; no more words: pret loads the CRC after this sample
    pull
txe:
    mov pc, y
bsU1:
    set y, WSP
    mov deadline+, y         ; D = sample point
    jmp stufferr, serr       ; (from the previous sample)
spP:
    wait 1 irq GO, timeout   ; command from engine 1 (consumed), else wait for the
    jmp timeout, sp          ; sample point: engine 1 raises GO within ~8 clks of
                             ; the previous sample, before this poll
goh:
    wait 0 irq ERR, timeout
    jmp timeout, errf        ; error: flag from this bit on
    wait 1 deadline
    in pins, 1
    wait 1 irq FRM, timeout  ; consumes FRM when set
    jmp timeout, stoff
    irq clear OWN            ; frame done (this was EOF bit 7)
    set y, 3                 ; intermission: SOF from the 3rd bit on
    jmp ewl
sp:
    in pins, 1               ; sample, destuff, CRC, push accepted bit to engine 1
    jmp pattern, patt
pret:
    jmp !osre, t2
    mov osr, ::crc           ; data done: send the CRC, MSB first
    out null, 17
    irq clear TXP
t2:                          ; phase segment 2: watch for an early edge
    jmp pin, T2E             ; recessive bit: t2e, or t2r when the window is all of seg 2
    set y, WT2               ; dominant bit: no recessive-to-dominant edge
    mov deadline+, y
    jmp bsU
t2e:
    set y, WA
    mov deadline+, y         ; D = start of the SJW window before the next bit
    wait 0 pin 0, timeout    ; edge before the window (phase error < -SJW)?
    jmp timeout, t2r
    jmp bsU                  ; shorten phase segment 2 by SJW: start at D
t2r:
    set y, WB
    mov deadline+, y         ; D = nominal next bit start
    wait 0 pin 0, timeout
    jmp timeout, bsA
    mov deadline, ~since     ; resync: the next bit started at the edge (R35 stamp),
    jmp bsU                  ; even if we saw it late
txgo:                        ; our SOF: hard sync on it as seen at RXD, like
    out pins, 1              ; every other node (loop delay included)
    wait 0 pin 0
    mov deadline, ~null      ; D = when RXD went dominant (+2 clk synchronizer)
    jmp bsC
t2s:                         ; short segment 2: no early-edge window. An early edge
    set y, WT2               ; is still dominant at the bit start, where bsA sees it
    mov deadline+, y         ; and the match stamp dates it
bsA:                         ; bit start after a recessive bit: watch for a late edge
    wait 1 deadline
    out pins, 1
    jmp !osre, bsA1
    set y, bsA1
    jmp refill
bsA1:
    set y, WS
    mov deadline+, y         ; D = bit start + SJW window
    wait 1 pattern, timeout  ; someone else's dominant edge, while we are recessive?
    jmp timeout, late
    mov deadline, ~since     ; phase error <= SJW: the bit started at the edge
    jmp bsU1
late:
    set x, WSX
    mov deadline+, x         ; D = sample point
    wait 1 pattern, timeout  ; a later edge (phase error > SJW)?
    jmp timeout, spP
    mov deadline+, y         ; lengthen phase segment 1 by SJW
    jmp spP

stoff:
    mov y, crc               ; stuffing off after the CRC delimiter
    jmp !y, rearm            ; CRC unchanged: that was a stuff bit, wait one more
    set stuff, 0
    wait 1 irq ACK, timeout
    jmp timeout, pret
    set y, 1
    mov osr, ~y              ; ACK slot dominant, then recessive
    jmp pret
rearm:
    irq set GO
    jmp pret
patt:                        ; recessive sent, dominant read
    wait 1 irq TXP, timeout  ; consumes TXP when set
    jmp timeout, pret        ; not sending data bits: ACK slot, or receiving
    pull noblock             ; arbitration lost: drop the rest of the frame (4
    pull noblock             ; words at most, the first is already in the OSR);
    pull noblock             ; the host re-queues it
    mov osr, ~null           ; become a receiver
    set stuff, 2
    irq clear OWN
    irq set LOST
    jmp t2
serr:
    irq set SERR
errf:                        ; active error flag: 6 dominant bits
    irq clear ERR
    irq clear TXP
    set stuff, 0
    set pins, 0
    mov deadline, null
    set y, 6
ef:
    wait 1 deadline+
    jmp y--, ef
    set pins, 1              ; wraps to ew
.wrap
