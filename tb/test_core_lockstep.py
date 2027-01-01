"""cocotb: rtl/core.v in cycle-exact lockstep with the reference model (R33).

Every cycle the same host operations and pad levels go to the RTL and to
sw/iss's System, and after the clock edge every architectural register of all
four engines, the IRQ flags, FIFO levels, sticky flags, the registered pins and
HOST_IRQ must match. The first mismatch fails the test with the cycle, engine,
field and both values.

Stimulus comes from the reference model's own generators (rand_word,
rand_engine_cfg, boundary_engine_cfgs), so the lockstep covers the same space as
the model's sweep.
"""
import os
import random
import sys
from pathlib import Path

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, ReadOnly, RisingEdge

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sw"))
from asm.asm import assemble  # noqa: E402
from iss.iss import (DIRECTED, ENG_BASE, System, boundary_engine_cfgs,  # noqa: E402
                     rand_engine_cfg, rand_word)
from iss_trace import record, to_cycles  # noqa: E402

# (RTL register in u_eng, ISS Engine field, width mask)
FIELDS = [
    ("r_en", "enabled", 1), ("r_pc", "pc", 0xFF), ("r_x", "x", None), ("r_y", "y", None),
    ("r_isr", "isr", None), ("r_osr", "osr", None), ("r_isr_cnt", "isr_count", None),
    ("r_osr_cnt", "osr_count", None), ("r_dl", "dl", None), ("r_pacc", "pacc", None),
    ("r_stamp", "stamp", None), ("r_snap", "snap", None), 
    ("r_dptr", "dptr", None), ("r_dend", "dend", 1),
    ("r_crc", "crc", None), ("r_delay", "delay_cnt", None), ("r_stalled", "stalled", 1),
    ("r_irqarm", "irq_wait_armed", 1), ("r_xpend", "exec_pending", 1),
    ("r_xhost", "exec_from_host", 1), ("r_steppend", "step_pending", 1),
    ("r_timeout", "timeout", 1), ("r_stufferr", "stufferr", 1), ("r_stuffed", "stuffed", 1),
    ("r_stuffen", "stuff_en", None), ("r_txrun", "tx_run", None), ("r_rxrun", "rx_run", None),
    ("r_txlast", "tx_last", 1), ("r_rxlast", "rx_last", 1),
    ("r_pin", "pin_out", 0x7FFFF), ("r_oe", "pin_oe", 0x7FFFF),
    ("r_divcnt", "div_cnt", None), ("r_divacc", "div_acc", None),
]


# SHARD=i/n runs every n-th replay case starting at i (run_lockstep.sh)
_I, _N = map(int, os.environ.get("SHARD", "0/1").split("/"))


