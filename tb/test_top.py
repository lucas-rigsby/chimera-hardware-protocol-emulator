"""cocotb: the Tiny Tapeout top level end to end through the host SPI link (R2,
R33).

An SPI controller model drives HOST_SCK/CS_n/MOSI asynchronously to clk at the
edge of R2's timing (8 MHz, phases >= 61 ns) and samples MISO on SCK rising
edges, checking it is still the same 39 ns later. A monitor mirrors every host
operation the link produces (register, IMEM, DMEM, FIFO strobes, and the
register read at a READ_REG word boundary) into the reference model in the
cycle the RTL applies it, steps the model, and after each edge compares the
whole core state as test_core_lockstep does. Every word a read transaction
returns over MISO must equal the model's value for that operation.
"""
import random
import sys
from collections import deque
from pathlib import Path

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ReadOnly, RisingEdge, Timer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sw"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from asm.asm import assemble  # noqa: E402
from iss.iss import ENG_BASE, System  # noqa: E402
from test_core_lockstep import Twin  # noqa: E402

K_REG = 0


class Bench:
    def __init__(self, dut, seed=1):
        self.dut = dut
        self.rng = random.Random(seed)
        self.s = System()
        self.twin = Twin(dut.u_core)
        self.twin.s = self.s
        self.expect = deque()           # words read operations returned, in order
        self.spi = dict(sck=0, cs_n=1, mosi=0)
        self.gpio_ui = 0                # ui_in[7:3] (GPIO14-18)
        self.gpio_uio = 0               # uio_in (GPIO0-7)
        self.half = (61, 61)            # SCK high, low phase (ns)
        self.cycles = 0
        self.pad_fn = None              # cycle -> (ui[7:3], uio) or None

    def _drive(self):
        s = self.spi
        self.dut.ui_in.value = (self.gpio_ui << 3) | (s["mosi"] << 2) | (s["cs_n"] << 1) | s["sck"]
        self.dut.uio_in.value = self.gpio_uio

    async def start(self):
        d = self.dut
        cocotb.start_soon(Clock(d.clk, 20, unit="ns").start())
        d.ena.value = 1
        self._drive()
        d.rst_n.value = 0
        for _ in range(4):
            await RisingEdge(d.clk)
        d.rst_n.value = 1
        for _ in range(4):                     # rst_sync releases the core 2 edges later
            await RisingEdge(d.clk)
        cocotb.start_soon(self._monitor())
        await RisingEdge(d.clk)

    async def _monitor(self):
        d, s, c = self.dut, self.s, self.dut.u_core
        first = True
        while True:
            # pads the next edge samples: change them right after an edge
            if self.pad_fn:
                p = self.pad_fn(self.cycles)
                if p is not None:
                    self.gpio_ui, self.gpio_uio = p
                    self._drive()
            await ReadOnly()
            if first:
                # the core left reset some idle cycles ago: replay them in the model
                self.twin.prev = [(0, False, 0, 0)] * 4
                for _ in range(int(c.cycle.value)):
                    s.step(ui_in=self.gpio_ui << 3, uio_in=self.gpio_uio)
                first = False
            self.twin.check(None)
            if int(c.reg_we.value):
                s.host_write_reg(int(c.reg_addr.value), int(c.reg_wdata.value))
            if int(c.imem_we.value):
                s.host_write_imem(int(c.imem_addr.value), int(c.imem_wdata.value))
            if int(c.imem_re.value) and int(c.ird_ok.value):       # else dropped (R7)
                self.expect.append(s.host_read_imem(int(c.imem_addr.value)))
            if int(c.dmem_hwe.value):
                s.host_write_dmem(int(c.dmem_haddr.value), int(c.dmem_hwdata.value))
            if int(c.dmem_hre.value) and int(c.drd_ok.value):
                self.expect.append(s.host_read_dmem(int(c.dmem_haddr.value)))
            if int(c.h_txpush.value):
                s.host_tx_push(int(c.h_txpush_e.value), int(c.h_txpush_data.value))
            if int(c.h_rxpop.value):
                self.expect.append(s.host_rx_pop(int(c.h_rxpop_e.value)))
            if int(c.h_rxunf.value):                   # peeked empty: 0, RXUNF, no pop
                s.rxunf |= 1 << int(c.h_rxpop_e.value)
                self.expect.append(0)
            if int(d.u_spi.boundary.value) and int(d.u_spi.kind.value) == K_REG:
                self.expect.append(s.host_read_reg(int(c.reg_addr.value)))
            self.twin.prev = [(en.pc, en.exec_pending, en.exec_word, en.delay_cnt) for en in s.eng]
            s.step(ui_in=self.gpio_ui << 3, uio_in=self.gpio_uio)
            self.cycles += 1
            await RisingEdge(d.clk)

    # ------------------------------------------------------------ SPI controller
    async def xfer(self, tx, cs_tail=True):
        """One transaction: CS_n low, the bytes of tx, CS_n high. Returns MISO bytes."""
        hi, lo = self.half
        s, rx = self.spi, []
        s["cs_n"] = 0
        self._drive()
        await Timer(lo + self.rng.randint(0, 40), unit="ns")
        for byte in tx:
            v = 0
            for i in range(7, -1, -1):
                s["mosi"] = (byte >> i) & 1
                self._drive()
                await Timer(lo, unit="ns")
                s["sck"] = 1
                self._drive()
                await Timer(1, unit="ns")
                bit = int(self.dut.uo_out.value) & 1
                await Timer(38, unit="ns")
                assert int(self.dut.uo_out.value) & 1 == bit, "R2: MISO changed < 40 ns after SCK rise"
                await Timer(hi - 39, unit="ns")
                v = v << 1 | bit
                s["sck"] = 0
                self._drive()
            rx.append(v)
        await Timer(lo, unit="ns")
        if cs_tail:
            s["cs_n"] = 1
            self._drive()
            await Timer(100 + self.rng.randint(0, 60), unit="ns")
        return rx

    async def settle(self, n=4):
        for _ in range(n):
            await RisingEdge(self.dut.clk)

    # ------------------------------------------------------------ commands
    @staticmethod
    def _words(ws):
        return [b for w in ws for b in w.to_bytes(4, "big")]

    @staticmethod
    def _unpack(bs):
        return [int.from_bytes(bytes(bs[i:i + 4]), "big") for i in range(0, len(bs), 4)]

    async def write_reg(self, addr, *ws):
        await self.xfer([0x01, addr] + self._words(ws))
        await self.settle()

    async def write_imem(self, addr, ws):
        await self.xfer([0x03, addr] + self._words(ws))
        await self.settle()

    async def write_dmem(self, addr, ws):
        await self.xfer([0x05, addr >> 8, addr & 0xFF] + self._words(ws))
        await self.settle()

    async def tx_push(self, e, ws):
        await self.xfer([0x10 + e] + self._words(ws))
        await self.settle()

    async def _read(self, head, n):
        rx = await self.xfer(head + [0x00] + [0x5A] * (4 * n))
        await self.settle()
        got = self._unpack(rx[len(head) + 1:])
        want = [self.expect.popleft() for _ in range(n)]
        if head[0] in (0x02, 0x04, 0x06) and self.expect:
            self.expect.popleft()          # the word read ahead past the last one
        assert not self.expect, f"{len(self.expect)} read operations not returned"
        assert all(b == 0 for b in rx[:len(head) + 1]), f"MISO not 0 before read data: {rx}"
        for i, (g, w) in enumerate(zip(got, want)):
            assert w is None or g == w, f"read {head} word {i}: spi {g:#010x} model {w:#010x}"
        return got

    async def read_reg(self, addr, n=1):
        return await self._read([0x02, addr], n)

    async def read_imem(self, addr, n=1):
        return await self._read([0x04, addr], n)

    async def read_dmem(self, addr, n=1):
        return await self._read([0x06, addr >> 8, addr & 0xFF], n)

    async def rx_pop(self, e, n=1):
        return await self._read([0x20 + e], n)


