; SPI mode 0, MSB first. GPIO0 = MOSI, GPIO1 = SCK (side-set), GPIO2 = MISO.
; Each SCK half-period is 4 clks: 6.25 MHz at 50 MHz.
.side_set 1
.timing half, half, 8, 8
    set pindirs, 3   side 0
.wrap_target
half:
    out pins, 1      side 0 [3]   ; MOSI changes while SCK is low
    in pins, 1       side 1 [3]   ; sample MISO on the rising edge
.wrap
