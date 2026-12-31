"""Every playground example runs and does what its blurb says (CPython check of
the same code the browser runs). Run: python3 -m pytest site/playground/test_runner.py"""
import json
from pathlib import Path

import runner

EX = {e["id"]: e for e in json.loads((Path(__file__).parent / "examples.json").read_text())}


def edges(trace_out, gpio):
    out, prev = [], (trace_out[0] >> gpio) & 1
    for c, v in enumerate(trace_out):
        b = (v >> gpio) & 1
        if b != prev:
            out.append((c, b))
            prev = b
    return out


def test_uart_tx_bit_widths():
    r = runner.run(EX["uart_tx"]["cfg"])
    assert r["ok"], r["error"]
    e = edges(r["trace"]["out"], 8)
    if e[0][1]:                          # the line goes to idle high first
        e = e[1:]
    widths = [b[0] - a[0] for a, b in zip(e, e[1:])]
    # 0x55 = start 0, then 1,0,1,0,1,0,1,0, stop 1: every edge one bit apart
    assert all(w in (432, 436) for w in widths[:9]), widths[:9]
    assert r["timing"][0]["ok"], r["timing"]


def test_spi_loopback():
    r = runner.run(EX["spi_mode0"]["cfg"])
    assert r["ok"], r["error"]
    assert [w & 0xFF for w in r["rx"][:2]] == [0xA5, 0x3C], [hex(w) for w in r["rx"]]
    assert r["timing"][0]["seen_min"] == r["timing"][0]["seen_max"] == 16


def test_timestamps():
    r = runner.run(EX["timestamps"]["cfg"])
    assert r["ok"], r["error"]
    assert r["rx"][1:6] == [40] * 5, r["rx"]


def test_uart_rx():
    r = runner.run(EX["uart_rx"]["cfg"])
    assert r["ok"], r["error"]
    assert r["rx"][:2] == [0x48, 0x69], [hex(w) for w in r["rx"]]


def test_record_replay():
    r = runner.run(EX["record_replay"]["cfg"])
    assert r["ok"] and r["same"] and r["max_error"] < 4, r


def test_assembler_error_is_reported():
    r = runner.run({"source": "jmp nowhere_label_xyz\n"})
    assert not r["ok"] and "line 1" in r["error"]
