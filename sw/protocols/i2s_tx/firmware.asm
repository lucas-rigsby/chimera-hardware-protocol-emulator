; I2S (Philips) transmitter, stereo, from the TX FIFO.
;   SD    = GPIO8  (uo_out[2], OUT window)
;   BCLK  = GPIO9  (uo_out[3], side-set bit 0)
;   WS    = GPIO10 (uo_out[4], side-set bit 1): 0 = left, 1 = right
; PERIOD = half a BCLK. 48 kHz with 32-bit slots (BCLK = 64 fs = 3.072 MHz):
; 50e6 / 6.144e6 = 8.138 clks = 8 + 35/256. 48 kHz with 16-bit slots: 16 + 71/256.
; SHIFTCTRL: autopull, OUT shifts left, PULL_THRESH = slot width (16 or 32).
;
; Host words:
;   first word after enable: slot width - 2 (30 for 32-bit slots, 14 for 16-bit).
;   then samples, left first, alternating; MSB first and left-justified:
;   32-bit slots carry 24-bit audio in [31:8] (or 32-bit audio), 16-bit slots
;   carry 16-bit audio in [31:16].
; SD changes on BCLK falling edges and the receiver samples on rising edges. WS
; changes one BCLK before the MSB, together with the previous word's LSB. A
; lead-in BCLK with WS low comes before the first left word.
; If the TX FIFO runs dry, the engine stalls with BCLK low until the next word.
.side_set 2
.assume period=50e6/6.144e6
.timing left, left, 16, 20        ; one BCLK = 16.3 clks, to one turn; 32-bit slots, 48 kHz
    pull                side 0
    mov y, osr          side 0           ; slot width - 2
    out null, 32        side 0           ; empty the OSR: the next OUT autopulls
    mov deadline, null  side 0           ; D = now + 1 (v4): the next clk, when the WAIT runs
    wait 1 deadline+    side 0           ; lead-in: WS low, SD low
    mov x, y            side 1
.wrap_target
left:
    wait 1 deadline+    side 1
    out pins, 1         side 0           ; BCLK falls, next left bit
    wait 1 deadline+    side 0
    jmp x--, left       side 1           ; BCLK rises
    wait 1 deadline+    side 1
    out pins, 1         side 2           ; left LSB; WS -> right
    wait 1 deadline+    side 2
    mov x, y            side 3
right:
    wait 1 deadline+    side 3
    out pins, 1         side 2
    wait 1 deadline+    side 2
    jmp x--, right      side 3
    wait 1 deadline+    side 3
    out pins, 1         side 0           ; right LSB; WS -> left
    wait 1 deadline+    side 0
    mov x, y            side 1
.wrap
