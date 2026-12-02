"""cocotb: pe_fifo against the reference model's FIFO rules (R4, P3).

The reference is `iss.Fifo` (the same deque-based FIFO the cycle-exact ISS uses,
R33), driven with the ISS's rules: full/empty are read at the start of the
cycle, a push to a full FIFO or a pop of an empty one is ignored, and a join
change empties both FIFOs.
"""
import random
import sys
from pathlib import Path

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ReadOnly, RisingEdge

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sw"))
from iss.iss import Fifo  # noqa: E402

DEPTHS = {0: (4, 4), 1: (8, 0), 2: (0, 8)}     # join_mode -> (tx depth, rx depth)


async def reset(dut):
    dut.rst_n.value = 0
    for s in ("tx_push", "tx_pop", "rx_push", "rx_pop", "join_mode"):
        getattr(dut, s).value = 0
    dut.tx_wdata.value = 0
    dut.rx_wdata.value = 0
    await RisingEdge(dut.clk)
    await RisingEdge(dut.clk)
    dut.rst_n.value = 1


def check(dut, tx: Fifo, rx: Fifo):
    assert int(dut.tx_level.value) == tx.level, "R4: TX level"
    assert int(dut.rx_level.value) == rx.level, "R4: RX level"
    assert bool(dut.tx_full.value) == tx.full and bool(dut.rx_full.value) == rx.full, "R4: full"
    assert bool(dut.tx_empty.value) == tx.empty and bool(dut.rx_empty.value) == rx.empty, "R4: empty"
    if not tx.empty:
        assert int(dut.tx_head.value) == tx.q[0], "P3: TX order"
    if not rx.empty:
        assert int(dut.rx_head.value) == rx.q[0], "P3: RX order"


@cocotb.test()
async def random_traffic_all_join_modes(dut):
    """R4, P3: 6000 random cycles across split, FJOIN_TX and FJOIN_RX."""
    cocotb.start_soon(Clock(dut.clk, 20, unit="ns").start())
    await reset(dut)
    rng = random.Random(1)
    mode = 0
    tx, rx = Fifo(depth=4), Fifo(depth=4)
    for cyc in range(6000):
        if cyc % 1500 == 0:                              # change join mode (FIFOs flush)
            mode = [0, 1, 2, 0][cyc // 1500]
            for s in ("tx_push", "tx_pop", "rx_push", "rx_pop"):   # idle across the switch
                getattr(dut, s).value = 0
            dut.join_mode.value = mode
            await RisingEdge(dut.clk)
            dut.join_mode.value = mode
            tx, rx = Fifo(depth=DEPTHS[mode][0]), Fifo(depth=DEPTHS[mode][1])
            await RisingEdge(dut.clk)
        bias = rng.random()
        tp, tq = rng.random() < bias, rng.random() < 1 - bias
        rp, rq = rng.random() < bias, rng.random() < 1 - bias
        tw, rw = rng.getrandbits(32), rng.getrandbits(32)
        dut.tx_push.value, dut.tx_pop.value, dut.tx_wdata.value = tp, tq, tw
        dut.rx_push.value, dut.rx_pop.value, dut.rx_wdata.value = rp, rq, rw
        await ReadOnly()
        check(dut, tx, rx)
        # model update with start-of-cycle full/empty (ISS rule)
        t_pop, t_push = tq and not tx.empty, tp and not tx.full
        r_pop, r_push = rq and not rx.empty, rp and not rx.full
        if t_pop:
            tx.q.popleft()
        if t_push:
            tx.q.append(tw)
        if r_pop:
            rx.q.popleft()
        if r_push:
            rx.q.append(rw)
        await RisingEdge(dut.clk)


@cocotb.test()
async def r4_spec_example(dut):
    """R4 example: 5 pushes to an idle engine's TX FIFO -> level 4, the 5th is
    dropped (the caller raises TXOVF), and 4 pulls return w0..w3 in order."""
    cocotb.start_soon(Clock(dut.clk, 20, unit="ns").start())
    await reset(dut)
    for w in range(5):
        await ReadOnly()
        full = bool(dut.tx_full.value)
        await RisingEdge(dut.clk)
        dut.tx_push.value, dut.tx_wdata.value = 1, 0x100 + w
        await RisingEdge(dut.clk)
        dut.tx_push.value = 0
        if w == 4:
            assert full, "R4: the 5th push sees FIFO full (host sets TXOVF)"
    await ReadOnly()
    assert int(dut.tx_level.value) == 4
    got = []
    for _ in range(4):
        await RisingEdge(dut.clk)
        await ReadOnly()
        got.append(int(dut.tx_head.value))
        await RisingEdge(dut.clk)
        dut.tx_pop.value = 1
        await RisingEdge(dut.clk)
        dut.tx_pop.value = 0
    assert got == [0x100, 0x101, 0x102, 0x103], [hex(g) for g in got]
