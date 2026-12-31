; PS/2 device (keyboard/mouse emulation), R30.
;
; Pins (open drain: out values stay 0, pindir 1 pulls low, pindir 0 releases):
;   DATA = GPIO0 (uio[0]): OUT/SET window, IN_BASE
;   CLK  = GPIO1 (uio[1]): side-set on pindirs, JMP_PIN
; PATMASK = 0b11, PATVAL = 0b10 (CLK high, DATA low = host request-to-send).
; EXECCTRL.STATUS_SEL = 0 (TX), STATUS_N = 1: `mov x, status` is ~0 when the
; TX FIFO is empty.
; CRCCFG = W 1, LSB, source IN; CRCPOLY = 1 (R13 parity: CRC = XOR of bits).
; PERIOD = 1000 clks = a quarter of the 80 us bit: 12.5 kHz clock, CLK low
; 40 us and high 40 us. The device changes DATA 20 us after CLK rises (>= 5 us
; before the next fall).
;
; Host words:
;   TX: [7:0] byte to send (start, 8 data LSB first, odd parity, stop).
;   RX: [7:0] byte received from the host, [8] its parity bit. Only frames
;       with good parity are pushed and ACKed.
;
; Inhibit: CLK is checked one quarter after every release (clocks 1-10).
; If the host holds CLK low, the device releases DATA and goes back to idle.
; The byte stays pending (OSR not empty) and is resent in full once the bus has
; been idle (CLK and DATA high) for 4 quarters (80 us >= 50 us). A host
; request-to-send is served first.
.side_set 1 opt pindirs
.assume period=1000
.timing txbit, txbit, 4000, 4000
.timing rxbit, rxbit, 4000, 4000
.wrap_target
idle:
    set pindirs, 0               ; release DATA (also the abort path)
    jmp pattern, rx              ; host request-to-send
    jmp !osre, retry             ; an inhibited byte is pending
    mov x, status
    jmp !x, newbyte              ; TX FIFO not empty
.wrap
newbyte:
    pull
    mov y, osr                   ; keep the byte for retries
retry:
    mov crc, null                ; parity of the 8 data bits
    in y, 8
    mov x, ~crc                  ; x[0] = odd parity bit, x[31:1] = 1
    in x, 8                      ; ISR = data | parity << 8 | ones above
    in x, 8
    in x, 8
    mov osr, ~isr                ; pindir bits: ~data, ~parity, 0 (stop)
    mov deadline, null
    set x, 3                     ; bus must be idle for 4 quarters
chk:
    wait 1 deadline+
    jmp pattern, rx
    jmp pin, chkok
    jmp idle                     ; CLK low: inhibited, keep waiting
chkok:
    jmp x--, chk
    set pindirs, 1               ; start bit
    wait 1 deadline+
    set x, 9                     ; clocks 1-10; after each, the next bit
txbit:
    wait 1 deadline+   side 1    ; CLK low
    wait 1 deadline+
    wait 1 deadline+   side 0    ; CLK released
    jmp pin, txok                ; still low: host inhibit -> abort
    jmp idle
txok:
    out pindirs, 1               ; D0..D7, parity, stop
    wait 1 deadline+
    jmp x--, txbit
    wait 1 deadline+   side 1    ; clock 11 (stop bit)
    wait 1 deadline+
    wait 1 deadline+   side 0
    out null, 32                 ; byte done: OSR empty, nothing pending
    jmp idle
rx:
    mov crc, null
    set x, 8                     ; D0..D7 and parity
    mov deadline, null
    wait 1 deadline+
    wait 1 deadline+             ; first clock one quarter after the RTS
rxbit:
    wait 1 deadline+   side 1    ; CLK low: the host changes DATA
    wait 1 deadline+
    wait 1 deadline+   side 0    ; CLK high
    in pins, 1                   ; sample mid-high
    wait 1 deadline+
    jmp x--, rxbit
    in null, 8                   ; right-align (IN <= 8 bits with the CRC on)
    in null, 8
    in null, 7
    wait 1 deadline+   side 1    ; clock 10 (stop bit)
    wait 1 deadline+
    wait 1 deadline+   side 0
    mov x, crc                   ; 1 = odd parity good
    jmp !x, noack
    set pindirs, 1               ; ACK: DATA low through clock 11
noack:
    wait 1 deadline+
    wait 1 deadline+   side 1    ; clock 11 (ACK)
    wait 1 deadline+
    set pindirs, 0     side 0    ; release CLK and DATA
    jmp !x, idle                 ; bad parity: not pushed
    push
    jmp idle
