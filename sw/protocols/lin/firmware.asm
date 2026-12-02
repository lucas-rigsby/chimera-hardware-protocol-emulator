; LIN 2.x byte engine (commander or responder), one engine. Bonus protocol,
; not an R-numbered claim (LIN is in the README backlog next to R32).
;
; Pins: LIN TXD = GPIO2 (OUT and SET window; driven, idles recessive 1).
;       LIN RXD = GPIO3 (IN_BASE), from the transceiver (the bus level).
; PERIOD = half a bit (e.g. 1302.08 clks at 19 200 baud): two deadline ticks
; per bit, so every bit is driven at its start and read back at its middle.
;
; Host words (OUT shifts right):
;   [0]    send a break (13 dominant bits + 1 bit delimiter) first
;   [1]    receive: wait for the other node's start bit instead of sending one
;   [9:2]  byte to send, LSB first (0xFF when receiving: recessive, so the
;          wired-AND bus carries the other node's bits)
; RX FIFO: every byte read back from the bus, [7:0] data, [8] stop bit (0 =
; framing error). A commander checks its own bytes (bit errors) and receives
; the responder's bytes the same way. The host computes PID parity and the
; checksum.
    set pins, 1
    set pindirs, 1           ; TXD driven, recessive
.wrap_target
next:
    pull
    out x, 1
    jmp !x, nb
    set pins, 0              ; break
    mov deadline, null
    set x, 26
brk:
    wait 1 deadline+         ; (the first release is immediate)
    jmp x--, brk             ; 26 half bits = 13 bits
    set pins, 1              ; break delimiter, 1 bit
    wait 1 deadline+
    wait 1 deadline+
nb:
    out x, 1
    jmp !x, tx
    wait 0 pin 0             ; receive: the other node's start bit
    mov deadline, null
    jmp rd
tx:
    mov deadline, null
    set pins, 0              ; start bit
rd:
    wait 1 deadline+         ; immediate: D = start + 1/2 bit
    wait 1 deadline+         ; middle of the start bit
    set x, 7
bit:
    wait 1 deadline+         ; bit start
    out pins, 1
    wait 1 deadline+         ; bit middle
    in pins, 1
    jmp x--, bit
    wait 1 deadline+
    set pins, 1              ; stop bit
    wait 1 deadline+
    in pins, 1               ; stop bit: 0 = framing error
    in null, 23
    push
    wait 1 deadline+         ; end of the stop bit