class Twin:
    """Drives the RTL core and the ISS System with identical stimulus."""

    def __init__(self, dut):
        self.dut = dut
        self.s = System()
        self.n = 0
        self.eng = [dut.g_dp.u_eng for e in range(4)]
        self.late = None
        self.mem_rd = []                  # host memory reads due on the next cycle

    async def start(self):
        await FallingEdge(self.dut.clk)                  # clock started by the test
        self._idle()
        self.dut.rst_n.value = 0
        for _ in range(3):
            await RisingEdge(self.dut.clk)
        await FallingEdge(self.dut.clk)
        self.dut.rst_n.value = 1

    def _idle(self):
        d = self.dut
        for sig in ("reg_we", "imem_we", "imem_re", "dmem_hwe", "dmem_hre", "h_txpush", "h_rxpop",
                    "h_rxunf"):
            getattr(d, sig).value = 0
        d.reg_addr.value = 0
        d.reg_wdata.value = 0
        d.imem_addr.value = 0
        d.imem_wdata.value = 0
        d.dmem_haddr.value = 0
        d.dmem_hwdata.value = 0
        d.h_txpush_e.value = 0
        d.h_txpush_data.value = 0
        d.h_rxpop_e.value = 0

    async def cycle(self, pad=0, wr=None, imem=None, push=None, pop=None, dmem=None, rd=None,
                    rimem=None, rdmem=None):
        """One clk. wr=(addr, value), imem=(addr, word), push=(e, word), pop=e,
        dmem=(addr, word), rd=addr (checks the register read mux this cycle)."""
        d, s = self.dut, self.s
        if self.n:
            await FallingEdge(d.clk)
        self._idle()
        d.pad_in.value = pad
        if wr is not None:
            d.reg_we.value, d.reg_addr.value, d.reg_wdata.value = 1, wr[0], wr[1]
            s.host_write_reg(*wr)
        elif rd is not None:
            d.reg_addr.value = rd
        if imem is not None:
            d.imem_we.value, d.imem_addr.value, d.imem_wdata.value = 1, imem[0], imem[1]
            s.host_write_imem(*imem)
        if rimem is not None:
            d.imem_re.value, d.imem_addr.value = 1, rimem
            self.mem_rd.append(("imem_rdata", rimem, s.host_read_imem(rimem)))
        if rdmem is not None:
            d.dmem_hre.value, d.dmem_haddr.value = 1, rdmem
            self.mem_rd.append(("dmem_hrdata", rdmem, s.host_read_dmem(rdmem)))
        if push is not None:
            d.h_txpush.value, d.h_txpush_e.value, d.h_txpush_data.value = 1, push[0], push[1]
            s.host_tx_push(*push)
        got = want = None
        if pop is not None:
            d.h_rxpop.value, d.h_rxpop_e.value = 1, pop
            got = s.host_rx_pop(pop)
        if dmem is not None:
            d.dmem_hwe.value, d.dmem_haddr.value, d.dmem_hwdata.value = 1, dmem[0], dmem[1]
            s.host_write_dmem(*dmem)
        if rd is not None and wr is None:
            want = s.host_read_reg(rd)
        if got is not None or want is not None:
            await ReadOnly()                             # all drives are done: check reads
            if got is not None:
                assert int(d.h_rxpop_data.value) == got, f"cycle {s.cycle}: RX_POP data"
            if want is not None:
                assert int(d.reg_rdata.value) == want, (f"cycle {s.cycle}: read 0x{rd:02x} "
                    f"rtl 0x{int(d.reg_rdata.value):08x} iss 0x{want:08x}")
        self.prev = [(en.pc, en.exec_pending, en.exec_word, en.delay_cnt) for en in s.eng]
        out = s.step(ui_in=((pad >> 14) & 0x1F) << 3, uio_in=pad & 0xFF)
        await RisingEdge(d.clk)
        await ReadOnly()
        self.n += 1
        self.check(out)
        return out

    def check(self, out):
        d, s = self.dut, self.s
        # host memory reads strobed this cycle: the word is on the port after the edge
        due, self.mem_rd = self.mem_rd, []
        for sig, addr, want in due:
            if want is not None:                         # IMEM/DMEM are not reset (R1)
                got = int(getattr(d, sig).value)
                assert got == want, f"cycle {s.cycle}: host read {sig} @{addr}: rtl {got:#x} iss {want:#x}"
        for e, u in enumerate(self.eng):
            en = s.eng[e]
            # the engine's state is in r_* in its stage 2 clk, else in a_*, c_* or b_*
            if s.fast:
                pre = "rabc"[e ^ (s.cycle & 1)] if e < 2 else "cb"[e - 2]
            else:
                pre = "racb"[(e - s.cycle) & 3]
            pre += "_"
            assert int(d.mstamp[e].value) == en.mstamp, f"cycle {s.cycle}: engine {e} mstamp"
            assert (int(d.mprev.value) >> e) & 1 == en.mprev, f"cycle {s.cycle}: engine {e} mprev"
            for rtl, iss, mask in FIELDS:
                a = int(getattr(u, pre + rtl[2:]).value)
                b = int(getattr(en, iss))
                if mask:
                    b &= mask
                if a != b:
                    pc, xp, xw, dly = self.prev[e]
                    word = xw if xp else s.imem[pc]
                    raise AssertionError(
                        f"cycle {s.cycle}: engine {e} {iss}: rtl {a:#x} iss {b:#x}; "
                        f"last issue pc {pc} word {word:#010x} (exec {xp}, delay {dly}), "
                        f"cfg shiftctrl {en.cfg.shiftctrl:#x}")
        assert int(d.cycle.value) == s.cycle, "CYCLE"
        assert int(d.irq_flags.value) == s.irq_flags, f"cycle {s.cycle}: irq_flags"
        for e in range(4):
            assert int(d.g_eng[e].u_fifo.tx_level.value) == s.tx[e].level, f"cycle {s.cycle}: tx{e} level"
            assert int(d.g_eng[e].u_fifo.rx_level.value) == s.rx[e].level, f"cycle {s.cycle}: rx{e} level"
        assert int(d.txovf.value) == s.txovf and int(d.rxunf.value) == s.rxunf, "sticky TX/RX flags"
        assert int(d.rxovf_q.value) == s.rxovf, f"cycle {s.cycle}: RXOVF"
        assert int(d.gpio_out.value) == s.out_q and int(d.gpio_oe.value) == s.oe_q, \
            f"cycle {s.cycle}: pins rtl {int(d.gpio_out.value):#x}/{int(d.gpio_oe.value):#x} " \
            f"iss {s.out_q:#x}/{s.oe_q:#x}"
        assert int(d.host_irq.value) == s.host_irq_q, f"cycle {s.cycle}: HOST_IRQ"

    # -------------------------------------------------------- helpers
    async def wr(self, addr, value, **kw):
        await self.cycle(wr=(addr, value), **kw)
        for _ in range(3):
            await self.cycle()           # engine writes need 4 clks between them

    async def load(self, e, words, origin, cfg):
        for i, w in enumerate(words):
            await self.cycle(imem=(origin + i, w))
        for k, name in ((0, "clkdiv"), (1, "execctrl"), (2, "shiftctrl"), (3, "pinctrl"),
                        (6, "crccfg"), (7, "crcpoly"), (9, "stuffctrl"), (10, "patmask"),
                        (11, "patval"), (12, "period")):
            if name in cfg:
                await self.wr(ENG_BASE(e) + k, cfg[name])
        await self.wr(ENG_BASE(e) + 4, cfg.get("pc", origin))


