; JTAG controller (probe), IEEE 1149.1, TCK = 6.25 MHz at 50 MHz (R28).
;
; Pins:
;   TCK = GPIO0  (side-set, push-pull, idles high between commands)
;   TMS = GPIO1  (OUT window bit 0)
;   TDI = GPIO2  (OUT window bit 1)
;   TDO = GPIO14 (ui_in, IN_BASE)
; PINCTRL: out_base 1, out_count 2, set_base 0, set_count 3, in_base 14, side_base 0.
; SHIFTCTRL: OUT and IN shift right, autopull and autopush at 32. CLKDIV 1.
;
; Host TX words, one command at a time:
;   header:  N - 1, where N = 1..65535 is the number of TCK cycles
;   data:    ceil(N / 16) words of 16 (TMS, TDI) pairs, LSB first:
;            word bit 2k = TMS of cycle k, bit 2k+1 = TDI of cycle k
; Host RX words: TDO, one bit per TCK cycle, LSB = first cycle. Every 32 cycles
; push one full word. When the command ends, one more word is pushed holding the
; last N mod 32 bits in its top bits (word >> (32 - N mod 32)), or zero when
; N is a multiple of 32. So a command returns floor(N / 32) + 1 words.
;
; Timing: TMS/TDI change on the TCK falling edge. TDO is sampled at the
; rising edge: the 2-flop input synchronizer means `in pins` issued 1 clk
; after the rising edge reads the pad level at the edge. TCK low 4 clks,
; high 4 clks: 8 clks = 160 ns per bit. If a FIFO runs dry or fills up, TCK
; stretches, which JTAG allows (the TAP is static).
.side_set 1
.assume mode=fast
.timing bit, bit, 8, 8
    set pindirs, 7      side 1
cmd:
    pull                side 1        ; header
    out x, 32           side 1        ; x = N - 1 (the next OUT autopulls data)
.wrap_target
bit:
    out pins, 2         side 0        ; TCK falls; TMS and TDI change
    jmp x--, more       side 0
    nop                 side 1        ; last cycle
    in pins, 1          side 1
    push                side 1        ; final (partial or empty) TDO word
    jmp cmd             side 1
more:
    nop                 side 1        ; TCK rises
    in pins, 1          side 1        ; TDO as it was at the rising edge; wraps to bit
.wrap
