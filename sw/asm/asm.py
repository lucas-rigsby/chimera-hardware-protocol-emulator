"""Assembler for the protocol_emulator engines (docs/isa.md).

R8 makes this the only producer of instruction encodings. Every field layout
below follows docs/isa.md sections 1-2 and section 9 (syntax).

>>> p = assemble('''
...     set x, 3
... loop:
...     jmp x--, loop
... ''')
>>> [hex(w) for w in p.words]
['0xe0010003', '0x10001']
>>> hex(encode_jmp('always', 7, delay=2))
'0x2000007'
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .timing import Analysis

# ---------------------------------------------------------------- encodings
OP = {"jmp": 0, "wait": 1, "in": 2, "out": 3, "pushpull": 4, "mov": 5, "irq": 6, "set": 7}

JMP_COND = {"always": 0, "!x": 1, "x--": 2, "!y": 3, "y--": 4, "x!=y": 5, "pin": 6,
            "!osre": 7, "pattern": 8, "timeout": 9, "stufferr": 10, "dend": 11,
            "stuffed": 12, "!pin": 13}
WAIT_SRC = {"gpio": 0, "pin": 1, "irq": 2, "deadline": 3, "pattern": 4, "deadline+": 5,
            "change": 6}
IN_SRC = {"pins": 0, "x": 1, "y": 2, "null": 3, "isr": 4, "osr": 5, "time": 6, "delta": 7}
OUT_DEST = {"pins": 0, "x": 1, "y": 2, "null": 3, "pindirs": 4, "pc": 5, "isr": 6,
            "deadline": 7, "deadline+": 8, "dptr": 9}
MOV_DEST = {"pins": 0, "x": 1, "y": 2, "pindirs": 3, "exec": 4, "pc": 5, "isr": 6, "osr": 7,
            "crc": 8, "deadline": 9, "deadline+": 10, "dptr": 11}
MOV_OP = {"": 0, "~": 1, "!": 1, "::": 2}
MOV_SRC = {"pins": 0, "x": 1, "y": 2, "null": 3, "status": 4, "isr": 5, "osr": 6, "crc": 7,
           "time": 8, "delta": 9, "since": 10}
IRQ_MODE = {"set": 0, "clear": 1, "wait": 2}
SET_DEST = {"pins": 0, "x": 1, "y": 2, "pindirs": 3, "stuff": 4}


class AsmError(ValueError):
    pass


def _word(op: int, args: int, delay: int = 0, side: int = 0) -> int:
    if not 0 <= delay <= 31:
        raise AsmError(f"delay {delay} out of range 0-31")
    if not 0 <= side <= 31:
        raise AsmError(f"side-set field {side} out of range")
    assert 0 <= args < (1 << 19)
    return (op << 29) | (delay << 24) | (side << 19) | args


def _n5(n: int) -> int:
    if not 1 <= n <= 32:
        raise AsmError(f"bit count {n} out of range 1-32")
    return n & 31  # 32 encodes as 0


def encode_jmp(cond: str, addr: int, delay=0, side=0) -> int:
    if not 0 <= addr <= 255:
        raise AsmError(f"jump address {addr} out of range")
    return _word(OP["jmp"], (JMP_COND[cond] << 15) | addr, delay, side)


def encode_wait(pol: int, src: str, idx: int = 0, timeout=False, delay=0, side=0) -> int:
    if src in ("deadline", "deadline+", "pattern", "change") and pol != 1:
        raise AsmError(f"wait {src} requires polarity 1")
    if src in ("deadline", "deadline+") and timeout:
        raise AsmError(f"wait {src} cannot take a timeout")
    lim = 7 if src == "irq" else 31
    if not 0 <= idx <= lim:
        raise AsmError(f"wait index {idx} out of range")
    return _word(OP["wait"], (pol << 18) | (WAIT_SRC[src] << 15) | (int(timeout) << 14) | idx,
                 delay, side)


def encode_in(src: str, n: int, delay=0, side=0) -> int:
    return _word(OP["in"], (IN_SRC[src] << 16) | _n5(n), delay, side)


def encode_out(dest: str, n: int, delay=0, side=0) -> int:
    return _word(OP["out"], (OUT_DEST[dest] << 15) | _n5(n), delay, side)


def encode_push(iffull=False, block=True, delay=0, side=0, ifnotempty=False) -> int:
    if iffull and ifnotempty:
        raise AsmError("push cannot take both iffull and ifnotempty")
    return _word(OP["pushpull"], (0 << 18) | (int(iffull) << 17) | (int(block) << 16)
                 | (int(ifnotempty) << 15), delay, side)


def encode_pull(ifempty=False, block=True, delay=0, side=0) -> int:
    return _word(OP["pushpull"], (1 << 18) | (int(ifempty) << 17) | (int(block) << 16), delay, side)


def encode_mov(dest: str, src: str, op: str = "", delay=0, side=0) -> int:
    return _word(OP["mov"], (MOV_DEST[dest] << 15) | (MOV_OP[op] << 13) | (MOV_SRC[src] << 9),
                 delay, side)


def encode_irq(mode: str, idx: int, delay=0, side=0) -> int:
    if not 0 <= idx <= 7:
        raise AsmError(f"irq index {idx} out of range 0-7")
    return _word(OP["irq"], (IRQ_MODE[mode] << 17) | idx, delay, side)


def encode_set(dest: str, value: int, delay=0, side=0) -> int:
    lim = 0xFFFF if dest in ("x", "y") else 255      # isa v4: 16-bit immediate for x/y
    if not 0 <= value <= lim:
        raise AsmError(f"set {dest} value {value} out of range 0-{lim}")
    return _word(OP["set"], (SET_DEST[dest] << 16) | value, delay, side)


def nop(delay=0, side=0) -> int:
    return encode_mov("y", "y", delay=delay, side=side)


# ---------------------------------------------------------------- assembler
@dataclass
class Program:
    words: list[int]
    origin: int = 0
    wrap_bottom: int = 0
    wrap_top: int = 0
    side_count: int = 0
    side_opt: bool = False
    side_pindir: bool = False
    labels: dict[str, int] = field(default_factory=dict)
    timing: list[tuple] = field(default_factory=list)   # R38 annotations (from, to, min, max)
    lines: list[int] = field(default_factory=list)      # source line of each word
    assume: dict = field(default_factory=dict)          # settings the R38 limits hold for
    bounds: list = field(default_factory=list)          # R38 result per annotation (asm.timing.Bound)

    def execctrl_fields(self) -> dict:
        """Fields the host must program into EXECCTRL (docs/regmap.md)."""
        return dict(WRAP_BOTTOM=self.wrap_bottom, WRAP_TOP=self.wrap_top,
                    SIDE_COUNT=self.side_count, SIDE_OPT=int(self.side_opt),
                    SIDE_PINDIR=int(self.side_pindir))


_TOKEN = re.compile(r"\s*,\s*|\s+")


def _num(tok: str) -> int:
    return int(tok, 0)


def _clks(tok: str) -> float:
    """A number of clks, or a ratio such as 50e6/115200, to the 1/256 clk of the registers."""
    num, _, den = tok.partition("/")
    return round(float(num) / float(den or 1) * 256) / 256


def _assume(toks: list[str]) -> dict:
    """`.assume period=50e6/115200, clkdiv=1, mode=fast`: the settings that the
    `.timing` limits are meant for. The defaults are CLKDIV 1 and normal mode."""
    out = {}
    for t in toks:
        key, eq, v = t.partition("=")
        if key in ("period", "clkdiv") and eq:
            out[key] = _clks(v)
            if not 0 < out[key] < (1 << 16):
                raise AsmError(f"{key} {v} out of range")
        elif key == "mode" and v in ("fast", "normal"):
            out["fast"] = v == "fast"
        else:
            raise AsmError(f".assume takes period=, clkdiv= and mode=fast|normal, not {t!r}")
    return out


def assemble(text: str, origin: int = 0, defines: dict | None = None,
             settings: dict | None = None, reject: bool = True) -> Program:
    """Two-pass assembler. Labels resolve to absolute addresses (origin + offset).

    Every `.timing` limit is checked over all paths (R38, asm/timing.py), at the settings
    of `.assume`; `settings` (period, clkdiv, fast) overrides those. A program that can
    break a limit is rejected, unless `reject` is False: then see `Program.bounds`."""
    defines = dict(defines or {})
    lines = []
    side_count, side_opt, side_pindir = 0, False, False
    wrap_target = wrap = None
    timing: list[tuple] = []
    timing_lines: list[int] = []
    assume: dict = {}
    labels: dict[str, int] = {}
    pc = origin
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = re.split(r";|//", raw, 1)[0].strip()
        if not line:
            continue
        while (m := re.match(r"([A-Za-z_]\w*):\s*(.*)", line)):
            labels[m.group(1)] = pc
            line = m.group(2).strip()
        if not line:
            continue
        if line.startswith("."):
            toks = line.split()
            d = toks[0]
            if d == ".side_set":
                side_count = _num(toks[1])
                side_opt = "opt" in toks[2:]
                side_pindir = "pindirs" in toks[2:]
                if side_count > (4 if side_opt else 5):
                    raise AsmError(f"line {lineno}: side-set count too large")
            elif d == ".wrap_target":
                wrap_target = pc
            elif d == ".wrap":
                wrap = pc - 1
            elif d == ".origin":
                pc = origin = _num(toks[1])
            elif d == ".timing":
                f = [t.strip() for t in line[len(".timing"):].split(",")]
                try:
                    frm, to, lo, hi = f[0], f[1], _num(f[2]), _num(f[3])
                except (IndexError, ValueError):
                    raise AsmError(f"line {lineno}: .timing takes <from>, <to>, <min>, <max>") from None
                timing.append((frm, to, lo, hi))
                timing_lines.append(lineno)
            elif d == ".assume":
                try:
                    assume.update(_assume([t for t in _TOKEN.split(line)[1:] if t]))
                except (ValueError, ZeroDivisionError) as exc:
                    raise AsmError(f"line {lineno}: {exc}") from None
            elif d == ".define":
                defines[toks[1]] = _num(toks[2])
            else:
                raise AsmError(f"line {lineno}: unknown directive {d}")
            continue
        lines.append((lineno, pc, line))
        pc += 1

    def val(tok: str) -> int:
        if tok in labels:
            return labels[tok]
        if tok in defines:
            return defines[tok]
        return _num(tok)

    words = []
    for lineno, addr, line in lines:
        try:
            words.append(_assemble_line(line, val, side_count, side_opt))
        except (AsmError, KeyError, ValueError, IndexError) as exc:
            raise AsmError(f"line {lineno}: {line!r}: {exc}") from None
    end = origin + len(words) - 1
    prog = Program(words=words, origin=origin,
                   wrap_bottom=origin if wrap_target is None else wrap_target,
                   wrap_top=end if wrap is None else wrap,
                   side_count=side_count, side_opt=side_opt, side_pindir=side_pindir,
                   labels=labels, timing=timing, lines=[ln for ln, _, _ in lines],
                   assume={**assume, **(settings or {})})
    if timing:
        prog.bounds = _limits(tuple(sorted(prog.assume.items())), prog)
        for lineno, b in zip(timing_lines, prog.bounds):
            if reject and not b.ok:
                raise AsmError(f"line {lineno}: .timing {b}")
    return prog


_checked: dict = {}


def _limits(settings: tuple, prog: Program) -> list:
    """The R38 results, remembered: test benches assemble the same source many times."""
    key = (tuple(prog.words), prog.origin, prog.wrap_bottom, prog.wrap_top, settings,
           tuple(prog.timing), tuple(sorted(prog.labels.items())))
    if key not in _checked:
        _checked[key] = Analysis(prog, **dict(settings)).limits()
    return _checked[key]


def _assemble_line(line: str, val, side_count: int, side_opt: bool) -> int:
    delay = 0
    m = re.search(r"\[\s*(\w+)\s*\]\s*$", line)
    if m:
        delay = val(m.group(1))
        line = line[:m.start()].strip()
    side = 0
    m = re.search(r"\bside\s+(\w+)\s*$", line)
    if m:
        v = val(m.group(1))
        if v >= (1 << side_count):
            raise AsmError("side-set value too wide")
        side = v | (16 if side_opt else 0)
        line = line[:m.start()].strip()
    elif side_count and not side_opt:
        raise AsmError("side-set value required (.side_set without opt)")
    toks = [t for t in _TOKEN.split(line) if t]
    mn, raw = toks[0].lower(), toks[1:]
    a = [t.lower() for t in raw]
    kw = dict(delay=delay, side=side)
    if mn == "nop":
        return nop(**kw)
    if mn == "jmp":
        if len(a) == 1:
            return encode_jmp("always", val(toks[1]), **kw)
        return encode_jmp(a[0], val(toks[2]), **kw)
    if mn == "wait":
        pol, src = _num(a[0]), a[1]
        timeout = a[-1] == "timeout"
        rest = raw[2:-1] if timeout else raw[2:]
        idx = val(rest[0]) if rest else 0
        return encode_wait(pol, src, idx, timeout, **kw)
    if mn == "in":
        return encode_in(a[0], val(raw[1]), **kw)
    if mn == "out":
        return encode_out(a[0], val(raw[1]), **kw)
    if mn in ("push", "pull"):
        cond = ("iffull" if mn == "push" else "ifempty") in a
        block = "noblock" not in a
        if mn == "push":
            return encode_push(cond, block, ifnotempty="ifnotempty" in a, **kw)
        if "ifnotempty" in a:
            raise AsmError("ifnotempty is for push only")
        return encode_pull(cond, block, **kw)
    if mn == "mov":
        src = a[1]
        op = ""
        for o in ("::", "~", "!"):
            if src.startswith(o):
                op, src = o, src[len(o):]
                break
        return encode_mov(a[0], src, op, **kw)
    if mn == "irq":
        if len(a) == 1:
            return encode_irq("set", val(raw[0]), **kw)
        return encode_irq(a[0], val(raw[1]), **kw)
    if mn == "set":
        return encode_set(a[0], val(raw[1]), **kw)
    raise AsmError(f"unknown mnemonic {mn}")
