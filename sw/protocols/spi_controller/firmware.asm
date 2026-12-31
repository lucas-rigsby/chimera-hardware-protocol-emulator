; SPI mode 0, MSB first. GPIO0 = MOSI, GPIO1 = SCK (side-set), GPIO2 = MISO.
; Each SCK half-period is 4 clks: 2 slots (D = 1), or 1 slot of 4 clks (D = 0): 6.25 MHz at 50 MHz.
.define D 1
.side_set 1
.assume mode=fast
.timing half, half, 8, 8
    set pindirs, 3   side 0
.wrap_target
half:
    out pins, 1      side 0 [D]   ; MOSI changes while SCK is low
    in pins, 1       side 1 [D]   ; sample MISO on the rising edge
.wrap
