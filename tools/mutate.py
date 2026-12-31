#!/usr/bin/env python3
"""Mutation testing: put one small bug at a time into a copy of the RTL and see
whether the tests notice. The files in rtl/ are never changed.

    python3 tools/mutate.py [--max 120] [--jobs 6] [--seed 1] [--out FILE] rtl/engine.v ...

Each mutant must pass lint (otherwise it does not count). It then runs the tests in
CHECKS, fastest first, until one fails: that test "killed" it. A mutant that passes
them all survived, and is either a hole in the tests or a change nobody can observe.
Most replays of recorded traffic take minutes and are left out, so the score is a
lower bound.
"""
import argparse
import json
import os
import random
import re
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Queue

ROOT = Path(__file__).resolve().parents[1]
# "test@i/n" runs part i of the tests that split over SHARD
QUICK = [f"replay_directed@{s}" for s in ("0/5", "2/5", "1/10", "6/10", "3/20", "4/20", "8/20", "14/20", "18/20", "19/20")]
CORE = [("core", f"lockstep_{t}") for t in ("directed_basics", "random_systems", "exec", "streams", *QUICK, "host_memory",
                                            "boundary_configs", "crc_random", "stuffing_bias", "mode_switch")] + [
        ("core_fast", "lockstep_random_systems"), ("core_fast", "lockstep_streams")]
TOP = [("top", None)]
CHECKS = {"host_spi.v": TOP, "tt_um_lucas_rigsby_protoemu.v": TOP}

# ---------------------------------------------------------------- mutation operators
SKIP_LINE = re.compile(r"^\s*(module|endmodule|input|output|inout|parameter|localparam|integer|"
                       r"`|for\s*\(|function|endfunction|generate|endgenerate|genvar)\b")

# ------------------------------------------------------------------ operators
REL = {"<=": ["<"], "<": ["<="], ">=": [">"], ">": [">="], "==": ["!="], "!=": ["=="]}
BINARY_PREV = re.compile(r"[\w)\]}']\s*$")


def expr_region(code):
    """Start index of the part of a line that is an expression (not the
    assignment target or a declaration's range)."""
    m = re.match(r"^\s*(assign\b[^=]*|(?:wire|reg|logic)\b[^=;]*?)=(?!=)", code)
    if m:
        return m.end()
    m = re.match(r"^\s*[\w\[\]:.+ ]+?(<=|=)(?!=)", code)       # procedural assignment
    if m and not re.match(r"^\s*(if|else|case|assign|wire|reg)\b", code):
        return m.end()
    if re.match(r"^\s*(if|else\s+if|\?|:|\(|\||&|\^|~|\w+\s*:)", code):
        return 0
    return None


def mutants_for_line(text, lineno):
    code = text.split("//", 1)[0]
    if not code.strip() or SKIP_LINE.match(code) or "_unused" in code:
        return []
    start = expr_region(code)
    if start is None:
        return []
    out = []

    def add(pos, old, new, op):
        out.append({"line": lineno, "col": pos, "old": old, "new": new, "op": op})

    region = code[start:]
    # relational / equality (skip << >>)
    for m in re.finditer(r"<<|>>|<=|>=|==|!=|<|>", region):
        tok = m.group()
        if tok in REL:
            for new in REL[tok]:
                add(start + m.start(), tok, new, "relational")
    # logical
    for m in re.finditer(r"&&|\|\|", region):
        add(start + m.start(), m.group(), "||" if m.group() == "&&" else "&&", "logical")
    # bitwise binary & | ^ (not reductions, not && ||)
    for m in re.finditer(r"(?<![&|])([&|^])(?![&|=])", region):
        if BINARY_PREV.search(region[:m.start()]):
            new = {"&": "|", "|": "&", "^": "&"}[m.group(1)]
            add(start + m.start(), m.group(1), new, "bitwise")
    # arithmetic + -
    for m in re.finditer(r"(?<![+\-])([+\-])(?![+\-:])", region):
        if BINARY_PREV.search(region[:m.start()]) and not re.search(r"\[[^\]]*$", region[:m.start()]):
            add(start + m.start(), m.group(1), "-" if m.group(1) == "+" else "+", "arithmetic")
    # sized constants +-1
    for m in re.finditer(r"(\d+)'([dhb])([0-9a-fA-F_]+)", region):
        size, base, digits = int(m[1]), m[2], m[3].replace("_", "")
        try:
            v = int(digits, {"d": 10, "h": 16, "b": 2}[base])
        except ValueError:
            continue
        for nv in (v + 1, v - 1):
            if 0 <= nv < (1 << size):
                fmt = {"d": str(nv), "h": format(nv, "X"), "b": format(nv, "b")}[base]
                add(start + m.start(), m.group(), f"{size}'{base}{fmt}", "constant")
    # negate a ternary condition
    for m in re.finditer(r"(\b[A-Za-z_][\w.]*(?:\[[^\]]*\])?|\([^()]*\))\s*\?", region):
        add(start + m.start(), m.group(1), f"!{m.group(1)}" if m.group(1).startswith("(")
            else f"!({m.group(1)})", "condition")
    # negate an if condition
    m = re.match(r"^(\s*(?:else\s+)?if\s*)\((.*)\)", code)
    if m and start == 0:
        depth, end = 0, None
        for j, ch in enumerate(code[len(m[1]):], len(m[1])):
            depth += ch == "("
            depth -= ch == ")"
            if depth == 0:
                end = j
                break
        if end:
            cond = code[len(m[1]):end + 1]
            add(len(m[1]), cond, f"(!{cond})", "if-condition")
    # shift a constant part-select down by one
    for m in re.finditer(r"\[(\d+):(\d+)\]", region):
        hi, lo = int(m[1]), int(m[2])
        if lo > 0:
            add(start + m.start(), m.group(), f"[{hi - 1}:{lo - 1}]", "part-select")
    return out


