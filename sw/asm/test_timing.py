"""R38: the `.timing` check, against the reference model and on the shipped firmware."""
import random
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from asm.asm import AsmError, assemble  # noqa: E402
from asm.timing import Analysis, TimingError  # noqa: E402
from iss.iss import ENG_BASE, Host, System  # noqa: E402

DEFINES = dict(IDLE=0, PH_A=0, PH_B=1, CPHA=0)       # build options of the SPI firmware
FIRMWARE = sorted((ROOT / "protocols").glob("*/firmware.asm"))


def random_program(rng: random.Random) -> str:
    """Counted and nested loops, branches on a pin, delays, and deadlines that are set
    before use. Nothing that waits for the outside world."""
    out, n = [], [0]

    def label(p):
        n[0] += 1
        return f"{p}{n[0]}"

    def delay():
        return f" [{rng.randint(1, 7)}]" if rng.random() < 0.3 else ""

    def block(depth, regs):
        for _ in range(rng.randint(1, 3)):
            k = rng.random()
            if k < 0.35:
                out.append("    " + rng.choice(["nop", "set pins, 1", "in pins, 1", "mov isr, ~osr",
                                                "wait 1 deadline+", "wait 1 deadline+"]) + delay())
            elif k < 0.5:
                skip = label("s")
                out.append(f"    jmp {rng.choice(['pin', '!pin'])}, {skip}" + delay())
                out.append("    nop" + delay())
                out.append(f"{skip}:")
            elif k < 0.6:
                out.append("    mov deadline, null")
                out.append("    wait 1 deadline+")
            elif depth and regs:
                r, top = regs[0], label("l")
                if rng.random() < 0.3:
                    out.append(f"    mov osr, {rng.choice(['null', '~null'])}")
                out.append(f"    set {r}, {rng.randint(0, 4)}")
                out.append(f"{top}:")
                block(depth - 1, regs[1:])
                out.append(f"    jmp {r}--, {top}" + delay())
            else:
                out.append(f"{label('p')}:")
                out.append("    nop")

    out += ["    set x, 5", "    mov deadline, x", ".wrap_target", "top:", "    wait 1 deadline+"]
    block(2, ["x", "y"])
    block(2, ["y", "x"])
    out += ["    mov deadline, null" if rng.random() < 0.4 else "    nop", ".wrap"]
    return "\n".join(out) + "\n"


def observe(prog, settings, clks, seed) -> list[tuple[int, int]]:
    """(clk, address) of every completed instruction, from the reference model."""
    s = System()
    h = Host(s)
    if settings["fast"]:
        h.fast_mode()
    div, per = round(settings["clkdiv"] * 256), round(settings["period"] * 256)
    h.load(0, prog, execctrl=14 << 16, shiftctrl=0x0C, pinctrl=0, clkdiv=div << 8)
    h.wr(ENG_BASE(0) + 12, per)
    done, run = [], s._execute

    def execute(e, old, en, gpio, cx, host_issue):
        run(e, old, en, gpio, cx, host_issue)
        if not en.stalled:
            done.append((s.cycle, old.pc))
    s._execute = execute
    h.wr(0x00, 1 | 1 << 8 if settings["fast"] else 1)    # DIVSYNC after a mode change
    rng = random.Random(seed)
    for _ in range(clks):
        s.step(ui_in=rng.getrandbits(5) << 3, uio_in=0)
    return done


def intervals(done, a, b, inside) -> set[int]:
    """Observed clks from label a to label b, as `.timing` defines them."""
    out, start = set(), None
    for clk, pc in done:
        if pc == b and start is not None:
            out.add(clk - start)
            start = None
        if pc == a:
            start = clk
        elif pc not in inside:
            start = None
    return out


@pytest.mark.parametrize("batch", range(4))
def test_bounds_hold_on_the_model(batch, monkeypatch):
    """Nothing seen on the reference model is ever outside the computed bounds, and in
    most cases the model reaches both of them, so they are not just wide."""
    monkeypatch.setattr("asm.timing.MAX_STATES", 20_000)
    got = [compare(s) for s in range(12 * batch, 12 * batch + 12)]
    checked, tight = sum(c for c, _ in got), sum(t for _, t in got)
    assert checked > 60 and tight > checked / 2, (checked, tight)


