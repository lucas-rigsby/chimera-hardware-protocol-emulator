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
.timing lead, lead, 6, 7             ; edge to edge at 4 MHz
    set y, CPHA
    mov x, ~null                     ; reply when the TX FIFO is empty
done:                                ; wait for CS# high, watching every change
    wait 1 change                    ; (keeps SNAP = the bus state)
    jmp pin, idle
    jmp done
idle:                                ; CS# is high and SNAP has seen it
    mov isr, null      side 0        ; release MISO, drop any partial word
    jmp !y, idle0
; ---------------------------------------------------- CPHA 1
idle1:
    wait 0 gpio 6                    ; selected
    pull noblock       side 1        ; reply word; drive MISO
    wait 1 change                    ; the CS# fall itself: SNAP := bus
lead1:
    wait 1 change                    ; leading edge: shift
    out pins, 1
    jmp pin, idle                    ; it was CS# rising
    wait 1 change                    ; trailing edge: sample
    in pins, 1
    jmp pin, idle
    jmp !osre, lead1
    jmp done
; ---------------------------------------------------- CPHA 0
idle0:
    wait 0 gpio 6                    ; selected
    pull noblock       side 1        ; reply word; drive MISO
    out pins, 1                      ; first bit before the first edge
    wait 1 change                    ; the CS# fall itself: SNAP := bus
lead0:
    wait 1 change                    ; leading edge: sample
    jmp pin, idle
    in pins, 1
    jmp !osre, trail0                ; bits left to send
    jmp done
trail0:
    wait 1 change                    ; trailing edge: shift
    out pins, 1
    jmp pin, idle
    jmp lead0
