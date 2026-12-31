"""Static check of `.timing` limits (R38).

`.timing a, b, min, max` limits the clks from label a to label b over every path.
The time of a label is the turn in which its instruction completes, so for a label on
a WAIT it is the turn that releases it.

- a != b: every path from a to the next b that does not pass a again.
- a == b: one pass of the innermost loop that contains a.

The cycle model is that of docs/isa.md section 3: turns T clks apart, the CLKDIV
divider, delays, and deadlines with their fraction. The assumptions are:

- WAIT on a pin, flag, pattern or change, PUSH, PULL, autopush, autopull and IRQ WAIT
  never stall (R38). Deadline waits do, because their length is known.
- A deadline that comes from data (`mov deadline, osr`) is met on time.
- A program sets its deadline before it waits for it. A path that does not (an I2C
  data byte before any START, say) is wrong use by the host, and is left out.
- The host does not touch the engine, and IMEM and DMEM are free.
- A jump on data, a pin or a flag can go either way. X, Y, ISR and OSR are followed
  while their value is known, so counted loops run the right number of times.

The program is searched state by state, so a result covers all paths and all phases
of the fraction, not only those one simulation happens to take.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, replace
from functools import cached_property
from heapq import heappop, heappush
from typing import NamedTuple

M32 = 0xFFFFFFFF
MAX_STATES = 200_000
JMP, WAIT, IN, OUT, PUSHPULL, MOV, IRQ, SET = range(8)
REGS = ("x", "y", "isr", "osr")


UNSET = "unset"                         # the deadline before the program sets it
LATE = "late"                           # more than 4 periods behind (and 1024 clks)
NOT_CLKS = (None, UNSET, LATE)


class TimingError(ValueError):
    pass


@dataclass(frozen=True)
class Bound:
    """Result for one `.timing` line or one loop."""
    frm: str
    to: str
    min: int | None = None              # the limits
    max: int | None = None
    lo: int | None = None               # what the program can take
    hi: int | None = None               # None with an lo: no upper bound
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error and self.hi is not None and self.min <= self.lo and self.hi <= self.max

    def __str__(self):
        name = f"{self.frm} to {self.to}" if self.frm != self.to else f"one pass of {self.frm}"
        if self.error:
            return f"{name}: {self.error}"
        took = f"{self.lo} clks" if self.lo == self.hi else \
            f"{self.lo} to {self.hi} clks" if self.hi is not None else f"{self.lo} clks or more, without limit"
        return f"{name}: {took}" + (f", allowed {self.min} to {self.max}" if self.min is not None else "")


class State(NamedTuple):
    """An engine about to try the instruction at pc. None = not known.
    dl is the deadline minus the current CYCLE, or UNSET or LATE; pacc its fraction; cnt and acc the divider."""
    pc: int
    x: int | None = None
    y: int | None = None
    isr: int | None = None
    osr: int | None = None
    dl: int | None = None
    pacc: int | None = None
    cnt: int = 0
    acc: int = 0


def _bitrev(v: int) -> int:
    return int(f"{v:032b}"[::-1], 2)


class Analysis:
    def __init__(self, prog, period: float | None = None, clkdiv: float = 1.0, fast: bool = False):
        self.p = prog
        self.T = 2 if fast else 4
        self.period = None if period is None else round(period * 256)
        div = round(clkdiv * 256)
        self.n, self.nfrac = div >> 8, div & 0xFF
        if self.n < self.T:                                 # a slot every turn (isa 3.1)
            self.n, self.nfrac = self.T, 0
        self.every_turn = self.n == self.T and not self.nfrac
        self.late_limit = max(1024, 4 * (self.period or 0) >> 8)
        self.base = prog.origin
        self.code = {self.base + i: w for i, w in enumerate(prog.words)}
        self.targets = sorted(a for a in set(prog.labels.values()) if a in self.code)
        self.succ = {pc: self._successors(pc) for pc in self.code}
        self._reached: list[State] | None = None
        self.measuring = False

    # ------------------------------------------------------------ control flow
    def _next(self, pc: int) -> int:
        return self.p.wrap_bottom if pc == self.p.wrap_top else (pc + 1) & 0xFF

    def _computed(self, pc: int) -> str:
        """Name of an instruction whose successor is data, else ''."""
        w = self.code[pc]
        op, dest = w >> 29, w >> 15 & 15
        return ("out pc" if op == OUT and dest == 5 else "mov pc" if op == MOV and dest == 5 else
                "mov exec" if op == MOV and dest == 4 else "")

    def _successors(self, pc: int) -> tuple[int, ...]:
        w = self.code[pc]
        if self._computed(pc).endswith("pc"):
            return tuple(self.targets)
        out = [self._next(pc)]
        if w >> 29 == JMP:
            out = [w & 0xFF] + (out if w >> 15 & 15 else [])
        return tuple(dict.fromkeys(a for a in out if a in self.code))

    def _reach(self, start, inside=None) -> set[int]:
        seen, todo = set(start), list(start)
        while todo:
            for q in self.succ[todo.pop()]:
                if q not in seen and (inside is None or q in inside):
                    seen.add(q)
                    todo.append(q)
        return seen

    @cached_property
    def back_edges(self) -> list[tuple[int, set[int]]]:
        """(header, body) of the natural loop of each back edge: a jump to an address
        that every path to the jump has already passed."""
        roots = [self.base] + [t for t in self.targets if t not in self._reach([self.base])]
        nodes = self._reach(roots)
        pred = {n: [m for m in nodes if n in self.succ[m]] for n in nodes}
        dom = {n: {n} if n in roots else set(nodes) for n in nodes}
        changed = True
        while changed:
            changed = False
            for n in nodes:
                if n not in roots:
                    new = {n} | set.intersection(*(dom[m] for m in pred[n]))
                    if new != dom[n]:
                        dom[n], changed = new, True
        out = []
        for u in sorted(nodes):
            for h in self.succ[u]:
                if h in dom[u]:
                    body, todo = {h}, [u]
                    while todo:
                        n = todo.pop()
                        if n not in body:
                            body.add(n)
                            todo += pred[n]
                    out.append((h, body))
        return out

    def loop(self, a: int) -> set[int]:
        """The innermost loop that contains a. Two jumps back to the same address make
        one loop, unless one of them closes an outer loop: it then goes round another
        loop on the way."""
        heads: dict[int, list[set[int]]] = {}
        for h, body in self.back_edges:
            heads.setdefault(h, []).append(body)
        for h, bodies in heads.items():
            heads[h] = [b for b in bodies if not any(
                c < b and any(g != h and g in b and g not in c for g in heads) for c in bodies)]
        own = [set().union(*bodies) for bodies in heads.values() if a in set().union(*bodies)]
        if not own:
            raise TimingError("the label is not in a loop")
        return min(own, key=len)

    def segment(self, a: int, b: int) -> set[int]:
        """Addresses on the measured paths, a and b included."""
        if a == b:
            return self.loop(a)
        fwd, todo = {a}, [a]                                # from a, stopping at b
        while todo:
            for q in self.succ[todo.pop()]:
                if q not in fwd:
                    fwd.add(q)
                    if q != b:
                        todo.append(q)
        back, todo = {b}, [b]                               # to b, stopping at a
        while todo:
            n = todo.pop()
            for m in fwd - {b}:
                if n in self.succ[m] and m not in back:
                    back.add(m)
                    if m != a:
                        todo.append(m)
        if a not in back:
            raise TimingError("no path leads from one to the other")
        return back

    # ------------------------------------------------------------ data flow
    def _uses(self, pc: int, inside=None, live=None) -> tuple[set[str], set[str]]:
        """(registers the timing may depend on, registers overwritten) at pc. `live`:
        the registers that matter afterwards."""
        w = self.code[pc]
        op = w >> 29
        if op == JMP:
            cond = w >> 15 & 15
            used = {1: {"x"}, 2: {"x"}, 3: {"y"}, 4: {"y"}, 5: {"x", "y"}}.get(cond, set())
            if inside is not None and sum(q in inside for q in self.succ[pc]) < 2:
                used = set()                                # only one way stays inside
            return used, set()
        if op == WAIT:
            return ({"dl"} if w >> 15 & 7 in (3, 5) else set()), set()
        if op == IN:
            return set(), {"isr"}
        if op == OUT:
            return ({"dl"} if w >> 15 & 15 == 8 else set()), \
                {1: {"x"}, 2: {"y"}, 6: {"isr"}, 7: {"dl"}}.get(w >> 15 & 15, set()) | {"osr"}
        if op == PUSHPULL:
            return set(), ({"osr"} if w >> 18 & 1 else {"isr"})
        if op == SET:
            return set(), {1: {"x"}, 2: {"y"}}.get(w >> 16 & 7, set())
        if op == MOV:
            src = {1: {"x"}, 2: {"y"}, 5: {"isr"}, 6: {"osr"}}.get(w >> 9 & 15, set())
            dest = {1: "x", 2: "y", 6: "isr", 7: "osr", 9: "dl", 10: "dl"}.get(w >> 15 & 15)
            if dest is None:
                return set(), set()
            if live is not None and dest not in live:       # `nop` is mov y, y
                src = set()
            return src | ({"dl"} if w >> 15 & 15 == 10 else set()), {dest}
        return set(), set()

    def _live(self, inside=None, end: int | None = None) -> dict[int, set[str]]:
        """Registers whose value at pc can still change the timing. Dropping the
        others is what keeps the search small."""
        nodes = self.code if inside is None else inside
        live = {n: set() for n in nodes}
        changed = True
        while changed:
            changed = False
            for n in nodes:
                after = set().union(*(live[q] if q != end else ({"dl"} & self._uses(q)[0])
                                      for q in self.succ[n] if q in live))
                used, dead = self._uses(n, inside, after)
                new = used | (after - dead)
                if new != live[n]:
                    live[n], changed = new, True
        return live

    def _project(self, s: State, live: set[str]) -> State:
        """Forget what no longer matters, and stop counting how late a deadline is once
        it is hopeless: that keeps a polling loop from having endless states."""
        drop = {r: None for r in REGS if r not in live and getattr(s, r) is not None}
        if "dl" not in live:
            drop["dl"] = None
        elif s.dl not in NOT_CLKS and s.dl < -self.late_limit:
            drop["dl"] = LATE
        return s._replace(**drop) if drop else s

    # ------------------------------------------------------------ cycle model
    def _slot(self, cnt: int, acc: int) -> tuple[int, int, int]:
        """(clks to the next slot, divider state there), as Engine._slot in sw/iss."""
        if self.every_turn:
            return self.T, 0, 0
        acc += self.nfrac
        cnt += self.n - self.T + (acc >> 8)
        turns = max(0, -(-(cnt - self.T + 1) // self.T))
        return self.T * (turns + 1), cnt - turns * self.T, acc & 0xFF

    def _stall(self, s: State) -> tuple[int, State]:
        """(clks until the instruction at s completes, the state at that turn)."""
        w = self.code[s.pc]
        if w >> 29 != WAIT or w >> 15 & 7 not in (3, 5) or s.dl in NOT_CLKS or s.dl <= 0:
            return 0, s
        if self.every_turn:
            dt = -(-s.dl // self.T) * self.T
            return dt, s._replace(dl=s.dl - dt)
        dt, cnt, acc = 0, s.cnt, s.acc
        while s.dl > dt:
            d, cnt, acc = self._slot(cnt, acc)
            dt += d
        return dt, s._replace(dl=s.dl - dt, cnt=cnt, acc=acc)

    def step(self, s: State) -> list[tuple[int, State]]:
        """Run the instruction at s: [(clks to the next instruction, state there)]."""
        w = self.code[s.pc]
        op, delay = w >> 29, w >> 24 & 31
        if s.dl == UNSET and op == WAIT and w >> 15 & 7 in (3, 5):
            return []
        dt, s = self._stall(s)
        nxt = self._next(s.pc)
        outs = [s._replace(pc=nxt)]
        if op == JMP:
            cond, to = w >> 15 & 15, w & 0xFF
            yes, no = s._replace(pc=to), s._replace(pc=nxt)
            if cond == 0:
                outs = [yes]
            elif cond in (1, 2, 3, 4):
                r = "x" if cond < 3 else "y"
                v = getattr(s, r)
                if cond in (1, 3):                          # !x: refine an unknown value
                    outs = [yes._replace(**{r: 0}), no] if v is None else [yes if v == 0 else no]
                elif v is None:                             # x--
                    outs = [yes, no._replace(**{r: M32})]
                else:
                    outs = [(yes if v else no)._replace(**{r: (v - 1) & M32})]
            elif cond == 5 and s.x is not None and s.y is not None:
                outs = [yes if s.x != s.y else no]
            else:
                outs = [yes, no]
        elif op == WAIT and w >> 15 & 7 in (3, 5):
            # an unknown deadline is met on time: it fell due since the previous turn
            if s.dl == LATE and self.measuring:
                raise TimingError("the deadline can fall more than 4 periods behind")
            late = [s.dl] if s.dl is not None else [-r for r in range(self.T)]
            if w >> 15 & 7 == 5:
                outs = []
                for dl in late:
                    if self.period is None:
                        raise TimingError("depends on PERIOD: add `.assume period=<clks>`")
                    whole, frac = self.period >> 8, self.period & 0xFF
                    if dl == LATE:
                        outs.append(s._replace(pc=nxt))
                    elif s.pacc is not None:
                        a = s.pacc + frac
                        outs.append(s._replace(pc=nxt, dl=dl + whole + (a >> 8), pacc=a & 0xFF))
                    else:
                        outs += [s._replace(pc=nxt, dl=dl + whole + c) for c in ((0, 1) if frac else (0,))]
            else:
                outs = [s._replace(pc=nxt, dl=dl) for dl in late]
        elif op == IN:
            outs = [s._replace(pc=nxt, isr=None)]
        elif op == OUT:
            dest = w >> 15 & 15
            ch = {1: dict(x=None), 2: dict(y=None), 6: dict(isr=None), 7: dict(dl=None),
                  8: dict(dl=None)}.get(dest, {})
            outs = [s._replace(pc=t, **{**ch, "osr": None})
                    for t in (self.succ[s.pc] if dest == 5 else (nxt,))]
        elif op == PUSHPULL:
            outs = [s._replace(pc=nxt, **({"osr": None} if w >> 18 & 1 else {"isr": None}))]
        elif op == SET:
            r = {1: "x", 2: "y"}.get(w >> 16 & 7)
            if r:
                outs = [s._replace(pc=nxt, **{r: w & 0xFFFF})]
        elif op == MOV:
            dest, mop = w >> 15 & 15, w >> 13 & 3
            v = {1: s.x, 2: s.y, 3: 0, 5: s.isr, 6: s.osr}.get(w >> 9 & 15)
            if v is not None:
                v = ~v & M32 if mop == 1 else _bitrev(v) if mop == 2 else v
            r = {1: "x", 2: "y", 6: "isr", 7: "osr"}.get(dest)
            if r:
                outs = [s._replace(pc=nxt, **{r: v})]
            elif dest == 5:
                outs = [s._replace(pc=t) for t in self.succ[s.pc]]
            elif dest == 9:                                 # D := CYCLE + 1 + data
                outs = [s._replace(pc=nxt, dl=None if v is None else self._signed(1 + v))]
            elif dest == 10:
                outs = [s._replace(pc=nxt, dl=None if v is None or s.dl in NOT_CLKS else self._signed(s.dl + v))]
            elif dest == 4:
                delay = 0
        cnt, acc = s.cnt, s.acc
        for _ in range(delay + 1):
            d, cnt, acc = self._slot(cnt, acc)
            dt += d
            outs = [o._replace(dl=o.dl - d) if o.dl not in NOT_CLKS else o for o in outs]
        return [(dt, o._replace(cnt=cnt, acc=acc)) for o in outs if o.pc in self.code]

    @staticmethod
    def _signed(v: int) -> int:
        v &= M32
        return v - (1 << 32) if v >> 31 else v

    # ------------------------------------------------------------ search
    def reached(self) -> list[State]:
        """Every state the program can be in, from its first instruction on. The
        fraction is left open here (a carry may or may not happen)."""
        self.measuring = False
        if self._reached is None:
            live = self._live()
            roots = [self.base] + [t for t in self.targets if t not in self._reach([self.base])]
            seen = {self._project(State(pc, dl=UNSET, cnt=0 if self.every_turn else self.T - 1), live[pc])
                    for pc in roots}
            todo = deque(seen)
            while todo:
                for _, s in self.step(todo.popleft()):
                    s = self._project(s, live[s.pc])
                    if s not in seen:
                        seen.add(s)
                        todo.append(s)
                        if len(seen) > MAX_STATES:
                            raise TimingError(f"more than {MAX_STATES} states to search")
            self._reached = list(seen)
        return self._reached

    def bound(self, a: int, b: int) -> tuple[int, int | None]:
        """(shortest, longest) clks from a to b; longest None = no limit."""
        inside = self.segment(a, b)
        for pc in inside - ({b} if a != b else set()):
            if self._computed(pc):
                raise TimingError(f"a path runs through `{self._computed(pc)}`, whose target is data")
        live = self._live(inside, end=b)
        if live[a] or not self.every_turn:
            starts = {self._project(s, live[a]) for s in self.reached() if s.pc == a}
        else:
            starts = {State(a)}
        if not starts:
            raise TimingError("no path reaches it with the deadline set")
        if self.period is not None and self.period & 0xFF:
            f = self.period & 0xFF
            step = f & -f                                   # the fractions that can occur
            starts = {s._replace(pacc=v) for s in starts for v in range(0, 256, step)}
        else:
            starts = {s._replace(pacc=0) for s in starts}

        self.measuring = True

        # time from s to the completion of b, by depth-first search; a state met again
        # on the way to b is a loop that nothing ends
        best: dict[State, tuple[float, float]] = {}
        INF = float("inf")

        def follow(s: State) -> list[tuple[int, State]]:
            return [(d, q if q.pc == b else self._project(q, live[q.pc]))
                    for d, q in self.step(s) if q.pc in inside]

        lo_all, hi_all = INF, -INF
        for s0 in starts:
            first = self._stall(s0)[0]                      # measured from a's completion
            open_: set[State] = set()
            root_key = ("start", s0)
            stack = [[root_key, follow(s0), 0, INF, -INF]]
            while stack:
                top = stack[-1]
                key, nexts, i = top[0], top[1], top[2]
                if i == len(nexts):
                    stack.pop()
                    best[key] = (top[3], top[4])
                    open_.discard(key)
                    continue
                d, q = nexts[i]
                if q.pc == b:
                    v = self._stall(q)[0]
                    top[3], top[4] = min(top[3], d + v), max(top[4], d + v)
                    top[2] += 1
                elif q in best:
                    top[3], top[4] = min(top[3], d + best[q][0]), max(top[4], d + best[q][1])
                    top[2] += 1
                elif q in open_:
                    top[4] = INF
                    top[2] += 1
                else:
                    if len(best) > MAX_STATES:
                        raise TimingError(f"more than {MAX_STATES} states to search")
                    open_.add(q)
                    stack.append([q, follow(q), 0, INF, -INF])
            lo, hi = best[root_key]
            if hi == INF:                                   # loops cut the search short
                lo = self._shortest(s0, b, follow)
            lo_all, hi_all = min(lo_all, lo - first), max(hi_all, hi - first)
        if lo_all == INF:
            raise TimingError("no path leads from one to the other")
        return int(lo_all), None if hi_all == INF else int(hi_all)

    def _shortest(self, s0: State, b: int, follow) -> float:
        dist, heap, n = {}, [(0, 0, s0, False)], 0
        while heap:
            t, _, s, done = heappop(heap)
            if done:
                return t
            if s in dist and n:
                continue
            dist[s] = t
            for d, q in follow(s):
                n += 1
                if q.pc == b:
                    heappush(heap, (t + d + self._stall(q)[0], n, q, True))
                elif q not in dist:
                    heappush(heap, (t + d, n, q, False))
        return float("inf")

    # ------------------------------------------------------------ results
    def _address(self, label: str) -> int:
        if label not in self.p.labels:
            raise TimingError(f"unknown label {label}")
        if self.p.labels[label] not in self.code:
            raise TimingError(f"no instruction follows label {label}")
        return self.p.labels[label]

    def _result(self, r: Bound) -> Bound:
        try:
            lo, hi = self.bound(self._address(r.frm), self._address(r.to))
            return replace(r, lo=lo, hi=hi)
        except TimingError as exc:
            return replace(r, error=str(exc))

    def limits(self) -> list[Bound]:
        """One result per `.timing` line."""
        return [self._result(Bound(*t)) for t in self.p.timing]

    def loop_times(self) -> list[Bound]:
        """Clks per pass of every loop (R38). A loop without a label is named by address."""
        names = {a: n for n, a in reversed(self.p.labels.items())}
        out = []
        for h in sorted({h for h, _ in self.back_edges}):
            r = Bound(names.get(h, f"address {h}"), names.get(h, f"address {h}"))
            try:
                lo, hi = self.bound(h, h)
                out.append(replace(r, lo=lo, hi=hi))
            except TimingError as exc:
                out.append(replace(r, error=str(exc)))
        return out
