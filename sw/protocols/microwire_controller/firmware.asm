; Microwire controller (93C46-style serial EEPROM host), 1 MHz SK.
;
; Pins (push-pull outputs):
;   DI (to the device)   = GPIO0  (OUT window, count 1)
;   SK                   = GPIO1  (side-set, 1 bit, always applied)
;   CS (active high)     = GPIO2  (SET window base 0, count 3: set pins writes
;                                  DI = 0 and CS together; side-set wins on SK)
;   DO (from the device) = GPIO14 (IN_BASE)
; CLKDIV = 12.5: one slot = 0.25 us, 4 slots per SK cycle = 1 MHz (93C46: 1-2 MHz).
; SHIFTCTRL: OUT left (MSB first), IN left, no autopush.
;
; Host TX word:
;   [31:27] N-1, where N = SK clocks in this CS frame (2-32);
;   [26:0]  the DI bits, MSB first from bit 26 (start bit, opcode, address,
;           data; pad reads with zeros).
;   N-1 = 0 means a ready/busy status check instead: CS high, wait for DO = 1,
;           CS low.
; RX word: the N DO bits of the frame, the last one in bit 0 (sampled 1 slot
; after each SK rise, while SK is high). A status check returns 0xFFFFFFFF.
;
; Timing: SK high 0.5 us, low 0.5 us; DI changes 0.25 us before SK rises; CS
; high 0.5 us before the first SK rise; CS low >= 0.5 us between frames.
.side_set 1
.assume clkdiv=12.5
.timing bit, bit, 48, 52          ; 1 us, to one turn
    set pindirs, 7     side 0
    set pins, 0        side 0
.wrap_target
next:
    pull               side 0
    out x, 5           side 0    ; N-1
    jmp !x, status     side 0
    set pins, 4        side 0    ; CS high, DI low
bit:
    out pins, 1        side 0    ; DI for this clock
    nop                side 1    ; SK rises: the device samples DI
    in pins, 1         side 1    ; DO (changed by the device after the rise)
    jmp x--, bit       side 0
    set pins, 0        side 0 [1] ; CS low
    push               side 0
.wrap
status:
    set pins, 4        side 0    ; CS high: DO shows busy (0) or ready (1)
    wait 1 pin 0       side 0
    set pins, 0        side 0 [1]
    mov isr, ~null     side 0
    push               side 0
    jmp next           side 0
