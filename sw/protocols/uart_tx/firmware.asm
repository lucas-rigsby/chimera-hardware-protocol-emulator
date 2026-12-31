; UART TX, 8N1, LSB first, on GPIO8 (uo_out[2]).
; PERIOD = 434 + 7/256 clks per bit at 50 MHz = 115 200 baud.
.assume period=50e6/115200
.timing start, stop, 3904, 3908   ; start bit to stop bit = 9 periods = 3906.2 clks
    set pins, 1              ; idle high
    set y, 7                 ; arm 8 clks ahead (D = now + 1 + y): the first wait lands on D with 2- or 4-clk slots
.wrap_target
    pull                     ; next byte from the host
    mov deadline, y          ; D = now + 8
    set x, 7
    wait 1 deadline+         ; releases exactly at D; D += PERIOD
start:
    set pins, 0              ; start bit
bit:
    wait 1 deadline+         ; end of the previous bit, to the clk
    out pins, 1              ; data bit
    jmp x--, bit
    wait 1 deadline+
stop:
    set pins, 1              ; stop bit
    wait 1 deadline+         ; hold the stop bit for one period
.wrap
