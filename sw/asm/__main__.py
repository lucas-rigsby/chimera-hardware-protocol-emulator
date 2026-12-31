"""Assemble a file, check its `.timing` limits and list the clks per loop (R38).

    PYTHONPATH=sw python3 -m asm sw/protocols/uart_tx/firmware.asm
"""
import argparse
import sys

from .asm import AsmError, assemble
from .timing import Analysis


def main() -> int:
    ap = argparse.ArgumentParser(prog="asm", description=__doc__.splitlines()[0])
    ap.add_argument("file")
    ap.add_argument("-D", action="append", default=[], metavar="NAME=VALUE", help="like .define")
    ap.add_argument("--hex", action="store_true", help="print the instruction words")
    a = ap.parse_args()
    try:
        defines = {n: int(v, 0) for n, v in (d.split("=", 1) for d in a.D)}
        with open(a.file) as f:
            p = assemble(f.read(), defines=defines, reject=False)
    except (AsmError, OSError, ValueError) as exc:
        print(f"{a.file}: {exc}", file=sys.stderr)
        return 1
    if a.hex:
        print("\n".join(f"{w:08x}" for w in p.words))
    s = {"period": "not set", "clkdiv": 1, "fast": False, **p.assume}
    print(f"{len(p.words)} instructions, PERIOD {s['period']}, CLKDIV {s['clkdiv']}, "
          f"{'fast' if s['fast'] else 'normal'} mode")
    for b in Analysis(p, **p.assume).loop_times():
        print(f"  loop  {b}")
    for b in p.bounds:
        print(f"  {'ok  ' if b.ok else 'FAIL'}  {b}")
    return 0 if all(b.ok for b in p.bounds) else 1


if __name__ == "__main__":
    sys.exit(main())
