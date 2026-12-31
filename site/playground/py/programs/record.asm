; record.asm -- R37 record: capture every change of the masked GPIO pins.
;
; Each change becomes two DMEM words:
;   word 2i+1: delta = clks since the previous change (32 bits, R35)
;   word 2i+2: GPIO0-18 state after the change
; A 32-bit delta covers gaps up to 2^32-1 clks (85.9 s at 50 MHz), so no
; keep-alive records are needed. (An earlier 13-bit packed format needed
; keep-alives, and a change landing just after one was stamped late: P14 caught
; it.)
;
; Host setup (see sw/iss/iss.py record_replay):
;   PATMASK   = pins to watch (bits of GPIO0-18)
;   PINCTRL   = IN_BASE 0 (so `in pins, 19` reads GPIO0-18 in place)
;   SHIFTCTRL = AUTOPUSH | IN left | push threshold 19 | DMEM_PUSH
;               (threshold 19: `in delta, 32` and `in pins, 19` each push one word)
;   DMEM_MAP  = the recording banks owned by this engine
;   DPTR      = 1 (word 0 is left for the replay header)
;
; The loop is 3 instructions, so changes must be at least 3 engine turns apart;
; replay's 4-instruction loop sets the overall K = 16 clks, 8 in fast mode (R37).

    mov y, delta                ; STAMP := now (first delta is from here)
.wrap_target
    wait 1 change               ; release on the first slot the masked pins differ
    in delta, 32                ; clks since the previous change -> DMEM
    in pins, 19                 ; GPIO0-18 state -> DMEM
.wrap
