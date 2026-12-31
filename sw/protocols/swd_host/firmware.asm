; SWD host (probe), ARM ADIv5 SWD protocol version 1, SWCLK = 6.25 MHz at 50 MHz (R29).
;
; Pins:
;   SWCLK = GPIO0 (side-set, push-pull, high between commands)
;   SWDIO = GPIO1 (uio pin: OUT window, IN_BASE; pindir 1 drives it, 0 releases it)
; PINCTRL: out_base 1, out_count 1, set_base 0, set_count 2, in_base 1, side_base 0.
;   `set pindirs, 3` drives SWCLK and SWDIO; `set pindirs, 1` releases SWDIO.
;   `set pins, 2|0` puts 1|0 on SWDIO (side-set wins on SWCLK).
; SHIFTCTRL: OUT and IN shift right (SWD is LSB first), autopull at 32, no autopush.
; CRCCFG: width 1, LSB rule, POLY 1, source IN (R13 parity), so the CRC unit
;   computes the read-data parity. CLKDIV 1.
;
; One SWCLK cycle = falling edge, then rising edge, 4 clks each (8 clks per bit).
; The host changes SWDIO while SWCLK is low; the target samples on the rising
; edge. The target drives just after a rising edge; the host samples late in the
; next low phase, so before the next rising edge.
;
; Host TX words (bit 0 is consumed first):
;   Sequence: [0] = 1, [31:1] = N - 1, then ceil(N / 32) words of N SWDIO bits,
;     LSB first. Used for the line reset (>= 50 ones), the JTAG-to-SWD switch
;     0xE79E and idle cycles. Nothing is pushed.
;   Transfer: [0] = 0, [1] APnDP, [2] RnW, [3] A2, [4] A3,
;     [5] request parity (even, over [4:1]), [6] write-data parity (writes only).
;     A write is followed by one data word.
;     The firmware sends start(1), APnDP, RnW, A[3:2], parity, stop(0), park(1).
;     Then it does 1 turnaround cycle and reads the 3-bit ACK.
; Host RX words, per transfer:
;   read with ACK = OK: the data word, then a status word;
;   anything else: a status word only.
;   status: [30:28] ACK as on the wire (bit 28 first: OK = 1, WAIT = 2, FAULT = 4,
;           no reply = 7); [31] read parity error. Other bits 0.
; After an ACK other than OK there is no data phase: 1 turnaround cycle, then
; the host owns SWDIO again.
.side_set 1
.assume mode=fast
.timing hbit, hbit, 8, 8
.timing tbit, tbit, 8, 8
.timing wbit, wbit, 8, 8
.timing rbit, rbit, 8, 8
.timing dbit, dbit, 8, 8
.wrap_target
next:
    pull                side 1
    out x, 1            side 1
    jmp !x, xfer        side 1
    out x, 31           side 1        ; sequence: x = N - 1; next OUT autopulls
    set pindirs, 3      side 1
hbit:
    out pins, 1         side 0 [1]
    jmp x--, hbit       side 1 [1]
    jmp next            side 1
xfer:
    set pindirs, 3      side 1
    set pins, 2         side 0 [1]    ; start
    nop                 side 1 [1]
    out pins, 1         side 0 [1]    ; APnDP
    set x, 2            side 1 [1]
    mov pins, osr       side 0 [1]    ; RnW (kept in y below)
    out y, 1            side 1 [1]
rbit:
    out pins, 1         side 0 [1]    ; A2, A3, parity
    jmp x--, rbit       side 1 [1]
    set pins, 0         side 0 [1]    ; stop
    nop                 side 1 [1]
    set pins, 2         side 0 [1]    ; park
    nop                 side 1 [1]
    set pindirs, 1      side 0 [1]    ; turnaround: release SWDIO
    set x, 2            side 1 [1]
tbit:
    nop                 side 0 
    in pins, 1          side 0        ; ACK bit, late in the low phase
    jmp x--, tbit       side 1 [1]
    mov x, ::isr        side 1        ; x = ACK reversed: OK = 4
    jmp !y, write       side 1
    set y, 4            side 1
    jmp x!=y, notok     side 1
    mov osr, isr        side 1        ; read: keep the ACK
    mov crc, null       side 1
    set x, 31           side 1
dbit:
    nop                 side 0 
    in pins, 1          side 0        ; data, LSB first (fed to the CRC: parity)
    jmp x--, dbit       side 1 [1]
    push                side 1        ; data word
    nop                 side 0 
    in pins, 1          side 0        ; parity bit: CRC becomes 0 if even parity holds
    mov isr, osr        side 1 [1]    ; rising edge = turnaround back to the host
    mov x, crc          side 1        ; 1 = read parity error
    jmp status          side 1
write:
    set y, 4            side 1
    jmp x!=y, notok     side 1
    out y, 1            side 1        ; write-data parity
    pull                side 1        ; data word
    set pindirs, 3      side 0 [1]    ; turnaround cycle: the target let go at the last rise
    set x, 31           side 1 [1]
wbit:
    out pins, 1         side 0 [1]    ; data, LSB first
    jmp x--, wbit       side 1 [1]
    mov pins, y         side 0 [1]    ; parity; the side-1 slots below are its high phase
notok:
    set x, 0            side 1
status:
    in x, 1             side 1
    push                side 1
.wrap