def program(rng, e, size, **kw):
    lo, hi = 64 * e, 64 * e + size - 1
    return [rand_word(rng, lo, hi, side_bits=1, allow_pc=False, **kw) for _ in range(size)], lo, hi


async def random_system(dut, seed, cycles, n_eng=4, stuff_bias=False, boundary=None):
    rng = random.Random(seed)
    t = Twin(dut)
    await t.start()
    engines = rng.sample(range(2 if t.s.fast else 4), min(n_eng, 2 if t.s.fast else 4))
    own = {}
    for e in engines:
        size = rng.randint(8, 40)
        words, lo, hi = program(rng, e, size, stuff_bias=stuff_bias)
        cfg = rand_engine_cfg(rng, lo, hi)
        if boundary:
            cfg.update({k: v for k, v in boundary.items() if k != "note"})
            if "execctrl" in boundary:     # keep wrap inside the program
                cfg["execctrl"] = (boundary["execctrl"] & ~0xFFFF) | lo | hi << 8
        cfg["execctrl"] = (cfg["execctrl"] & ~0xFFFF) | lo | hi << 8
        cfg["period"] = rng.choice([0, 3 << 8, (rng.randint(1, 40) << 8) | rng.randrange(256)])
        await t.load(e, words, lo, cfg)
        for p in range(19):
            if rng.random() < 0.3:
                own[p] = e
    w0 = sum((own[p] + 1) << (3 * p) for p in own if p < 10)
    w1 = sum((own[p] + 1) << (3 * (p - 10)) for p in own if p >= 10)
    await t.wr(0x06, w0)
    await t.wr(0x07, w1)
    await t.wr(0x03, rng.getrandbits(8) << 8 | rng.getrandbits(4) << 16 | rng.getrandbits(4) << 20)
    for e in engines:
        for _ in range(rng.randint(0, 4)):
            await t.cycle(push=(e, rng.getrandbits(32)))
    await t.wr(0x00, sum(1 << e for e in engines))
    pad = 0
    for c in range(cycles):
        if rng.random() < 0.05:
            pad = rng.getrandbits(19) & ~(0x3F << 8)       # GPIO8-13 have no input pad
        kw = {}
        r = rng.random()
        e = rng.choice(engines)
        if r < 0.04:
            kw["push"] = (e, rng.getrandbits(32))
        elif r < 0.08:
            kw["pop"] = e
        elif r < 0.10:
            kw["rd"] = rng.choice([0x00, 0x01, 0x02, 0x03, 0x04, 0x05, ENG_BASE(e) + 4,
                                   ENG_BASE(e) + 8, 0x50 + 8 * e + rng.randrange(8)])
        elif r < 0.11:
            kw["wr"] = (0x01, rng.getrandbits(12))       # W1C sticky flags
        elif r < 0.12:
            kw["wr"] = (0x03, rng.getrandbits(8) | rng.getrandbits(8) << 8)
        await t.cycle(pad=pad, **kw)
    return t


def clock(dut):
    cocotb.start_soon(Clock(dut.clk, 20, unit="ns").start())   # cancelled at test end


