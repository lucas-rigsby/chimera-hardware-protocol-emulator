; HD44780 character-LCD controller, 4-bit parallel bus with busy-flag polling.
; Written after the rtl-freeze tag (R34).
;
; Pins (all bidirectional pads):
;   D4-D7 = GPIO0-3, RS = GPIO4, RW = GPIO5, E = GPIO6.
;   OUT window base 0, count 6. SET window base 0, count 7 (directions).
;   IN_BASE = 3 (D7, the busy flag). SIDE_BASE = 6 (E).
; CLKDIV = 4: one slot = 80 ns in both modes. SHIFTCTRL: IN left, OUT right.
; Timing meets the 2.7-4.5 V limits: E high 640 ns (>= 450), E cycle >= 1000 ns,
; address setup >= 80 ns (>= 60), hold 80 ns.
;
; Host words:
;   write a byte: [3:0] high nibble, [4] RS, [5] 0, [6] 1, [10:7] low nibble,
;                 [11] RS, [12] 0. The firmware then polls until the LCD is ready.
;   init nibble:  [3:0] nibble, [6] 0, [31:7] delay after it in clks. For the
;                 reset sequence, while the busy flag cannot be read yet.
.side_set 1
.assume clkdiv=4
.timing e1, e1_end, 32, 32        ; E high 640 ns
    set pindirs, 0x7F   side 0
.wrap_target
    pull                side 0
    out pins, 6         side 0        ; RW, RS, high nibble
e1:
    nop                 side 1 [7]
e1_end:
    out x, 1            side 0
    jmp x--, second     side 0
    out deadline, 25    side 0
    wait 1 deadline     side 0
    jmp next            side 0
second:
    out pins, 6         side 0 [2]    ; low nibble
    nop                 side 1 [7]
    set x, 0x20         side 0        ; hold the data after E falls
    set pindirs, 0x70   side 0        ; release D4-D7, then turn the LCD around
    mov pins, x         side 0 [2]    ; RS = 0, RW = 1
poll:
    mov isr, null       side 0
    nop                 side 1 [7]    ; high nibble: the busy flag is on D7
    in pins, 1          side 1
    mov x, isr          side 0 [4]
    nop                 side 1 [7]    ; low nibble (address counter), ignored
    jmp x--, poll       side 0 [3]    ; still busy
    mov pins, null      side 0 [1]    ; RW = 0: the LCD releases the bus
    set pindirs, 0x7F   side 0
next:
    nop                 side 0
.wrap
