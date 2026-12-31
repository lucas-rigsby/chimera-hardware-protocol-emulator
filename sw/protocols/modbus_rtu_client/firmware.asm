; Modbus RTU client (master) over RS-485, 8N2, LSB first: sends a request with
; its CRC-16, turns the bus around, and receives the reply. Written after the
; rtl-freeze tag (R34).
;
; Pins (push-pull outputs to an RS-485 transceiver):
;   TXD = GPIO8 (uo_out[2]), DE = GPIO9 (uo_out[3]), RXD = GPIO14 (ui_in[3]).
;   OUT window base 8, count 1. SET window base 8, count 2 (bit 0 TXD, bit 1 DE).
; PERIOD = 50e6 / baud clks; HALF = round(PERIOD / 2) (115 200 baud: 434.03, 217).
; SHIFTCTRL: IN right, OUT right, pull threshold 32.
; CRCCFG = 0x8F (W = 16, LSB rule, source OUT), CRCPOLY = 0xA001.
; PATMASK = 1 << 14, PATVAL = 0: the match stamp dates every falling edge of RXD.
;
; Host TX words, per transaction:
;   1. ceil((N + 1) / 4) words of bytes, first byte in bits 7:0: byte 0 is N + 1
;      (N = request length without its CRC, 1-254), then the N request bytes;
;   2. the response timeout in clks, from the end of the request;
;   3. the end-of-frame silence in clks, from the middle of a character's first
;      stop bit: 3.5 characters (1750 us above 19 200 baud) + 1.5 bits.
; Host RX words, per transaction:
;   one word per reply byte (bits 7:0, bits 31:8 = 0), then one status word with
;   bits 31:16 all ones: 0xFFFFFFFF = CRC good, 0xFFFF0000 with no bytes before
;   it = no reply, anything else = CRC error.
;
; The host must keep the TX FIFO fed during a request (4 bytes per word) and
; the RX FIFO drained. The 1.5-character gap inside a reply is not checked.
.define HALF 217
.assume period=50e6/115200
.timing de_on, first, 4, 440
.wrap_target
    set pins, 1             ; receive: DE low, TXD at mark
    pull
    out y, 8                ; characters to send - 1 (request + 2 CRC bytes)
    mov crc, ~null          ; seed 0xFFFF, after the count has passed through the unit
de_on:
    set pins, 3             ; drive the bus at mark for one bit time
    mov deadline, null
    wait 1 deadline+
first:
byte:
    set x, 1
    jmp x!=y, data          ; two characters left: they are the CRC, low byte first
    mov osr, crc
data:
    pull ifempty
    set x, 7
    wait 1 deadline+        ; end of the second stop bit
    set pins, 2             ; start bit
txbit:
    wait 1 deadline+
    out pins, 1
    jmp x--, txbit
    wait 1 deadline+
    set pins, 3             ; two stop bits
    wait 1 deadline+
    jmp y--, byte
    wait 1 deadline+
    set pins, 1             ; release the bus

    pull                    ; response timeout
    mov deadline, osr
    pull                    ; end-of-frame silence
    mov y, osr
    mov crc, ~null
listen:
    wait 0 gpio 14, timeout ; start bit, or silence
    jmp timeout, end
    mov deadline, ~since    ; the edge itself (R35)
    set x, HALF
    mov deadline+, x        ; middle of the start bit
    set x, 7
    wait 1 deadline+
rxbit:
    wait 1 deadline+
    in pins, 1
    jmp x--, rxbit
    wait 1 deadline+        ; middle of the first stop bit
    in null, 24
    mov osr, isr
    out null, 8             ; through the CRC unit
    push
    mov deadline, y         ; restart the silence timer
    wait 1 gpio 14          ; line at mark (a break is not a start bit)
    jmp listen
end:
    mov isr, ~crc           ; residue 0 = good
    push
.wrap