@cocotb.test()
async def lockstep_directed_basics(dut):
    """A hand-written program touching JMP/SET/OUT/IN/PUSH/PULL/WAIT/IRQ/side-set,
    the v4 deadline rule, jmp stuffed and the match stamp."""
    clock(dut)
    t = Twin(dut)
    await t.start()
    src = """
    .side_set 1 opt
        set x, 50000
        mov deadline, null
        set stuff, 5
    loop:
        pull noblock
        out pins, 1        side 1
        jmp stuffed, st
        in pins, 1
        push iffull noblock
        wait 1 deadline
        out deadline, 4
        jmp x--, loop
    st: irq set 3
        mov y, since
        jmp loop
    """
    p = assemble(src)
    await t.load(0, p.words, 0, dict(execctrl=p.wrap_bottom | 11 << 8 | 1 << 21 | 1 << 24,
                                     shiftctrl=0x0F | 8 << 4, pinctrl=8 | 1 << 5 | 9 << 25,
                                     patmask=1, patval=1, period=7 << 8))
    await t.wr(0x06, 0)
    await t.wr(0x07, 0)
    for w in (0, 0xFFFF_FFFF, 0x1234_5678):
        await t.cycle(push=(0, w))
    await t.wr(0x00, 1)
    for c in range(600):
        await t.cycle(pad=(c // 37) & 1)


@cocotb.test()
async def lockstep_random_systems(dut):
    """Random legal programs on all four engines (rand_word), random config
    (rand_engine_cfg), random pads, host pushes/pops/reads."""
    clock(dut)
    for seed in range(6):
        await random_system(dut, seed, 1500)


@cocotb.test()
async def lockstep_stuffing_bias(dut):
    """Random programs biased to 1-bit pin shifts with stuffing on (R23, v4 STUFFED)."""
    clock(dut)
    for seed in range(100, 104):
        await random_system(dut, seed, 1500, stuff_bias=True)


@cocotb.test()
async def lockstep_boundary_configs(dut):
    """Every boundary config from the model's list (thresholds, windows at 31,
    side-set limits, stuff N limits, dividers)."""
    clock(dut)
    for i, b in enumerate(boundary_engine_cfgs()):
        await random_system(dut, 200 + i, 600, n_eng=2, boundary=b)


async def replay(dut, trace, label):
    t = Twin(dut)
    await t.start()
    for kw in to_cycles(trace):
        await t.cycle(**kw)
    dut._log.info(f"{label}: {len(trace)} cycles in lockstep")


@cocotb.test()
async def lockstep_replay_directed(dut):
    """R33: every spec example in the model's DIRECTED list (R1-R37: CRC, DMEM,
    chaining, EXEC/INSTR, STEP, loopback, record/replay) replayed on the RTL."""
    clock(dut)
    for fn, want, why in DIRECTED[_I::_N]:
        got, traces = record(fn)
        if got != want:
            dut._log.warning(f"MODEL-DIFF {why}: want {want!r:.60}, got {got!r:.60}")
        for tr in traces:
            await replay(dut, tr, why)


# One reference-model run per claimed protocol (R15-R32, R34), replayed on the RTL.
PROTOCOLS = [
    ("test_corpus", "test_uart_tx_115200", {}, "R15 UART TX"),
    ("test_corpus", "test_uart_rx_115200", {}, "R15 UART RX"),
    ("test_corpus", "test_spi_controller_mode0", {}, "R16 SPI controller"),
    ("test_serial", "test_spi_target_mode3_example", {}, "R17 SPI target"),
    ("test_corpus", "test_i2c_controller_write_100k", {}, "R18 I2C controller"),
    ("test_serial", "test_i2c_target_read_and_wrong_address", {"hz": 400_000}, "R19 I2C target"),
    ("test_debug", "test_jtag_reset_idcode", {}, "R28 JTAG"),
    ("test_debug", "test_swd_dpidr_read", {}, "R29 SWD"),
    ("test_ps2", "test_ps2_device_spec_example", {}, "R30 PS/2 device"),
    ("test_ps2", "test_ps2_host_receive_spec_example", {"freq": 16_700}, "R31 PS/2 host"),
    ("test_can", "test_can_r32_example", {}, "R32 CAN"),
    ("test_industrial", "test_modbus_read_registers", {"baud_error": 0.0}, "R34 Modbus RTU"),
    ("test_industrial", "test_dshot", {"rate": 600_000}, "R34 DShot"),
    ("test_industrial", "test_hd44780_text", {}, "R34 HD44780"),
    ("test_video", "test_vga_first_rows", {}, "R34 VGA"),
]


@cocotb.test()
async def lockstep_replay_protocols(dut):
    """R33: each claimed protocol's sigrok-refereed model run, replayed on the RTL
    with every engine register, FIFO level, IRQ flag and pin compared per cycle."""
    import importlib
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sw" / "protocols"))
    clock(dut)
    for mod, fn, kw, label in PROTOCOLS[_I::_N]:
        m = importlib.import_module(mod)
        got, traces = record(getattr(m, fn), **kw)
        assert traces and sum(map(len, traces)) > 100, f"{label}: nothing recorded"
        dut._log.warning(f"REPLAY {label}: {sum(map(len, traces))} clks, model test "
                         + (f"fails ({got!r:.80})" if isinstance(got, Exception) else "passes"))
        for tr in traces:
            await replay(dut, tr, label)


def crc_program(rng, e, size):
    """Random program whose IN/OUT shifts are <= 8 bits (R13, R7), so the CRC can
    be on: pins/x/y/null/isr/osr sources, pins/x/y/null destinations."""
    from asm.asm import encode_in, encode_out, encode_pull, encode_set, encode_mov, encode_jmp
    lo = 64 * e
    words = []
    for _ in range(size - 1):
        r = rng.random()
        n = rng.randint(1, 8)
        if r < 0.35:
            words.append(encode_in(rng.choice(["pins", "x", "y", "null", "isr", "osr"]), n))
        elif r < 0.7:
            words.append(encode_out(rng.choice(["pins", "x", "y", "null"]), n))
        elif r < 0.8:
            words.append(encode_pull(False, False))
        elif r < 0.9:
            words.append(encode_set(rng.choice(["x", "y"]), rng.randrange(0x10000)))
        else:
            words.append(encode_mov(rng.choice(["x", "y", "osr"]),
                                    rng.choice(["x", "y", "crc", "pins", "isr"])))
    words.append(encode_jmp("always", lo))
    return words, lo, lo + size - 1


@cocotb.test()
async def lockstep_crc_random(dut):
    """R13: random CRC configs (width 1-32, LSB/MSB rule, IN/OUT source, random
    poly and init) on programs of <= 8-bit shifts in both shift directions."""
    clock(dut)
    for seed in range(300, 316):
        rng = random.Random(seed)
        t = Twin(dut)
        await t.start()
        e = rng.randrange(2 if t.s.fast else 4)
        words, lo, hi = crc_program(rng, e, rng.randint(6, 30))
        w = rng.choice([1, 5, 8, 15, 16, 24, 31, 32, rng.randint(1, 32)])
        cfg = dict(execctrl=lo | hi << 8, shiftctrl=rng.randrange(16) & ~3 | rng.randint(1, 32) << 4,
                   pinctrl=rng.randrange(32) | rng.randint(0, 19) << 5 | rng.randrange(32) << 20,
                   crccfg=(w - 1) | rng.randrange(2) << 5 | rng.choice([1, 2]) << 6,
                   crcpoly=rng.getrandbits(32))
        await t.load(e, words, lo, cfg)
        await t.wr(ENG_BASE(e) + 8, rng.getrandbits(32))            # CRCVAL init (masked)
        await t.wr(0x00, 1 << e)
        pad = 0
        for c in range(400):
            if rng.random() < 0.2:
                pad = rng.getrandbits(19) & ~(0x3F << 8)
            kw = {"push": (e, rng.getrandbits(32))} if rng.random() < 0.15 else {}
            await t.cycle(pad=pad, **kw)


def stream_program(rng, e, spots):
    """Assembler text for engine e that moves data with every pull, push and pointer
    form. Jumps go only to the start of a step, so `out dptr`, `out pc` and `mov pc`
    always see the legal value the step loaded."""
    n = rng.randint(5, 14)
    lab = lambda: f"s{rng.randrange(n)}"
    pc_of = lambda: f"@{rng.randrange(n)}"               # resolved below: labels are not values
    steps = []
    for i in range(n):
        d = rng.choice(["", "", "", f"[{rng.randrange(4)}]"])
        steps.append(rng.choice([
            lambda: [f"set x, {rng.choice(spots)}", "mov dptr, x"],
            lambda: [f"set x, {rng.choice(spots)}", "mov osr, x", "out dptr, 32"],
            lambda: [f"set y, {pc_of()}", "mov pc, y"],
            lambda: [f"set y, {pc_of()}", "mov osr, y", "out pc, 32"],
            lambda: [f"pull {rng.choice(['', 'ifempty'])} {rng.choice(['block', 'noblock', 'noblock'])} {d}"],
            lambda: [f"push {rng.choice(['', 'iffull', 'ifnotempty'])} {rng.choice(['block', 'noblock'])} {d}"],
            lambda: ["pull", "push"],
            lambda: [f"in {rng.choice(['x', 'y', 'osr', 'time', 'pins'])}, {rng.choice([1, 8, 32])} {d}"] * 2,
            lambda: [f"out {rng.choice(['x', 'y', 'null', 'pins'])}, {rng.choice([1, 8, 32])} {d}"] * 2,
            lambda: ["set stuff, 7"] + [f"in pins, 1 {d}"] * rng.randint(3, 12),
            lambda: ["set stuff, 3"] + ["out pins, 1"] * rng.randint(3, 12),
            lambda: [f"jmp {rng.choice(['dend', 'stufferr', 'stuffed', 'x--', '!osre', 'timeout'])}, {lab()}"],
            lambda: [f"irq wait {rng.randrange(4)}"],
            lambda: [f"irq {rng.choice(['set', 'clear'])} {rng.randrange(4)}"],
            lambda: [f"wait {rng.randrange(2)} irq {rng.randrange(4)}, timeout"],
            lambda: ["wait 1 change, timeout"],
            lambda: ["mov deadline, null", f"wait 1 deadline+ {d}"],
        ])())
    at, addr = [], 64 * e
    for st in steps:
        at.append(addr)
        addr += len(st)
    text = "\n".join(f"s{i}:\n" + "\n".join(st) for i, st in enumerate(steps))
    for i in range(n - 1, -1, -1):
        text = text.replace(f"@{i}\n", f"{at[i]}\n")
    return assemble(f".origin {64 * e}\n{text}\n").words, at, addr - 1


@cocotb.test()
async def lockstep_streams(dut):
    """R4, R6, R8, R14, R23, R25, R36: what the random programs above leave out. DMEM
    pushes and pulls that wrap the region (one bank or both) and set DEND, `dptr` and
    `pc` as destinations, `irq wait`, joined and chained FIFOs, stuffing errors,
    loading one engine's program while others run, and host PC, INSTR, RESTART, DIVSYNC
    and STEP writes while programs run."""
    clock(dut)
    cycles = 500
    for seed in range(*map(int, os.environ.get("STREAM_SEEDS", "500:524").split(":"))):
        rng = random.Random(seed)
        t = Twin(dut)
        await t.start()
        n = 2 if t.s.fast else 4
        engines = rng.sample(range(n), 2)
        both = rng.random() < 0.4                        # the first engine owns both banks
        banks = [engines[0], engines[0] if both else engines[1]]
        await t.wr(0x0B, banks[0] | banks[1] << 2)
        chain = rng.getrandbits(4) if rng.random() < 0.5 else 0
        await t.wr(0x09, chain)
        starts, spots = {}, {}
        for e in engines:
            own = [b for b in (0, 1) if banks[b] == e]
            if own:
                first, last = 512 * own[0], 512 * own[-1] + 511
                spots[e] = [first, last] + [rng.randint(last - 20, last) for _ in range(4)]
                for a in [*range(first, first + cycles // (2 if t.s.fast else 4) + 8), *range(last - 20, last + 1)]:
                    await t.cycle(dmem=(a, rng.getrandbits(32)))    # R7: no reads of unwritten words
            else:
                spots[e] = [0]
            words, at, hi = stream_program(rng, e, spots[e])
            starts[e] = at
            join = rng.choice([0, 0, 1, 2])
            ones = rng.randrange(2)
            await t.load(e, words, 64 * e, dict(
                clkdiv=rng.choice([1 << 16, 1 << 16, rng.randint(4, 9) << 16 | rng.randrange(256) << 8]),
                execctrl=64 * e | hi << 8 | rng.randrange(2) << 26 | rng.randrange(9) << 27,
                shiftctrl=rng.randrange(16) | rng.choice([1, 8, 32]) << 4 | rng.choice([1, 8, 32]) << 10
                | join << 16 | ((rng.randrange(4) << 18) if own else 0),
                pinctrl=rng.randrange(8) | 1 << 5 | rng.randrange(8) << 20,
                stuffctrl=rng.randint(1 if ones else 2, 5) | ones << 4, period=rng.randint(1, 30) << 8,
                patmask=0xFF))
            await t.wr(ENG_BASE(e) + 13, rng.choice(spots[e]))
        await t.wr(0x06, sum((rng.choice(engines) + 1) << 3 * p for p in range(10)))
        en = sum(1 << e for e in engines)
        await t.wr(0x00, en)
        pops = [e for e in range(4) if not chain >> e & 1]
        pushes = [e for e in range(4) if not chain >> ((e - 1) & 3) & 1]
        pad, busy, c0 = 0, rng.random() < 0.5, t.n
        loaded = set()
        poke = rng.choice([1, 1, 0.4])                   # some systems get register writes on most clks
        while t.n - c0 < cycles:
            if rng.random() < 0.03:
                pad = rng.choice([0, 0xFF, rng.getrandbits(8)])
            r, e, kw = rng.random(), rng.choice(engines), {}
            if r < 0.10 and pushes:
                kw["push"] = (rng.choice(pushes), rng.getrandbits(32))
            elif r < (0.20 if busy else 0.11) and pops:
                kw["pop"] = rng.choice(pops)
            elif r < 0.215:                              # any register that is safe to touch in a run
                kw["rd"] = rng.choice([rng.randrange(0x0C), rng.randrange(0x0C, 0x10),
                                       ENG_BASE(e) + rng.randrange(16), rng.randrange(0x50, 0x100)])
            elif r < 0.225 or r > poke:
                # neighbors of the memory maps; CHAIN and FAST keep their values (R7)
                a = rng.choice([0x07, 0x09, 0x0A, 0x0C, 0x06, rng.randrange(0x0D, 0x10), 0x50, rng.randrange(0x51, 0x100)])
                kw["wr"] = (a, chain if a == 0x09 else t.s.fast << 1 | rng.randrange(2) if a == 0x0A else
                            sum((rng.choice(engines) + 1) << 3 * p for p in range(10)))
            elif r < 0.23:
                await t.wr(0x03, rng.getrandbits(4), pad=pad)                    # clear IRQ flags
                continue
            elif r < 0.235:
                await t.wr(0x00, en | rng.choice([1 << 4 + e, 1 << 8 + e, 17 << 4 + e]), pad=pad)
                continue
            elif r < 0.24:
                await t.wr(ENG_BASE(e) + 4, rng.choice(starts[e]), pad=pad)
                continue
            elif r < 0.25:                               # INSTR and STEP, engine enabled or stopped
                off = rng.random() < 0.6
                if off:
                    await t.wr(0x00, en & ~(1 << e), pad=pad)
                word = rng.choice(["wait 1 gpio 3", "wait 0 gpio 3", "push block", "irq set 1", "set pins, 1"])
                await t.wr(ENG_BASE(e) + 5, assemble(word).words[0], pad=pad)
                for _ in range(rng.randrange(6)):
                    await t.cycle(pad=pad)
                if off:
                    # single steps that meet a host access to the engine's own memory
                    for _ in range(4):
                        await t.cycle(pad=pad, wr=(0x00, en & ~(1 << e) | 1 << 12 + e))
                        for _ in range(3):
                            hit = rng.random()
                            await t.cycle(pad=pad, **(dict(rimem=rng.choice(starts[e])) if hit < 0.3 else
                                                      dict(rdmem=rng.choice(spots[e])) if hit < 0.6 and e in banks else
                                                      dict(dmem=(rng.choice(spots[e]), 7)) if hit < 0.7 and e in banks
                                                      else {}))
                    await t.wr(0x00, en, pad=pad)
                continue
            # load and read back another engine's program meanwhile (R3): it must not cost
            # the running engines a turn
            if rng.random() < 0.15:
                a = 64 * rng.choice([b for b in range(4) if b not in engines]) + rng.randrange(64)
                if a in loaded and rng.random() < 0.5:
                    kw["rimem"] = a
                else:
                    kw["imem"] = (a, rng.getrandbits(32))
                    loaded.add(a)
            await t.cycle(pad=pad, **kw)
        for a in (*range(0x0C, 0x10), *range(0x4F, 0x71)):       # the debug block and both its edges
            await t.cycle(rd=a)


@cocotb.test()
async def lockstep_exec(dut):
    """R8, R14: random legal words run through `mov exec, osr` and through INSTR, on a
    running and on a stopped engine. Includes MOV to every destination and one EXEC
    inside another (`mov exec, y`, with y holding a jump)."""
    clock(dut)
    for seed in range(600, 608):
        rng = random.Random(seed)
        t = Twin(dut)
        await t.start()
        e = rng.randrange(2 if t.s.fast else 4)
        base = 64 * e
        p = assemble(f""".origin {base}
            set y, {rng.randrange(2) << 15 | base + 1}
        loop:
            pull block
            mov exec, osr  [{rng.randrange(3)}]
            in x, 4
            jmp loop
        """)
        srcs = ["pins", "x", "y", "null", "status", "isr", "osr", "crc", "time", "delta", "since"]
        def word(instr=False):
            """A legal word. An INSTR can land between `pull` and `mov exec, osr`, so it
            leaves osr alone, and no jump goes straight to that `mov`."""
            r = rng.random()
            if r < 0.2:
                return "mov exec, y"
            if r < 0.7:
                dst = rng.choice(["pins", "x", "pindirs", "isr", "crc", "deadline", "deadline+"]
                                 + ([] if instr else ["osr"]))
                return f"mov {dst}, {rng.choice(['', '~', '::'])}{rng.choice(srcs)} [{rng.randrange(3)}]"
            return rng.choice([f"jmp {base + rng.choice([1, 3, 4])}", "set x, 77", "in y, 8", "push noblock",
                               "irq set 2", "wait 1 gpio 3", "wait 0 gpio 3", "nop"]
                              + ([] if instr else ["out x, 4"]))
        await t.load(e, p.words, base, dict(execctrl=base | base + len(p.words) - 1 << 8,
                                            shiftctrl=0x0C, pinctrl=8 << 5))
        await t.wr(0x06, sum((e + 1) << 3 * i for i in range(10)))
        await t.wr(0x00, 1 << e)
        for _ in range(12):                              # y holds its jump before any `mov exec, y`
            await t.cycle()
        pad = 0
        for _ in range(250):
            r = rng.random()
            if r < 0.1:
                pad = rng.getrandbits(8)
            if r < 0.35:
                await t.cycle(pad=pad, push=(e, assemble(word()).words[0]))
            elif r < 0.45:                               # INSTR while running
                await t.wr(ENG_BASE(e) + 5, assemble(word(instr=True)).words[0], pad=pad)
            elif r < 0.55:                               # INSTR while stopped, with y a legal jump
                await t.wr(0x00, 0, pad=pad)
                await t.wr(ENG_BASE(e) + 5, assemble(word(instr=True)).words[0], pad=pad)
                for _ in range(rng.randrange(8)):
                    await t.cycle(pad=pad)
                await t.wr(0x00, 1 << e, pad=pad)
            else:
                await t.cycle(pad=pad)


@cocotb.test()
async def lockstep_host_memory(dut):
    """R3, R36: host writes and reads of IMEM and DMEM with all engines
    disabled, back to back and interleaved, including a read of the word written
    in the previous cycle and a map change just before a read. The word of a
    read strobed in cycle k is on imem_rdata / dmem_hrdata in cycle k + 1."""
    clock(dut)
    rng = random.Random(77)
    t = Twin(dut)
    await t.start()
    iw, dw = [], []
    for _ in range(300):
        op = rng.randrange(6)
        if op == 0 or not iw:
            a = rng.randrange(256); iw.append(a)
            await t.cycle(imem=(a, rng.getrandbits(32)))
        elif op == 1 or not dw:
            a = rng.randrange(1024); dw.append(a)
            await t.cycle(dmem=(a, rng.getrandbits(32)))
        elif op == 2:
            await t.cycle(rimem=rng.choice(iw))
        elif op == 3:
            await t.cycle(rdmem=rng.choice(dw))
        elif op == 4:                                   # write then read the same word
            a = rng.randrange(1024); dw.append(a)
            await t.cycle(dmem=(a, rng.getrandbits(32)))
            await t.cycle(rdmem=a)
        else:                                           # remap, then read through the new map
            await t.wr(0x08, rng.getrandbits(8))
            await t.wr(0x0B, rng.getrandbits(4))
            await t.cycle(rimem=rng.choice(iw))


@cocotb.test(skip=os.environ.get("ISS_FAST") == "1")          # starts in normal mode
async def lockstep_mode_switch(dut):
    """Fast mode on and off at every CYCLE[1:0] phase, with engine state kept:
    random programs on all four engines, all disabled, fast mode on (engines 0
    and 1 run on every 2nd clk, 2 and 3 are parked), then back to four."""
    clock(dut)
    for seed in range(400, 408):
        rng = random.Random(seed)
        t = await random_system(dut, seed, 300)
        assert not t.s.fast
        for fast in (1, 0, 1, 0):
            await t.wr(0x00, 0)
            for _ in range(rng.randrange(4)):                # any phase
                await t.cycle()
            await t.wr(0x0A, fast << 1)
            for _ in range(4):
                await t.cycle()
            assert t.s.fast == fast
            for e in range(4):                               # state survives, parked or not
                for k in range(8):
                    await t.cycle(rd=0x50 + 8 * e + k)
            before = [t.s.eng[e].pc for e in range(4)]
            await t.wr(0x00, 0x3 if fast else 0xF)
            for c in range(300):
                kw = {"push": (rng.randrange(4), rng.getrandbits(32))} if rng.random() < 0.1 else \
                     {"pop": rng.randrange(4)} if rng.random() < 0.1 else {}
                await t.cycle(pad=rng.getrandbits(8) if c % 9 == 0 else 0, **kw)
            if fast:
                assert [t.s.eng[e].pc for e in (2, 3)] == before[2:]
