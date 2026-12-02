; SPI controller, modes 0-3, 8-32-bit words, MSB first, CS# under program
; control (R16).
;
; Pins: MOSI = GPIO0 (OUT window), SCK = GPIO1 (side-set), MISO = GPIO2
;       (IN_BASE), CS# = GPIO3. SET window = GPIO0-3 (MOSI, SCK, CS# outputs).
; Build defines (side-set values of SCK):
;   IDLE = CPOL;  PH_A / PH_B = SCK level in the first / second half of a bit:
;   CPHA 0: PH_A = CPOL,   PH_B = 1-CPOL  (MOSI set while SCK idles, sample on
;                                          the leading edge)
;   CPHA 1: PH_A = 1-CPOL, PH_B = CPOL    (MOSI set at the leading edge, sample
;                                          on the trailing edge)
; Word size N = 8..32: PULL_THRESH = PUSH_THRESH = N, autopush on, both shifts
; left. EXECCTRL: STATUS_SEL = 0 (TX), STATUS_N = 1 (status = TX FIFO empty).
;   TX word: left-justified (bit N-1 at bit 31).  RX word: N bits, right-aligned.
; CS#: falls 4 slots before the first edge, stays low while the TX FIFO has
; more words (back-to-back words share one CS# assertion), and rises 4 slots
; after the last edge once the TX FIFO is empty.
; SCK: one bit is 8 slots. CLKDIV 1.0 = 6.25 MHz (each half period 4 clks);
; CLKDIV 6250 = 1 kHz.
; MISO is sampled from the pad 2 slots before the sampling edge reaches the
; pin (the 2-flop sync), i.e. >= 2 slots after the target's shift edge.
.side_set 1
.timing bit, bit, 8, 8
    set pins, 8        side IDLE     ; CS# high before it is enabled (no glitch)
    set pindirs, 11    side IDLE     ; MOSI, SCK, CS# outputs; MISO input
cs_off:
    set pins, 8        side IDLE [3] ; CS# high
    pull               side IDLE     ; first word of a transfer
    set pins, 0        side IDLE [3] ; CS# low; lead time
bit:
    out pins, 1        side PH_A [3]
    nop                side PH_B [1]
    in pins, 1         side PH_B     ; autopush after N bits
    jmp !osre, bit     side PH_B
    mov x, status      side IDLE     ; all ones if the TX FIFO is empty
    jmp x--, cs_off    side IDLE [3] ; nothing queued: lag, then CS# high
    pull               side IDLE
    jmp bit            side IDLE
