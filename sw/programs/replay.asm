; replay.asm -- R37 replay: drive recorded pin states at their recorded times.
;
; DMEM word 0 is a header: number of changes - 1. Then two words per change,
; as written by record.asm: delta, then pin state.
;
; Each change advances the deadline by its delta (`out deadline+`), so replay
; time is the running sum of recorded deltas: there is no accumulated drift
; (R12, R37). The loop is 4 instructions, which sets K = 4 turns:
; 16 clks, or 8 in fast mode.
;
; Host setup (see sw/iss/iss.py record_replay):
;   PINCTRL   = OUT_BASE/OUT_COUNT: the output pins that replay bits 0..n-1
;   SHIFTCTRL = AUTOPULL | OUT right | pull threshold 19 | DMEM_PULL
;               (threshold 19: after `out ..., 32` or `out pins, 19` the next
;               OUT autopulls a fresh word)
;   DMEM_MAP  = the banks holding the recording, owned by this engine
;   DPTR      = header address (0)
;   GPIO_OWN  = this engine owns the output pins

    mov pindirs, ~null          ; drive every pin in the OUT window
    out x, 32                   ; autopull the header: change count - 1
    mov deadline, null          ; replay time origin
loop:
    out deadline+, 32           ; autopull the delta; D += delta
    wait 1 deadline             ; the first turn at or after the recorded time
    out pins, 19                ; autopull the state and drive it
    jmp x--, loop
end:
    jmp end
