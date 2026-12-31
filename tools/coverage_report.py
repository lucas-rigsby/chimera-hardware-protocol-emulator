#!/usr/bin/env python3
"""Summarize Verilator code coverage (coverage.dat files) and list the holes.

  tools/coverage_report.py cov_core.dat cov_pipe.dat                 # merge + report
  tools/coverage_report.py *.dat --waivers coverage_waivers.txt      # apply justified waivers
  tools/coverage_report.py *.dat --min 100                           # exit 1 below 100% (after waivers)

Coverage types (Verilator --coverage): line (statement blocks), branch
(if/case/?: arms), expr (expression terms), toggle (every bit 0->1 and 1->0),
user (SystemVerilog cover properties).

Waiver file: one per line, `<file-glob>:<line|*> <regex on the point>  # reason`.
The reason is required: an unexplained waiver is just a hidden hole.
  rtl/host_spi.v:42 ^count\\[5\\]   # the counter stops at 31
"""
import argparse
import fnmatch
import os
import re
import sys
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LINE_RE = re.compile(r"^C '(.*)' (\d+)$")
TYPES = ["line", "branch", "expr", "toggle", "user"]


def load(paths):
    points = defaultdict(int)          # key -> merged count
    meta = {}
    for p in paths:
        for raw in open(p, encoding="utf-8", errors="replace"):
            m = LINE_RE.match(raw.rstrip("\n"))
            if not m:
                continue
            fields = dict(kv.split("\x02", 1) for kv in m[1].split("\x01") if "\x02" in kv)
            # Merge per module, not per instance: drop the hierarchy field so
            # the core tested standalone and inside the wrapper count together.
            # Builds with other parameters get names like engine__S1: count those together too.
            fields["page"] = re.sub(r"__\w+$", "", fields.get("page", ""))
            key = "\x01".join(f"{k}\x02{v}" for k, v in sorted(fields.items()) if k != "h")
            points[key] += int(m[2])
            if key not in meta:
                page = fields.get("page", "")
                kind = page.split("/")[0].replace("v_", "") if page else fields.get("t", "?")
                f = fields.get("f", "?")
                f = os.path.relpath(f, ROOT) if os.path.isabs(f) else f
                meta[key] = {"file": f, "line": int(fields.get("l", 0)), "kind": kind,
                             "what": fields.get("o", ""), "hier": fields.get("h", "")}
    return points, meta


def load_waivers(path):
    out = []
    if not path:
        return out
    for n, raw in enumerate(open(path), 1):
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        body, _, reason = s.partition("#")
        if not reason.strip():
            sys.exit(f"{path}:{n}: waiver has no '# reason'")
        loc, _, rx = body.strip().partition(" ")
        fglob, _, line = loc.rpartition(":")
        out.append({"file": fglob, "line": line, "rx": re.compile(rx.strip() or ".*"),
                    "reason": reason.strip(), "used": 0})
    return out


def waived(m, waivers):
    for w in waivers:
        if fnmatch.fnmatch(m["file"], w["file"]) and w["line"] in ("*", str(m["line"])) \
                and w["rx"].search(m["what"]):
            w["used"] += 1
            return w
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dat", nargs="+")
    ap.add_argument("--waivers")
    ap.add_argument("--min", type=float, default=None, help="fail below this overall %%")
    ap.add_argument("--show", type=int, default=40, help="max holes to list")
    a = ap.parse_args()

    points, meta = load(a.dat)
    if not points:
        sys.exit("No coverage points. Was the simulation built with --coverage?")
    waivers = load_waivers(a.waivers)

    stats = defaultdict(lambda: [0, 0, 0])     # (file, kind) -> covered, total, waived
    holes, n_waived = [], 0
    for k, cnt in points.items():
        m = meta[k]
        s = stats[(m["file"], m["kind"])]
        if cnt > 0:
            s[0] += 1
            s[1] += 1
        elif waived(m, waivers):
            s[2] += 1
            n_waived += 1
        else:
            s[1] += 1
            holes.append(m)

    files = sorted({f for f, _ in stats})
    kinds = [t for t in TYPES if any(k == t for _, k in stats)]
    print("| file | " + " | ".join(kinds) + " |")
    print("|---|" + "---|" * len(kinds))
    tot_c = tot_t = 0
    for f in files:
        cells = []
        for t in kinds:
            c, n, w = stats.get((f, t), [0, 0, 0])
            tot_c, tot_t = tot_c + c, tot_t + n
            cells.append("-" if n + w == 0 else f"{100 * c / max(1, n):.0f}% ({c}/{n}" + (f", {w} waived)" if w else ")"))
        print(f"| {f} | " + " | ".join(cells) + " |")
    overall = 100 * tot_c / max(1, tot_t)
    print(f"\nOverall: {overall:.1f}% of {tot_t} points ({n_waived} waived).")

    if holes:
        # Merge the two directions of a toggle into one line per bit.
        seen, rows = set(), []
        for h in sorted(holes, key=lambda h: (h["file"], h["line"], h["what"])):
            what = re.sub(r":[01]->[01]$", "", h["what"]) if h["kind"] == "toggle" else h["what"]
            key = (h["file"], h["line"], h["kind"], what)
            if key not in seen:
                seen.add(key)
                rows.append((h, what[:90] + ("…" if len(what) > 90 else "")))
        print(f"\n## Holes ({len(rows)})\n| where | type | point |\n|---|---|---|")
        for h, what in rows[:a.show]:
            print(f"| {h['file']}:{h['line']} | {h['kind']} | `{what}` |")
        if len(rows) > a.show:
            print(f"... and {len(rows) - a.show} more (--show N)")
    for w in waivers:
        if not w["used"]:
            print(f"Unused waiver (stale?): {w['file']}:{w['line']} {w['rx'].pattern}")
    if a.min is not None and overall < a.min:
        sys.exit(1)


if __name__ == "__main__":
    main()
