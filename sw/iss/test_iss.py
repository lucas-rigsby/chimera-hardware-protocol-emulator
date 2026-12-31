"""Self-checks and generator sweep for the ISS (refmodel workflow steps 3-4).

Run: python3 sw/iss/test_iss.py   (or pytest sw/iss/test_iss.py)

These check the model against the spec's own rules (P9, P10, P11, R13) and
make sure the random generators reach every outcome class the spec names.
They are not RTL tests.
"""
from __future__ import annotations

import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from iss.iss import (DIRECTED, ENG_BASE, FAST_RV, SLOT_CLKS, Host, System,  # noqa: E402
                     boundary_engine_cfgs, check_encoding, crc_bits, crc_step, destuff_rx, rand_bits,
                     rand_engine_cfg, rand_word, stuff_tx)
from asm.asm import Program, assemble  # noqa: E402


def test_directed():
    for fn, want, why in DIRECTED:
        assert fn() == want, why


def check_stuffing_properties(n_iter=3000, seed=1):
    """P9: no N+1 equal line bits (identical mode); P10: destuff(stuff(x)) == x."""
    rng = random.Random(seed)
    classes = {"stuffed": 0, "unstuffed": 0, "ones_mode": 0}
    for _ in range(n_iter):
        ones = rng.random() < 0.3
        n = rng.randint(1 if ones else 2, 8)
        bits = rand_bits(rng, rng.randint(0, 64), p_one=rng.choice([0.0, 1.0, 0.5, rng.random()]))
        line = stuff_tx(bits, n, ones)
        data, err = destuff_rx(line, n, ones)
        assert data == bits and not err, (n, ones, bits)
        if not ones:
            run = 0
            for i, b in enumerate(line):
                run = run + 1 if i and b == line[i - 1] else 1
                assert run <= n, "P9"
        classes["stuffed" if len(line) > len(bits) else "unstuffed"] += 1
        classes["ones_mode"] += ones
    return classes


def test_stuff_error_detected(seed=2):
    """R23: a line with N+1 equal bits sets STUFFERR."""
    rng = random.Random(seed)
    for _ in range(500):
        n = rng.randint(2, 8)
        b = rng.randrange(2)
        _, err = destuff_rx([b] * (n + 1), n)
        assert err