@cocotb.test()
async def spi_registers(dut):
    """R2: register writes and reads, auto-increment, the R2 cycle-counter read,
    a partial word dropped at CS_n rise, and an unknown command ignored."""
    b = Bench(dut)
    await b.start()
    await b.write_reg(0x03, 0x00F0_5A00)                       # IRQ mask/enables
    assert (await b.read_reg(0x03))[0] == 0x00F0_5A00
    c0 = (await b.read_reg(0x04))[0]                           # `02 04 xx` + 4 bytes: CYCLE
    c1 = (await b.read_reg(0x04))[0]
    assert c1 > c0
    await b.write_reg(0x06, 0x0000_0009, 0x0000_0002)          # GPIO_OWN lo, hi in one go
    await b.read_reg(0x05, 4)                                  # 0x05..0x08 auto-increment
    await b.xfer([0x01, 0x0A, 0x00, 0x00, 0x00])               # partial word: dropped
    await b.settle()
    assert (await b.read_reg(0x0A))[0] == 0
    rx = await b.xfer([0x07, 0x01, 0x0A, 0, 0, 0, 1])          # unknown command
    await b.settle()
    assert rx == [0] * 7 and (await b.read_reg(0x0A))[0] == 0
    await b.write_reg(0x10, 0x0002_0000, 0x0000_1F00)          # engine 0 CLKDIV, EXECCTRL
    await b.read_reg(0x10, 4)


