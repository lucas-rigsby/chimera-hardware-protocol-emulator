; SDI-12 sensor (device) side: break detect, receive one command up to '!',
; then send the host's response. 1200 baud, 7 data bits, even parity, 1 stop,
; LSB first, inverted logic (marking = low, spacing = high).
;
; Pins (tri-state, like a sensor's line driver; the line idles low = marking):
;   DATA = GPIO0  (SET and OUT window, count 1; IN_BASE; JMP_PIN)
; PERIOD = 20833.33 clks = half a bit (1/2400 s) at 50 MHz. CLKDIV 1.
; SHIFTCTRL: IN right, OUT right (LSB first), no autopush.
; CRCCFG = 0x40 (W=1, LSB, source IN), CRCPOLY = 1: the parity bit.
;
; Break: 24 consecutive half-bit samples of spacing (>= 9.6 ms; SDI-12 needs
; >= 12 ms to be detected and < 6.5 ms ignored). Marking after the break, then
; characters: each is sampled at bit centers from its start edge.
; RX word per character (bits as on the wire, so inverted):
;   [6:0] ~char, [7] ~parity bit, [8] parity error (1 = bad).
; After '!' (with good parity) the sensor drives marking for 22 half bits from
; the end of the parity bit (10.5 bits = 8.75 ms after the stop bit; >= 8.33 ms),
; then sends the host's response words:
;   [6:0] char, [8] last character. Parity is computed here.
;   A first word of 0 means "not addressed": the sensor stays silent. The host
;   must answer within about 8 ms of the '!' (before the marking period ends).
; After the last stop bit it releases the line and waits for the next break.
.assume period=50e6/2400
.timing start, start, 416664, 416668; one character = 10 bits of 41666.7 clks
    set pins, 0                  ; driven value for marking
.wrap_target
idle:
    set pindirs, 0               ; release the line
    wait 1 pin 0                 ; spacing starts
    mov deadline, null
    set x, 23
brk:
    wait 1 deadline+             ; every half bit
    jmp pin, brk_hi
    jmp idle                     ; marking again: not a break
brk_hi:
    jmp x--, brk
rxc:
    wait 0 pin 0                 ; marking: after the break, or the stop bit
    wait 1 pin 0                 ; start bit (spacing = high)
    mov deadline, null
    wait 1 deadline+             ; D = edge + 1/2 bit
    wait 1 deadline+             ; center of the start bit
    mov crc, null
    set x, 7                     ; 7 data bits + parity
rbit:
    wait 1 deadline+
    wait 1 deadline+
    in pins, 1                   ; bit center
    jmp x--, rbit
    mov x, crc                   ; parity of the 8 wire bits: 0 when even
    in x, 1
    in null, 8                   ; align to bit 0 (n <= 8 per IN, R13)
    in null, 8
    in null, 7
    mov x, isr
    push
    set y, 0xDE                  ; '!' on the wire with good parity: ~0x21 | 1 << 7
    jmp x!=y, rxc
    pull                         ; the host's first response word
    mov x, osr
    jmp !x, idle                 ; 0: not addressed, stay silent
    wait 0 pin 0                 ; the datalogger's stop bit
    set pindirs, 1               ; drive marking
    set x, 21
mark:
    wait 1 deadline+
    jmp x--, mark
txc:
    mov crc, null
    in osr, 7                    ; CRC = parity of the character
    mov osr, ~osr                ; inverted logic on the wire
    wait 1 deadline+
    wait 1 deadline+
start:
    set pins, 1                  ; start bit (spacing)
    set x, 6
tbit:
    wait 1 deadline+
    wait 1 deadline+
    out pins, 1                  ; data bit
    jmp x--, tbit
    wait 1 deadline+
    wait 1 deadline+
    mov pins, ~crc               ; even parity bit
    wait 1 deadline+
    wait 1 deadline+
    set pins, 0                  ; stop bit (marking)
    out null, 1
    out x, 1                     ; x = !last
    jmp !x, fin
    pull                         ; next character
    jmp txc
fin:
    wait 1 deadline+
    wait 1 deadline+             ; end of the last stop bit
.wrap