def find_mutants(path):
    lines = Path(path).read_text().split("\n")
    muts, in_formal = [], False
    for i, l in enumerate(lines, 1):
        if re.match(r"\s*`ifdef\s+FORMAL", l):
            in_formal = True
        if in_formal:
            if re.match(r"\s*`endif", l):
                in_formal = False
            continue
        for m in mutants_for_line(l, i):
            m["file"] = str(Path(path).resolve().relative_to(ROOT))
            muts.append(m)
    return muts


def apply(text, m):
    lines = text.split("\n")
    l = lines[m["line"] - 1]
    assert l[m["col"]:m["col"] + len(m["old"])] == m["old"], (m, l)
    lines[m["line"] - 1] = l[:m["col"]] + m["new"] + l[m["col"] + len(m["old"]):]
    return "\n".join(lines)


# ---------------------------------------------------------------- running
ENV = dict(os.environ, PATH=f"{ROOT}/.venv/bin:/opt/homebrew/bin:{os.environ['PATH']}")


def make(cmd, cwd, timeout):
    """True if the command passes. A hang counts as a failure, as it would in CI."""
    p = subprocess.Popen(["make", *cmd], cwd=cwd, env=ENV, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        return p.wait(timeout) == 0
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, 9)
        return False


def sim(proj, target, case, timeout=600):
    """cocotb's make succeeds even when a test fails, so read its results file."""
    tb = proj / "tb"
    for f in tb.glob("results*.xml"):
        f.unlink()
    case, _, shard = (case or "").partition("@")
    cmd = [target] + ([f"COCOTB_TESTCASE={case}"] if case else []) + ([f"SHARD={shard}"] if shard else [])
    ok = make(cmd, tb, timeout)
    res = list(tb.glob("results*.xml"))
    return ok and bool(res) and not any(re.search(r"<(failure|error)", f.read_text()) for f in res)


def new_copy(work, i):
    proj = Path(work) / str(i)
    skip = shutil.ignore_patterns("sim_build", "__pycache__", "results*.xml", "logs", "*.fst", "*.vcd", "runs")
    for d in ("rtl", "tb", "sw", "lint", "formal", "asic/t6_skeleton/test"):
        shutil.copytree(ROOT / d, proj / d, ignore=skip)
    shutil.copy(ROOT / "Makefile", proj / "Makefile")
    return proj


def one(m, pool):
    proj = pool.get()
    f = proj / m["file"]
    orig, t0 = f.read_text(), time.time()
    try:
        f.write_text(apply(orig, m))
        if not make(["lint"], proj, 120):
            m["verdict"] = "invalid"
            return m
        m["verdict"] = "SURVIVED"
        for target, case in CHECKS.get(f.name, CORE):
            if not sim(proj, target, case):
                m["verdict"], m["by"] = "killed", case or target
                break
        return m
    finally:
        f.write_text(orig)
        m["seconds"] = round(time.time() - t0)
        pool.put(proj)
        print(f"{m['file']}:{m['line']} {m['old']} -> {m['new']}: {m['verdict']} {m.get('by', '')} {m['seconds']}s",
              flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="+")
    ap.add_argument("--max", type=int, default=120)
    ap.add_argument("--jobs", type=int, default=6)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--out", default="mutation.json")
    a = ap.parse_args()
    muts = [m for f in a.files for m in find_mutants(f)]
    total = len(muts)
    random.Random(a.seed).shuffle(muts)
    muts = muts[:a.max]
    with tempfile.TemporaryDirectory(prefix="mutate_") as work:
        pool = Queue()
        for i in range(a.jobs):
            pool.put(new_copy(work, i))
        proj = pool.get()
        for chk in {c for f in a.files for c in CHECKS.get(Path(f).name, CORE)[:2]}:
            assert sim(proj, *chk), f"{chk} fails on the unmodified design"
        pool.put(proj)
        print(f"baseline passes; {len(muts)} of {total} mutants", flush=True)
        with ThreadPoolExecutor(a.jobs) as ex:
            res = list(ex.map(lambda m: one(m, pool), muts))
    valid = [m for m in res if m["verdict"] != "invalid"]
    killed = [m for m in valid if m["verdict"] == "killed"]
    print(f"score: {len(killed)} of {len(valid)} killed, {len(res) - len(valid)} did not pass lint")
    Path(a.out).write_text(json.dumps(dict(total=total, results=res), indent=1) + "\n")


if __name__ == "__main__":
    main()
