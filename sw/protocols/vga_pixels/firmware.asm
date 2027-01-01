; VGA 640x480 at 60 Hz, picture half: 160 x 120 pixels, 1 bit each, every one drawn 4 x 4.
; Runs beside vga_sync on a second engine. Written after the rtl-freeze tag (R34).
;
; Pin (push-pull, 0 = black): VIDEO = GPIO10. OUT and SET windows base 10, count 1.
;     To a monitor: through 270 ohms to R, G and B together, each 75 ohms inside the monitor.
; PERIOD = one line, 1600 clks, as in vga_sync. CLKDIV = 4.
; SHIFTCTRL: OUT left, autopull, PULL_THRESH 32, DMEM_PULL.
;
; DMEM holds the picture, 5 words a row, leftmost pixel in bit 31, BOTTOM row first:
; word w of row r (0 = top) is at 5 * (119 - r) + w. The row pointer can then count down in
; Y, because the ISA can decrement a register but not add to one. The picture takes 600 words
; and a DMEM bank holds 512, so the engine owns both banks. The host can only change the picture while
; this engine is disabled (R7).
;
; The picture starts 35 lines and 144 pixel clocks after VSYNC falls, and ends 45 lines
; before the next picture.
.assume period=1600, clkdiv=4
.timing px0, px0, 8, 8          ; one picture pixel, on each of the four copies of a row
.timing px1, px1, 8, 8
.timing px2, px2, 8, 8
.timing px3, px3, 8, 8
    set y, 300                  ; the first pixel then comes 1 clk (half a VGA pixel) after its
                                ; ideal place; in fast mode 1 or 3, by the moment of enabling
    set x, 34                   ; 35 lines of vertical sync and back porch
    wait 1 irq 0                ; start with vga_sync, whenever the host enabled the two
    mov deadline, y
blank:
    wait 1 deadline+
    jmp x--, blank
    set y, 595                  ; the top row's first word
row:
    mov dptr, y
    wait 1 deadline+
    set x, 159
px0:
    out pins, 1                 ; 2 slots = 8 clks = 4 VGA pixels
    jmp x--, px0
    set pins, 0                 ; black outside the picture
    mov dptr, y
    wait 1 deadline+
    set x, 159
px1:
    out pins, 1                 ; 2 slots = 8 clks = 4 VGA pixels
    jmp x--, px1
    set pins, 0                 ; black outside the picture
    mov dptr, y
    wait 1 deadline+
    set x, 159
px2:
    out pins, 1                 ; 2 slots = 8 clks = 4 VGA pixels
    jmp x--, px2
    set pins, 0                 ; black outside the picture
    mov dptr, y
    wait 1 deadline+
    set x, 159
px3:
    out pins, 1                 ; 2 slots = 8 clks = 4 VGA pixels
    jmp x--, px3
    set pins, 0                 ; black outside the picture
    jmp !y, end                 ; that was the bottom row
    jmp y--, s1                 ; 5 words back: the next row down
s1: jmp y--, s2
s2: jmp y--, s3
s3: jmp y--, s4
s4: jmp y--, row
end:
    set x, 44                   ; 10 lines front porch, 2 sync, 33 back porch
    jmp blank