def compare(seed, clks=8_000):
    rng = random.Random(seed)
    settings = dict(period=rng.choice([rng.randint(60, 300), rng.randint(60 * 256, 300 * 256) / 256]),
                    clkdiv=rng.choice([1, 1, 1, 2, 4, 5, 7.5, rng.randint(256, 12 * 256) / 256]),
                    fast=rng.random() < 0.4)
    prog = assemble(random_program(rng))
    an = Analysis(prog, **settings)
    names = [n for n, a in prog.labels.items() if a < len(prog.words)]
    pairs = [(n, n) for n in names] + [tuple(rng.sample(names, 2)) for _ in range(6) if len(names) > 1]
    done, tight, checked = observe(prog, settings, clks, seed), 0, 0
    for frm, to in pairs:
        a, b = prog.labels[frm], prog.labels[to]
        try:
            lo, hi = an.bound(a, b)
        except TimingError as exc:
            assert re.search("not in a loop|no path|behind|states to search", str(exc)), exc
            continue
        seen = intervals(done, a, b, an.segment(a, b))
        if seen:
            checked += 1
            assert lo <= min(seen) and (hi is None or max(seen) <= hi), \
                f"{frm} to {to}: saw {min(seen)} to {max(seen)}, computed {lo} to {hi}, {settings}"
            tight += lo == min(seen) and hi == max(seen)
    return checked, tight


# ---------------------------------------------------------------- shipped firmware
@pytest.mark.parametrize("path", FIRMWARE, ids=lambda p: p.parent.name)
def test_firmware_keeps_its_limits(path):
    """Every shipped program assembles, so each of its `.timing` limits holds."""
    prog = assemble(path.read_text(), defines=DEFINES)
    assert len(prog.bounds) == len(prog.timing) and all(b.ok for b in prog.bounds)


UART = (ROOT / "protocols/uart_tx/firmware.asm").read_text()


def uart_bits(lo, hi, src=UART):
    return assemble(re.sub(r"\.timing.*", f".timing bit, bit, {lo}, {hi}", src))


def test_uart_bit_loop():
    """R38 example, with 4-clk turns: one bit is 434.03 clks, seen as 432 or 436."""
    b = uart_bits(432, 436).bounds[0]
    assert (b.lo, b.hi) == (432, 436)
    with pytest.raises(AsmError, match=r"line \d+: .timing one pass of bit: 432 to 436 clks, allowed 434 to 435"):
        uart_bits(434, 435)


def test_removed_delay_is_rejected():
    """R38: take a delay out and the assembler fails and says what it measured."""
    src = ".assume mode=fast\n.timing a, a, 12, 12\na:\n nop [3]\n nop\n jmp a\n"
    assert assemble(src).bounds[0].ok
    with pytest.raises(AsmError, match="one pass of a: 6 clks, allowed 12 to 12"):
        assemble(src.replace(" [3]", ""))


def bounds(src, **settings):
    b = assemble(src, settings=settings, reject=False).bounds[0]
    return b.error or (b.lo, b.hi)


def test_paths():
    """The slower branch, counted loops, and a loop that nothing bounds."""
    assert bounds(".timing a, b, 0, 0\na: nop\n jmp pin, b\n nop [2]\nb: nop") == (8, 20)
    assert bounds(".timing a, b, 0, 0\na: set x, 9\nl: jmp x--, l\nb: nop") == (44, 44)
    assert bounds(".timing a, b, 0, 0\na: out x, 4\nl: jmp x--, l\nb: nop") == (8, None)
    assert bounds(".timing a, b, 0, 0\na: nop\n pull\n wait 1 pin 0\nb: nop") == (12, 12)
    assert bounds(".timing a, b, 0, 0\na: nop\nb: nop\n nop", clkdiv=50) == (48, 52)


@pytest.mark.parametrize("src, error", [
    (".timing a, c, 0, 9\na: nop", "unknown label c"),
    (".timing a, a, 0, 9\na: nop\nb: jmp b", "not in a loop"),
    (".timing a, b, 0, 9\nb: nop\nl: jmp l\na: jmp a", "no path"),
    (".timing a, b, 0, 9\na: nop\n mov pc, x\nb: nop", "`mov pc`, whose target is data"),
    (".timing a, b, 0, 9\n mov deadline, null\na: wait 1 deadline+\nb: wait 1 deadline+", "add `.assume period"),
    (".timing a, b, 0", ".timing takes"),
    (".assume speed=3", ".assume takes"),
    (".assume period=50e6/0", "division"),
])
def test_errors(src, error):
    with pytest.raises(AsmError, match=re.escape(error)):
        assemble(src + "\n")
