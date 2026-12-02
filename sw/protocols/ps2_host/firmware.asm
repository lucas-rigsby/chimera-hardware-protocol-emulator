; PS/2 host, R31.
;
; Pins (open drain: out values stay 0, pindir 1 pulls low, pindir 0 releases):
;   DATA = GPIO0 (uio[0]): OUT/SET window, IN_BASE
;   CLK  = GPIO1 (uio[1]): side-set on pindirs; `wait pin 1` reads it
; PATMASK = 0b10, PATVAL = 0 (CLK low: a device frame is starting).
; EXECCTRL.STATUS_SEL = 0 (TX), STATUS_N = 1: `mov x, status` is ~0 when the
; TX FIFO is empty.
; CRCCFG = W 1, LSB, source IN; CRCPOLY = 1 (R13 parity: CRC = XOR of bits).
; PERIOD = 6000 clks = 120 us: the inhibit time (>= 100 us).
;
; The device generates the clock (10-16.7 kHz). The host samples DATA on each
; CLK falling edge (device to host) and changes DATA after each falling edge
; (host to device).
;
; Host words:
;   TX: [7:0] byte to send to the device.
;   RX, device frame:  [7:0] data, [8] parity bit as received,
;                      [9] parity error, [10] start bit was 1, [11] stop bit was 0.
;                      Bits [11:9] = 0 is a clean frame.
;   RX, send result:   0x7FFFFFFF = the device ACKed, 0xFFFFFFFF = no ACK.
.side_set 1 opt pindirs
    wait 1 pin 1                 ; once: the input synchronizer resets to 0
.wrap_target
idle:
    jmp pattern, rx              ; CLK low: device start bit
    mov x, status
    jmp !x, send                 ; TX FIFO not empty
.wrap
rx:
    mov y, pins                  ; y[0] = start bit (sampled at its fall)
    mov crc, null
    set x, 8                     ; D0..D7 and parity
rbit:
    wait 1 pin 1
    wait 0 pin 1                 ; falling edge
    in pins, 1
    jmp x--, rbit
    mov x, ~crc                  ; x[0] = 1 if parity is wrong
    in x, 1
    in y, 1
    wait 1 pin 1
    wait 0 pin 1                 ; 11th falling edge: stop bit
    mov x, ~pins                 ; x[0] = 1 if the stop bit is 0
    in x, 1
    in null, 8                   ; right-align 12 bits (IN <= 8 bits with the CRC on)
    in null, 8
    in null, 4
    push
    wait 1 pin 1
    jmp idle
send:
    pull
    mov crc, null                ; parity of the 8 data bits
    in osr, 8
    mov x, ~crc                  ; x[0] = odd parity bit, x[31:1] = 1
    in x, 8                      ; ISR = data | parity << 8 | ones above
    in x, 8
    in x, 8
    mov osr, ~isr                ; pindir bits: ~data, ~parity, 0 (stop)
    mov deadline, null
    wait 1 deadline+   side 1    ; inhibit: CLK low (arms D = now + PERIOD)
    wait 1 deadline+             ; 120 us
    set pindirs, 1               ; DATA low: start bit, request-to-send
    set x, 9           side 0    ; release CLK
tbit:
    wait 1 pin 1
    wait 0 pin 1                 ; device clock falls: next bit
    out pindirs, 1               ; D0..D7, parity, stop (released)
    jmp x--, tbit
    wait 1 pin 1
    wait 0 pin 1                 ; 11th falling edge: ACK bit
    mov isr, ~null
    in pins, 1                   ; bit 31 = DATA: 0 is ACK
    push
    wait 1 pin 1
    wait 1 pin 0                 ; device released CLK and DATA
    jmp idle
