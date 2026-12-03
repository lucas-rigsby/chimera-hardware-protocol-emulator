# cocotb tests of the T6 skeleton: every word of all 10 SRAM macros written
# and read back through the host port, the built-in march test, and the
# march test catching a broken macro. The macros are the PDK behavioral models.
import random

import cocotb
from cocotb.clock import Clock
from cocotb.handle import Force, Release
from cocotb.triggers import ClockCycles, FallingEdge

C_LOAD, C_EXEC, C_BSEL, C_BIST = range(4)
TARGETS = [(t, 64) for t in range(4)] + [(4, 512), (5, 512)]   # (target, words)
MACROS = {0: "imem0_lo/hi", 1: "imem1_lo/hi", 2: "imem2_lo/hi", 3: "imem3_lo/hi", 4: "dmem0", 5: "dmem1"}


async def reset(dut):
    dut.ena.value = 1
    dut.ui_in.value = 0
    dut.uio_in.value = 0
    dut.rst_n.value = 0
    cocotb.start_soon(Clock(dut.clk, 20, unit="ns").start())   # 50 MHz
    await ClockCycles(dut.clk, 5)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 5)


async def strobe(dut, cmd, data=0, view=0):
    """One host command: set CMD and data, raise STB, drop it (2-FF synchronizer)."""
    await FallingEdge(dut.clk)
    dut.ui_in.value = data
    dut.uio_in.value = (view << 3) | (cmd << 1)
    await FallingEdge(dut.clk)
    dut.uio_in.value = (view << 3) | (cmd << 1) | 1
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.uio_in.value = (view << 3) | (cmd << 1)
    await ClockCycles(dut.clk, 3)


async def command(dut, write, target, addr, data=0):
    word = (write << 55) | (target << 48) | (addr << 32) | data
    for i in range(6, -1, -1):
        await strobe(dut, C_LOAD, (word >> (8 * i)) & 0xFF)
    await strobe(dut, C_EXEC)


async def read_word(dut, target, addr):
    await command(dut, 0, target, addr)
    value = 0
    for b in range(4):
        await strobe(dut, C_BSEL, b)
        value |= int(dut.uo_out.value) << (8 * b)
    return value


async def status(dut):
    await FallingEdge(dut.clk)
    dut.uio_in.value = 1 << 3
    await ClockCycles(dut.clk, 4)
    s = int(dut.uo_out.value)
    dut.uio_in.value = 0
    return {"done": s >> 7 & 1, "fail": s >> 6 & 1, "busy": s >> 5 & 1, "fail_t": s & 7}


@cocotb.test()
async def test_host_write_read_all_macros(dut):
    """Write a random word to every address of every macro, then read all back."""
    await reset(dut)
    rng = random.Random(6)
    ref = {}
    for t, words in TARGETS:
        for a in range(words):
            ref[t, a] = rng.getrandbits(32)
            await command(dut, 1, t, a, ref[t, a])
    dut._log.info("wrote %d words to %d targets", len(ref), len(TARGETS))
    for t, words in TARGETS:
        for a in range(words):
            got = await read_word(dut, t, a)
            assert got == ref[t, a], f"{MACROS[t]} word {a}: read {got:08x}, wrote {ref[t, a]:08x}"
        dut._log.info("%s: %d words read back OK", MACROS[t], words)


@cocotb.test()
async def test_bist_passes(dut):
    """The march test covers all 1280 words twice (pattern and complement)."""
    await reset(dut)
    await strobe(dut, C_BIST)
    s = await status(dut)
    assert s["busy"] == 1
    await ClockCycles(dut.clk, 4 * 1280 + 20)
    s = await status(dut)
    assert s == {"done": 1, "fail": 0, "busy": 0, "fail_t": 0}, s


@cocotb.test()
async def test_bist_catches_dead_macro(dut):
    """Read data of IMEM bank 2 forced to zero: the march test flags target 2.
    Forces the macros' output ports, which exist in the RTL and the gate-level netlist."""
    await reset(dut)
    macros = (dut.user_project.imem2_lo, dut.user_project.imem2_hi)
    for m in macros:
        m.A_DOUT.value = Force(0)
    await strobe(dut, C_BIST)
    await ClockCycles(dut.clk, 4 * 1280 + 20)
    for m in macros:
        m.A_DOUT.value = Release()
    s = await status(dut)
    assert s == {"done": 1, "fail": 1, "busy": 0, "fail_t": 2}, s
