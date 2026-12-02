; UART RX, 8N1, LSB first, from GPIO14 (ui_in[3]).
; Samples each bit at its centre using deadlines (R12): no drift across the frame.
    pull                     ; host sends half a bit period (217 clks)
    mov y, osr
.wrap_target
    wait 0 gpio 14           ; falling edge of the start bit
    mov deadline, null       ; D = now + 1 (v4)
    mov deadline+, y         ; D = centre of the start bit
    set x, 7
    wait 1 deadline+         ; at the start-bit centre; D += PERIOD
bit:
    wait 1 deadline+         ; centre of the next data bit
    in pins, 1
    jmp x--, bit
    in null, 24              ; right-align the byte
    push
    wait 1 gpio 14           ; stop bit (line high)
.wrap