def check_crc_rules(n_iter=2000, seed=3):
    """P11/R13: engine CRC (via OUT of 1-8 bits) equals the bit-serial rule."""
    rng = random.Random(seed)
    classes = {"lsb": 0, "msb": 0, "w1": 0, "w32": 0}
    for _ in range(n_iter // 20):
        w = rng.choice([1, 5, 15, 16, 32, rng.randint(1, 32)])
        msb = rng.random() < 0.5
        poly = rng.getrandbits(w)
        init = rng.getrandbits(w)
        n = rng.randint(1, 8)
        right = rng.random() < 0.5
        words = [rng.getrandbits(n) for _ in range(6)]
        # expected: bits in transmission order (§8)
        bits = []
        for d in words:
            bits += [(d >> i) & 1 for i in (range(n) if right else range(n - 1, -1, -1))]
        want = crc_bits(bits, poly, init, w, msb)
        s = System()
        h = Host(s)
        p = assemble(f"loop: pull\nout null, {n}\njmp loop")
        h.load(0, p, shiftctrl=(0x0C if right else 0x04))
        h.wr(ENG_BASE(0) + 6, (w - 1) | int(msb) << 5 | 2 << 6)
        h.wr(ENG_BASE(0) + 7, poly)
        h.wr(ENG_BASE(0) + 8, init)
        h.wr(0x00, 1)
        for d in words:
            # left shift takes OSR's top n bits
            s.host_tx_push(0, d if right else d << (32 - n))
            for _ in range(6 * SLOT_CLKS):
                s.step()
        assert s.eng[0].crc == want, (w, msb, n, right)
        classes["msb" if msb else "lsb"] += 1
        classes["w1"] += w == 1
        classes["w32"] += w == 32
    return classes


def test_encoding_generator(n_iter=20000, seed=4):
    rng = random.Random(seed)
    for _ in range(n_iter):
        check_encoding(rand_word(rng, 0, 63, side_bits=1, allow_pc=True))


def _rand_system(rng, cycles=400 * SLOT_CLKS):
    s = System()
    h = Host(s)
    # each engine owns its bank; wrap top = bank end so pc never leaves it
    for e in range(4):
        lo, hi = 64 * e, 64 * e + 63
        bias = rng.random() < 0.5
        words = [rand_word(rng, lo, hi, side_bits=1, stuff_bias=bias) for _ in range(64)]
        cfg = rand_engine_cfg(rng, lo, hi)
        cfg["execctrl"] = (cfg["execctrl"] & ~0xFFFF) | (cfg["execctrl"] & 0xFF) | hi << 8
        bottom = cfg["execctrl"] & 0xFF
        prog = Program(words=words, origin=lo, wrap_bottom=bottom, wrap_top=hi)
        h.load(e, prog, execctrl=cfg["execctrl"] & ~0xFFFF, shiftctrl=cfg["shiftctrl"],
               pinctrl=cfg["pinctrl"], clkdiv=cfg["clkdiv"])
        h.wr(ENG_BASE(e) + 4, bottom)
        h.wr(ENG_BASE(e) + 9, cfg["stuffctrl"])
        h.wr(ENG_BASE(e) + 10, cfg["patmask"])
        h.wr(ENG_BASE(e) + 11, cfg["patval"])
    h.own({i: rng.randrange(4) for i in range(19)})
    h.wr(0x0A, rng.randrange(2) | FAST_RV << 1)
    h.wr(0x09, rng.randrange(16) if rng.random() < 0.3 else 0)
    h.wr(0x00, 0x3 if FAST_RV else 0xF)       # R9: engines 2 and 3 are parked in fast mode
    for c in range(cycles):
        if rng.random() < 0.2:
            e = rng.randrange(4)
            if not (s.chain >> ((e - 1) % 4)) & 1:
                s.host_tx_push(e, rng.getrandbits(32))
        elif rng.random() < 0.2:
            e = rng.randrange(4)
            if not (s.chain >> e) & 1:
                s.host_rx_pop(e)
        s.step(ui_in=rng.getrandbits(8), uio_in=rng.getrandbits(8))
    return s


def sweep(n_systems=60, seed=5):
    """Run random 4-engine systems and report outcome-class coverage."""
    rng = random.Random(seed)
    total: dict[str, int] = {}
    for _ in range(n_systems):
        s = _rand_system(rng)
        for k, v in s.stats.items():
            total[k] = total.get(k, 0) + v
    return total


def check_record_replay_p14(n_traces=None, seed=6):
    """P14: replay(record(trace)) == trace shifted by a constant, to within one engine
    turn, for random legal traces. Default 100 traces for CI speed; `python3 sw/iss/test_iss.py --p14`
    runs the 1000 the spec asks for."""
    from iss.iss import rand_trace, record_replay, replay_error
    n_traces = n_traces or 100
    rng = random.Random(seed)
    worst = 0
    for i in range(n_traces):
        n_pins = rng.randint(1, 4)
        long_gaps = i % 10 == 0                         # a few traces have long gaps
        tr = rand_trace(rng, rng.randint(1, 25), n_pins=n_pins,
                        max_gap=12000 if long_gaps else 200)
        ins, outs = record_replay(tr, n_pins=n_pins)
        same, err = replay_error(ins, outs)
        assert same and err < SLOT_CLKS, (i, tr, ins, outs)
        worst = max(worst, err)
    return dict(traces=n_traces, worst_error_clks=worst)


def test_dmem_read_clk():
    """R36: a DMEM pull right after `mov dptr` completes on the engine's next turn; in
    fast mode, where a turn is 2 clks, it waits exactly one turn."""
    s = System()
    h = Host(s)
    for a in range(4):
        s.host_write_dmem(a, 0xA0 + a)
        s.step()
    p = assemble("mov dptr, null\npull\npull\nend: jmp end")
    h.load(0, p, shiftctrl=0x0C | 1 << 19)
    h.wr(0x00, 1)
    trace = []
    while s.eng[0].pc < 3:
        trace.append(s.eng[0].pc)
        s.step()
    assert trace.count(1) == (2 * SLOT_CLKS if FAST_RV else SLOT_CLKS), trace
    assert trace.count(2) == SLOT_CLKS, trace
    assert s.eng[0].osr == 0xA1 and s.eng[0].dptr == 2


REQUIRED_CLASSES = ["op0", "op1", "op2", "op3", "op4", "op5", "op6", "op7", "stall",
                    "delay_slot", "jmp_taken", "wrap", "autopush", "autopull", "push",
                    "pull", "push_drop", "wait_timeout", "tx_stuff", "rx_destuff",
                    "stufferr", "sideset"]


def test_sweep_coverage():
    total = sweep()
    missing = [k for k in REQUIRED_CLASSES if not total.get(k)]
    assert not missing, f"generator never reached: {missing}"


# ---------------------------------------------------------------- ISA v4 (2026-12-02)
def _run(src, cycles, **kw):
    s = System()
    h = Host(s)
    h.load(0, assemble(src), **kw)
    return s, h


def test_v4_deadline_first_interval_is_full_period():
    """isa §7: `mov deadline, null` arms D := CYCLE + 1, so the first
    `wait deadline+` interval is exactly PERIOD (v3 gave PERIOD - 1)."""
    s, h = _run("mov deadline, null\nloop: wait 1 deadline+\njmp loop", 0)
    h.wr(ENG_BASE(0) + 12, 100 << 8)                 # PERIOD = 100.0
    h.wr(0x00, 1)
    rel = []
    while len(rel) < 4:
        pc = s.eng[0].pc
        s.step()
        if pc == 1 and s.eng[0].pc == 2:
            rel.append(s.cycle)
    assert [b - a for a, b in zip(rel, rel[1:])] == [100, 100, 100]
    s2, h2 = _run("mov deadline, null\nloop: wait 1 deadline+\nset pins, 1\nend: jmp end", 0)
    h2.wr(ENG_BASE(0) + 12, 100 << 8)
    h2.wr(0x00, 1)
    arm = None
    for _ in range(50):
        pc = s2.eng[0].pc
        s2.step()
        if pc == 0 and s2.eng[0].pc == 1:
            arm = s2.cycle
        if pc == 1 and s2.eng[0].pc == 2:
            break
    assert s2.cycle - arm == SLOT_CLKS, "first release on the turn after the arm"


def test_v4_jmp_stuffed_tx():
    """isa §8: STUFFED marks the `out pins, 1` that drove a stuff bit, and
    `jmp stuffed` sees it. N=5 identical, data all 0: the 6th OUT is the stuff."""
    s, h = _run("set stuff, 5\nloop: out pins, 1\njmp stuffed, hit\njmp loop\n"
                "hit: irq set 0\njmp loop", 0, pinctrl=8 | 1 << 5)
    h.own({8: 0})
    s.host_tx_push(0, 0)
    s.step()
    h.wr(0x00, 1)
    flags, hits = [], 0
    for _ in range(80 * SLOT_CLKS):
        pc = s.eng[0].pc
        s.step()
        if pc == 1 and s.eng[0].pc == 2:
            flags.append(s.eng[0].stuffed)
        if pc == 2 and s.eng[0].pc == 4:
            hits += 1
        if hits == 2:
            break
    assert flags[:7] == [False] * 5 + [True, False], flags
    assert flags == [False] * 5 + [True] + [False] * 5 + [True], flags


def test_v4_jmp_stuffed_rx():
    """isa §8: STUFFED marks the `in pins, 1` that discarded a bit (RX, N=5)."""
    s, h = _run("set stuff, 6\nloop: in pins, 1\njmp stuffed, hit\njmp loop\n"
                "hit: jmp loop", 0, shiftctrl=0x0C)
    h.wr(0x00, 1)
    flags = []
    for _ in range(80 * SLOT_CLKS):
        pc = s.eng[0].pc
        s.step(uio_in=0)
        if pc == 1 and s.eng[0].pc == 2:
            flags.append(s.eng[0].stuffed)
        if len(flags) == 7:
            break
    assert flags == [False] * 5 + [True, False], flags
    assert s.eng[0].isr_count == 6, "the discarded bit did not enter the ISR"


def test_v4_jmp_not_pin():
    """`jmp !pin` is taken when GPIO[JMP_PIN] = 0 and not when it is 1."""
    for level, want in ((0, 3), (1, 1)):
        s, h = _run("jmp !pin, yes\nno: jmp no\nnop\nyes: jmp yes", 0, execctrl=0 << 16)
        for _ in range(3):
            s.step(uio_in=level)          # through the 2-flop synchronizer (R10)
        s.host_write_reg(0x00, 1)         # not h.wr: it would step with the pin low
        for _ in range(8 * SLOT_CLKS):
            s.step(uio_in=level)
        assert s.eng[0].pc == want, (level, s.eng[0].pc)


def test_v4_push_ifnotempty():
    """`push ifnotempty` pushes a partial ISR and skips an empty one."""
    s, h = _run("set x, 5\nin x, 4\npush ifnotempty\npush ifnotempty\nend: jmp end", 0,
                shiftctrl=0)
    h.wr(0x00, 1)
    for _ in range(12 * SLOT_CLKS):
        s.step()
    assert s.rx[0].level == 1
    assert s.eng[0].isr_count == 0


def test_v4_set_16bit():
    """SET takes a 16-bit immediate for x and y; pins/pindirs/stuff stay 8-bit."""
    s, h = _run("set x, 50000\nset y, 0xFFFF\nend: jmp end", 0)
    h.wr(0x00, 1)
    for _ in range(6 * SLOT_CLKS):
        s.step()
    assert (s.eng[0].x, s.eng[0].y) == (50000, 0xFFFF)
    for bad in ("set pins, 256", "set x, 65536", "pull ifnotempty", "push iffull ifnotempty"):
        try:
            assemble(bad)
        except ValueError:
            continue
        raise AssertionError(f"assembler accepted {bad!r}")
    for w in (0xE0000100, 0x80000000 | 1 << 18 | 1 << 15, 0x80000000 | 1 << 17 | 1 << 15):
        try:
            check_encoding(w)
        except AssertionError:
            continue
        raise AssertionError(f"ISS accepted {w:#x}")


# pytest entry points: the check_* functions return their statistics for the
# command-line report below; pytest wants tests that return None.
def test_stuffing_properties():
    check_stuffing_properties()


def test_crc_rules():
    check_crc_rules()


def test_record_replay_p14():
    check_record_replay_p14()


if __name__ == "__main__":
    if "--p14" in sys.argv:
        print("P14:", check_record_replay_p14(1000))
        sys.exit(0)
    test_directed()
    print("directed:", len(DIRECTED), "examples pass")
    print("stuffing P9/P10:", check_stuffing_properties())
    test_stuff_error_detected()
    print("crc P11:", check_crc_rules())
    test_encoding_generator()
    print("encoding generator: 20000 legal words")
    print("boundary configs:", len(boundary_engine_cfgs()))
    total = sweep()
    for k in sorted(total):
        print(f"  {k:14s} {total[k]}")
    missing = [k for k in REQUIRED_CLASSES if not total.get(k)]
    print("MISSING:", missing or "none")
