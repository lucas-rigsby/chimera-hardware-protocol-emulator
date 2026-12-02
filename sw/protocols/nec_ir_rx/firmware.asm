; NEC IR receiver: decodes the demodulated output of an IR receiver module
; (active low: 0 = burst) on GPIO14 (ui_in[3]).
; No PERIOD: every interval is measured from an edge with D := now + k*T.
;
; Host words:
;   TX, once after enable: T = 84375 (1.6875 ms at 50 MHz), the decision point
;   between a "0" space (0.5625 ms) and a "1" space (1.6875 ms) after a mark.
;   It stays in the OSR (never shifted), so `mov deadline+, osr` adds T.
;   RX: one word per frame, bits in the order received (IN shifts right), so
;   [7:0] address, [15:8] ~address, [23:16] command, [31:24] ~command.
;   A repeat code pushes 0 (a valid NEC frame is never 0).
;
; Checks: an AGC mark must be >= 4T = 6.75 ms (nominal 9 ms); the space after it
; is a repeat if the next mark comes within 2T = 3.375 ms (nominal 2.25 ms),
; else a frame (nominal 4.5 ms). A bit is 1 when the next mark does not start
; within T of the start of its own mark (nominal: 1.125 ms for 0, 2.25 ms for 1).
    pull                     ; OSR = T
    mov x, ~null             ; X = all ones: the source of a 1 bit
    wait 1 pin 0             ; idle high (the synchronizer resets to 0)
.wrap_target
idle:
    wait 0 pin 0             ; a mark starts
    mov deadline, null
    mov deadline+, osr
    mov deadline+, osr
    mov deadline+, osr
    mov deadline+, osr       ; D = start + 6.75 ms
    wait 1 pin 0, timeout    ; ends early: noise, not an AGC burst
    jmp timeout, agc
    jmp idle
agc:
    wait 1 pin 0             ; end of the 9 ms burst
    mov deadline, null
    mov deadline+, osr
    mov deadline+, osr       ; D = end + 3.375 ms
    wait 0 pin 0, timeout
    jmp timeout, frame
    mov isr, null            ; repeat code (space 2.25 ms)
    push
    wait 1 pin 0             ; end of its stop burst
    jmp idle
frame:
    wait 0 pin 0             ; first data mark (space 4.5 ms)
    set y, 31
bit:
    mov deadline, null
    mov deadline+, osr       ; D = mark start + 1.6875 ms
    wait 1 pin 0             ; end of the mark
    wait 0 pin 0, timeout    ; next mark: at 1.125 ms ("0") or 2.25 ms ("1")
    jmp timeout, one
    in null, 1
    jmp y--, bit
    jmp done
one:
    in x, 1
    wait 0 pin 0             ; the late mark
    jmp y--, bit
done:
    push                     ; the 32nd bit ended at the stop burst
    wait 1 pin 0             ; end of the stop burst
.wrap