@cocotb.test()
async def spi_memories(dut):
    """R2, R3, R36: multi-word IMEM and DMEM writes and reads with
    auto-increment, across the DMEM bank boundary and the address wrap."""
    b = Bench(dut, seed=2)
    await b.start()
    rng = b.rng
    iw = [rng.getrandbits(32) for _ in range(6)]
    await b.write_imem(61, iw)                                 # banks 0 and 1
    assert await b.read_imem(61, 6) == iw
    await b.write_imem(254, iw[:3])                            # wraps to IMEM 0
    assert await b.read_imem(254, 3) == iw[:3]
    dw = [rng.getrandbits(32) for _ in range(5)]
    await b.write_dmem(509, dw)                                # crosses bank 0 -> 1
    assert await b.read_dmem(509, 5) == dw
    await b.write_dmem(1022, dw[:3])                           # wraps to DMEM 0
    assert await b.read_dmem(1022, 3) == dw[:3]
    await b.write_reg(0x08, 0x1B)                              # IMEM_MAP reversed
    await b.read_imem(61, 2)


@cocotb.test()
async def spi_program_and_fifos(dut):
    """R2, R4, R33: load an echo program and a pin toggler over SPI, push TX
    words, run, pop the echoed words, then pop an empty FIFO (0 and RXUNF)."""
    b = Bench(dut, seed=3)
    await b.start()
    echo = assemble("""
        .wrap_target
        pull
        out x, 32
        in x, 32
        push
        .wrap
    """, origin=0)
    blink = assemble("""
        set pindirs, 1
        .wrap_target
        set pins, 1 [3]
        set pins, 0 [5]
        .wrap
    """, origin=64)
    await b.write_imem(0, echo.words)
    await b.write_imem(64, blink.words)
    await b.write_reg(ENG_BASE(0) + 1, echo.wrap_bottom | echo.wrap_top << 8)
    await b.write_reg(ENG_BASE(1) + 1, blink.wrap_bottom | blink.wrap_top << 8)
    await b.write_reg(ENG_BASE(1) + 3, 0 << 15 | 1 << 16)      # SET_BASE 0, SET_COUNT 1
    await b.write_reg(ENG_BASE(1) + 4, 64)
    await b.write_reg(0x06, 2)                                 # GPIO0 -> engine 1
    words = [b.rng.getrandbits(32) for _ in range(3)]
    await b.tx_push(0, words)
    await b.write_reg(0x00, 0x3)                               # enable engines 0 and 1
    await b.settle(40)
    assert await b.rx_pop(0, 3) == words
    await b.rx_pop(0, 1)                                       # empty: 0, RXUNF
    assert (await b.read_reg(0x01))[0] >> 4 & 1
    await b.read_reg(0x50, 6)                                  # engine 0 debug block


@cocotb.test()
async def spi_random(dut):
    """Random host transactions at random legal SPI speeds while two engines
    run and the GPIO inputs change."""
    b = Bench(dut, seed=4)
    await b.start()
    rng = b.rng
    b.pad_fn = lambda c: (rng.getrandbits(5), rng.getrandbits(8)) if c % 37 == 0 else None
    echo = assemble("""
        .wrap_target
        pull
        in pins, 8
        push
        .wrap
    """, origin=0)
    await b.write_imem(0, echo.words)
    await b.write_reg(ENG_BASE(0) + 1, echo.wrap_bottom | echo.wrap_top << 8)
    await b.write_reg(0x00, 0x1)
    for _ in range(25):
        b.half = (rng.randint(61, 150), rng.randint(61, 150))
        op = rng.randrange(5)
        if op == 0:
            await b.tx_push(0, [rng.getrandbits(32) for _ in range(rng.randint(1, 3))])
        elif op == 1:
            await b.rx_pop(0, rng.randint(1, 3))
        elif op == 2:
            await b.read_reg(rng.choice([0x02, 0x04, 0x05, 0x50, 0x55]), rng.randint(1, 3))
        elif op == 3:
            a = 512 + rng.randrange(500)                       # bank 1: engine 1, disabled
            ws = [rng.getrandbits(32) for _ in range(rng.randint(1, 3))]
            await b.write_dmem(a, ws)
            assert await b.read_dmem(a, len(ws)) == ws
        else:
            a = 128 + rng.randrange(60)                        # bank 2: engine 2, disabled
            ws = [rng.getrandbits(32) for _ in range(rng.randint(1, 3))]
            await b.write_imem(a, ws)
            assert await b.read_imem(a, len(ws)) == ws
