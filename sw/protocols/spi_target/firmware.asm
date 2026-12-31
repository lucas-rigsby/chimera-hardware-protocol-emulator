; SPI target, modes 0-3, SCK <= 4 MHz, CS#-framed, MSB first (R17).
;
; Pins: MOSI = GPIO4 (IN_BASE), SCK = GPIO5, CS# = GPIO6 (JMP_PIN), all inputs;
;       MISO = GPIO7 (OUT window; side-set on pindirs drives it only while
;       selected, so it is released whenever CS# is high).
; PATMASK = SCK | CS# = 0x60. `wait 1 change` then wakes on every SCK edge and
; on CS# changes, so the code is the same for CPOL 0 and 1 (it counts edges
; from CS# falling, while SCK is idle).
; Build define: CPHA (0 or 1), e.g. assemble(src, defines={"CPHA": 1}).
; No PERIOD or CLKDIV (the controller's SCK times everything).
;
; Word size N = 8..32: PULL_THRESH = PUSH_THRESH = N, autopush on, both
; shifts left. One N-bit word per CS# assertion.
;   TX word: the reply, left-justified (bit N-1 of the reply at bit 31). It is
;            pulled when CS# falls; if the TX FIFO is empty the reply is
;            0xFFFFFFFF.
;   RX word: the N bits received, right-aligned.
; CS# rising mid-word drops the partial word and resynchronizes.
;
; MISO timing at the pins (2-flop input sync, R10 output flop):
;   after a shift edge, MISO changes 4 clks (80 ns) later. At 4 MHz (half
;   period 6.25 clks) that leaves >= 2 clks (40 ns) before the sampling edge.
;   CPHA 0 first bit: MISO is valid 5 clks after CS# falls, so the controller
;   needs a CS# lead (setup) of >= 6 clks (120 ns) for 20 ns of MISO setup.
.side_set 1 opt pindirs
.assume mode=fast
.timing trail, trail, 12, 13         ; one bit at 4 MHz is 12.5 clks; the loop takes 12
    set y, CPHA
    mov x, ~null                     ; reply when the TX FIFO is empty
boot:                                ; wait for CS# high, watching every change
    wait 1 change                    ; (keeps SNAP = the bus state)
    jmp pin, idle
    jmp boot
idle:                                ; CS# is high
    mov isr, null      side 0        ; release MISO, drop any partial word
    wait 0 gpio 6                    ; selected
    pull noblock       side 1        ; reply word; drive MISO
    out pins, 1                      ; first bit (early for CPHA 1, which is legal)
    wait 1 change                    ; the CS# fall itself: SNAP := bus
    jmp !y, trail                    ; CPHA 0: the leading edge samples
    wait 1 change                    ; CPHA 1: leading edge, first bit already out
    jmp pin, idle
.wrap_target
trail:
    wait 1 change                    ; sampling edge
    in pins, 1
    jmp pin, idle                    ; it was CS# rising
    wait 1 change                    ; shifting edge
    out pins, 1
    jmp pin, idle
.wrap
