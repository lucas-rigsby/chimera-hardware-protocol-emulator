; 1-Wire controller (bus master), standard speed: reset/presence and byte
; "touch" (write 8 time slots, sample each one), with the R13 CRC unit running
; Dallas/Maxim CRC-8 over every sampled bit.
;
; Pins (open drain: the pin value stays 0, pindir 1 pulls low, pindir 0 releases;
; the bus pull-up makes it high):
;   DQ = GPIO0  (SET and OUT window, IN_BASE)
; CLKDIV = 50: one slot = 1 us at 50 MHz. No PERIOD.
; SHIFTCTRL: OUT right (LSB first), IN right, autopush at 8 bits.
; CRCCFG = 0x47 (W=8, LSB rule, source IN), CRCPOLY = 0x8C (CRC-8/MAXIM).
;
; Host TX words (LSB first):
;   [0]    R: reset pulse, then presence detect. RX gets one word: bit 31 = DQ
;          sampled 70 us after release (0 = a device answered). Clears CRCVAL.
;   [1]    C: push CRCVAL (RX word, bits 7:0), then clear it. No bus activity.
;   [9:2]  byte to touch, LSB first (used when R = C = 0). A read is a touch of
;          0xFF. RX gets the 8 sampled bits in bits 31:24 (autopush).
;
; Timing (us): reset low 482, presence sample at release + 70, reset high 488.
; Time slot 71: low 6, then released (bit 1) or held to 60 (bit 0), sample at 13,
; released 60-71 (recovery). Write-1 low 6 (1-15), write-0 low 60 (60-120),
; slot 71 (60-120), sample 13 (< 15).
.assume clkdiv=50
.timing bit, bit, 3548, 3552      ; 71 us, to one turn
    set pins, 0                  ; open drain: the driven value is always 0
    wait 1 pin 0                 ; synchronizer resets to 0: wait for the idle-high bus
.wrap_target
next:
    pull
    mov osr, ~osr                ; inverted: out pindirs pulls low for 0 bits
    out x, 1                     ; x = !R
    jmp !x, reset
    out x, 1                     ; x = !C
    jmp !x, report
    set y, 7
bit:
    set pindirs, 1     [5]       ; t0: pull low for 6 us
    out pindirs, 1     [6]       ; t6: release for a 1, keep low for a 0
    in pins, 1         [31]      ; t13: sample (CRC and autopush on the 8th bit)
    nop                [14]      ; t45
    set pindirs, 0     [9]       ; t60: release; recovery until t70
    jmp y--, bit                 ; t70: slot = 71 us
.wrap
reset:
    set pindirs, 1               ; t0: reset pulse
    set x, 15
rlo:
    jmp x--, rlo       [29]      ; 16 x 30 us: low until t482
    set pindirs, 0     [31]      ; release
    nop                [31]
    nop                [5]
    in pins, 1                   ; release + 70 us: presence sample
    push
    mov crc, null
    set x, 12
rhi:
    jmp x--, rhi       [31]      ; high for 488 us in all
    jmp next
report:
    mov isr, crc
    push
    mov crc, null
    jmp next
