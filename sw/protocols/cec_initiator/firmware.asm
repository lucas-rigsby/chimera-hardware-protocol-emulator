; HDMI-CEC initiator on GPIO0 (uio[0]), open drain on the single CEC wire:
; the pin value stays 0, pindir 1 pulls low, pindir 0 releases (pull-up idle).
; PERIOD = 7500 clks = 0.15 ms (unit u) at 50 MHz.
;
; Host word, one per block (OUT shifts left, PULL_THRESH = 11):
;   [31]    1 = send a start bit first (the header block of a frame)
;   [30:23] data byte, MSB first
;   [22]    EOM
;   [21]    must be 1: the initiator sends "1" in the ACK slot
; RX word per block (IN shifts left): the bus sampled at 1.05 ms in each of the
; 10 bits: [9:2] data read back (a mismatch = arbitration lost), [1] EOM,
; [0] ACK slot (directly addressed: 0 = ACK, 1 = NACK; broadcast: inverted).
;
; Timing (CEC 1.4 nominal): start bit low 3.75 ms (25u, spec 3.5-3.9), period
; 4.5 ms (30u); data bit period 2.4 ms (16u), low 0.6 ms (4u) for "1" or
; 1.5 ms (10u) for "0"; sample at 1.05 ms (7u).
; The host owns signal-free time before a frame and retries after a NACK.
.assume period=7500
.timing start_lo, start_hi, 187500, 187510    ; start bit low 3.75 ms
    set pins, 0
    set pindirs, 0           ; release
    wait 1 pin 0             ; bus idle (the synchronizer resets to 0)
.wrap_target
    pull
    out x, 1                 ; start flag
    jmp !x, bits
    mov deadline, null       ; D = now + 1 (v4): the next clk, when the WAIT runs
    wait 1 deadline+
start_lo:
    set pindirs, 1           ; start bit: low 25u
    set x, 24
st:
    wait 1 deadline+
    jmp x--, st
start_hi:
    set pindirs, 0           ; high 5u
    set x, 4
sh:
    wait 1 deadline+
    jmp x--, sh
bits:
    out y, 1
    set pindirs, 1           ; every bit starts low
    set x, 3
lo:
    wait 1 deadline+
    jmp x--, lo              ; 0.6 ms
    jmp !y, hold
    set pindirs, 0           ; "1": release
hold:
    set x, 2
s1:
    wait 1 deadline+
    jmp x--, s1              ; 1.05 ms
    in pins, 1               ; sample (ACK slot: the follower holds it low)
    set x, 2
s2:
    wait 1 deadline+
    jmp x--, s2              ; 1.5 ms
    set pindirs, 0           ; "0": release
    set x, 5
s3:
    wait 1 deadline+
    jmp x--, s3              ; 2.4 ms
    jmp !osre, bits          ; 10 bits after the start flag
    push
.wrap
