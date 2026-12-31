; MIDI OUT on GPIO8 (uo_out[2]): UART 8N1, LSB first, at 31 250 baud.
; PERIOD = 1600 clks exactly at 50 MHz (32 us per bit).
;
; Host word = one MIDI message (OUT shifts right):
;   [7:0]   number of bytes, 1-3 (0 sends nothing)
;   [15:8]  first byte (status, or a data byte under running status)
;   [23:16] second byte
;   [31:24] third byte
; The bytes of a message go out back to back, every edge on the 1600-clk grid;
; a 4-deep TX FIFO holds 4 messages.
.assume period=1600
.timing bit, bit, 1600, 1600
    set pins, 1              ; idle high
.wrap_target
msg:
    pull
    out y, 8                 ; byte count n
    jmp y--, go              ; Y = n - 1 bytes after this one
    jmp msg
go:
    mov deadline, null       ; D = now + 1 (v4): the next clk, when the WAIT runs
byte:
    wait 1 deadline+         ; end of the previous stop bit (or now)
start:
    set pins, 0              ; start bit
    set x, 7
bit:
    wait 1 deadline+
    out pins, 1              ; data bit
    jmp x--, bit
    wait 1 deadline+
stop:
    set pins, 1              ; stop bit
    jmp y--, byte
    wait 1 deadline+         ; stop bit ends
.wrap
