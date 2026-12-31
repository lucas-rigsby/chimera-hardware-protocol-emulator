; UART RX, 8N1, LSB first, 9600 to 3 000 000 baud, framing-error flag (R15).
;
; Pin: RX = GPIO14 (ui_in[3]); IN_BASE = 14, JMP_PIN = 14.
; PERIOD = 50e6 / baud clks (24.8 fixed point), e.g.
;   9600: 5208.33   115200: 434.03   1M: 50   3M: 16.67
; SHIFTCTRL: IN right shift, autopush at 32.
; Host TX word (once, at start): the start-edge to first-sample offset,
;   round(PERIOD / 2) - 3 clks with 2-clk slots, - 5 with 4-clk slots (the mean
;   delay from a deadline to the sample; the 2-flop sync delays edge and
;   samples equally).
; PATMASK = 1 << 14, PATVAL = 0: the match stamp dates the start edge.
; Host RX word per frame: [7:0] data, [8] framing error (stop bit sampled 0).
;
; Every bit is sampled at mid-bit by deadline (R12), timed from the start
; edge, so a +/-3 % baud mismatch moves the stop-bit sample by at most
; 9.5 * 3 % = 0.29 bit. A good stop bit goes straight back to hunting for the
; next start edge (3 clks), so back-to-back frames from a fast sender are
; fine even at 3 Mbaud. After a framing error it first waits for the line to
; return high (a break is one error, not a stream of 0x00 frames).
.assume period=50e6/115200
.timing bit, bit, 432, 436        ; one bit = 434.03 clks, to one turn
    pull
    mov y, osr                       ; start edge -> first-sample offset
.wrap_target
start:
    wait 0 gpio 14                   ; start bit edge
    mov deadline, ~since             ; the edge itself, dated by the R35 match stamp
    mov deadline+, y                 ; D = middle of the start bit
    set x, 7
    wait 1 deadline+                 ; D += PERIOD
bit:
    wait 1 deadline+                 ; middle of the data bit
    in pins, 1
    jmp x--, bit
    wait 1 deadline+                 ; middle of the stop bit
    jmp pin, good
    in x, 1                          ; X = 0xFFFFFFFF after the loop: flag = 1
    in null, 23                      ; [8:0] = flag, data; autopush
    wait 1 gpio 14                   ; line back high
    jmp start
good:
    in null, 24                      ; flag 0, data in [7:0]; autopush
.wrap
