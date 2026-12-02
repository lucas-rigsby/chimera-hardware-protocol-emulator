"""cocotb: input synchronizer latency (R10) and reset synchronizer (R1).

Toplevel `sync_tb` wires both: `d` -> sync_2ff -> `q`, and `rst_n` -> rst_sync ->
`rst_core_n`.
"""
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, ReadOnly, RisingEdge, Timer


@cocotb.test()
async def r10_two_flop_latency(dut):
    """R10: a change captured by the first flop at edge k is on q right after edge k+1."""
    cocotb.start_soon(Clock(dut.clk, 20, unit="ns").start())
    dut.rst_n.value = 0
    dut.d.value = 0
    for _ in range(3):
        await RisingEdge(dut.clk)
    dut.rst_n.value = 1
    while not int(dut.rst_core_n.value):    # rst_sync releases 2 edges later (R1)
        await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.d.value = 1                     # stable before edge k
    await RisingEdge(dut.clk)           # edge k: first flop captures
    await ReadOnly()
    assert int(dut.q.value) == 0, "R10: not visible after edge k"
    await RisingEdge(dut.clk)           # edge k+1
    await ReadOnly()
    assert int(dut.q.value) == 1, "R10: visible right after edge k+1"


@cocotb.test()
async def r1_reset_async_assert_sync_deassert(dut):
    """R1 / microarch 5: rst_core_n falls with rst_n (no clock edge), and rises on
    the second clk edge after rst_n rises."""
    cocotb.start_soon(Clock(dut.clk, 20, unit="ns").start())
    dut.rst_n.value = 1
    dut.d.value = 0
    for _ in range(4):
        await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)
    await Timer(3, unit="ns")
    dut.rst_n.value = 0                 # mid-cycle, away from any rising edge
    await Timer(1, unit="ns")
    assert int(dut.rst_core_n.value) == 0, "R1: assertion is asynchronous"
    await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1
    await RisingEdge(dut.clk)
    await ReadOnly()
    assert int(dut.rst_core_n.value) == 0, "still in reset after 1 edge"
    await RisingEdge(dut.clk)
    await ReadOnly()
    assert int(dut.rst_core_n.value) == 1, "R1: deasserts on the 2nd edge"
