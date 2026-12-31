; DMX512 (ANSI E1.11) transmitter, 250 kbaud 8N2, LSB first, on GPIO8 (uo_out[2]).
;
; Pins:   OUT_BASE = SET_BASE = 8, one pin (to an RS-485 driver). Idles high (mark).
; Shift:  out_right = True (LSB first), pull_thresh = 32, no autopull.
; PERIOD: 200 clks = 4 us per bit at 50 MHz.
;
; Host words, per packet:
;   1. header: bits 31:24 start code (0 for dimmer data), bits 23:0 N = slot count (1-512);
;   2. ceil(N / 4) words of slot data, four slots per word, first slot in bits 7:0.
;
; Packet timing:
;   break      44 bits + 1 clk = 176.02 us   (E1.11 transmit: >= 92 us)
;   MAB         4 bits + 5 clks = 16.10 us   (E1.11 transmit: >= 12 us)
;   slot        11 bits = 44 us, then a 6 clk (120 ns) mark between slots, which
;               re-arms the deadline after `pull ifempty`. If the host is late,
;               the line just stays at mark (legal MTBS) instead of shortening a bit.
;   MBB         8 clks after the last slot, then the next header's break.
;   E1.11 also asks for >= 1204 us break to break: send N >= 24 slots (pad with
;   zeros), since a shorter packet is not stretched by the firmware.
.assume period=200
.timing brk_start, mab_start, 8800, 8804; break = 176 us, to one turn
.wrap_target
    set pins, 1             ; mark before break
    pull                    ; header
    out y, 24               ; y = N; the start code stays in OSR bits 7:0
    set x, 7
    mov deadline, x         ; D = now + 8: the wait below releases exactly at D (2- or 4-clk slots)
    set x, 43
    wait 1 deadline+
brk_start:
    set pins, 0             ; break
brk:
    wait 1 deadline+
    jmp x--, brk            ; 44 bit times
mab_start:
    set pins, 1             ; mark after break
    set x, 3
mab:
    wait 1 deadline+
    jmp x--, mab            ; 4 bit times, then the slot re-arm below
slot:
    pull ifempty            ; next 4 slots, only once OSR is used up (stalls at mark)
    set x, 7
    mov deadline, x         ; D = now + 8: the wait below releases exactly at D (2- or 4-clk slots)
    set x, 7
    wait 1 deadline+
start:
    set pins, 0             ; start bit
bit:
    wait 1 deadline+
    out pins, 1             ; data bit, LSB first
    jmp x--, bit
    wait 1 deadline+
    set pins, 1             ; stop bit 1
    wait 1 deadline+
    wait 1 deadline+        ; stop bit 2
    jmp y--, slot           ; start code + N slots
.wrap
