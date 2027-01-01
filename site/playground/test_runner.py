"""Every playground example runs and does what its title says (CPython check of
the same code the browser runs). Run: python3 -m pytest site/playground/test_runner.py"""
import json
import shutil
from pathlib import Path

import pytest

import runner

import proto  # noqa: E402

proto.__path__.append(str(Path(__file__).parents[2] / "sw/proto"))      # proto.sigrok is not on the page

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


def test_broken_limit_is_shown():
    """R38: the page still runs a program that breaks its limit, and marks it."""
    cfg = dict(EX["spi_mode0"]["cfg"])
    cfg["source"] = cfg["source"].replace("half, half, 16, 16", "half, half, 8, 8")
    r = runner.run(cfg)
    assert r["ok"] and not r["timing"][0]["ok"] and r["timing"][0]["lo"] == 16, r["timing"]


def test_timestamps():
    r = runner.run(EX["timestamps"]["cfg"])
    assert r["ok"], r["error"]
    assert r["rx"][1:6] == [40] * 5, r["rx"]


def test_uart_rx():
    r = runner.run(EX["uart_rx"]["cfg"])
    assert r["ok"], r["error"]
    assert r["rx"][:2] == [0x48, 0x69], [hex(w) for w in r["rx"]]


def firmware(name):
    return runner.assemble((Path(__file__).parents[2] / "sw/protocols" / name / "firmware.asm").read_text()).words


def test_dshot():
    cfg = EX["dshot"]["cfg"]
    assert runner.assemble(cfg["source"]).words == firmware("dshot_tx")
    r = runner.run(cfg)
    assert r["ok"], r["error"]
    e = edges(r["trace"]["out"], 8)
    highs = [b[0] - a[0] for a, b in zip(e, e[1:]) if a[1]]
    bits = "".join(str(int(h > 47)) for h in highs)
    assert int(bits[:16], 2) == 0x82C6 and len(bits) == 32, bits


def test_hd44780():
    cfg = EX["hd44780"]["cfg"]
    assert runner.assemble(cfg["source"]).words == firmware("hd44780_4bit")
    r = runner.run(cfg)
    assert r["ok"], r["error"]
    out = r["trace"]["out"]
    falls = [out[c - 1] for c, lv in edges(out, 6) if not lv]
    nibbles = [v & 0xF for v in falls if not v >> 5 & 1]          # writes: RW low
    assert nibbles == [4, 8, 6, 9], nibbles


def levels(r):
    """Pin levels on every clk, from the change list."""
    out = []
    for (c, v), (d, _) in zip(r["pins"], r["pins"][1:] + [[r["cycles"], 0]]):
        out += [v] * (d - c)
    return out


def test_four_engines():
    """R20: four unchanged firmware files run together, and every device reads its message."""
    cfg = EX["four_engines"]["cfg"]
    for e, name in ((0, "uart_tx"), (2, "dshot_tx"), (3, "i2c_controller")):
        assert runner.assemble(cfg["engines"][e]["source"]).words == firmware(name)
    r = runner.run(cfg)
    assert r["ok"], r["error"]
    assert [d["errors"] for d in r["received"]] == [[]] * 4, r["received"]
    uart, leds, motor, i2c = r["received"]
    assert uart["text"] == "Hi" and i2c["text"] == "12" and r["engines"][3]["rx"] == [0, 0]
    assert leds["colors"] == ["#ff4000", "#00c850", "#0060ff", "#c800a0"]
    assert motor["text"] == "200, 500, 800, 1100, 1400, 1700"
    assert all(t["ok"] for e in r["engines"] for t in e["timing"])


def test_engines_do_not_disturb_each_other():
    """R9: with the other three programs replaced by an endless jump, each engine's pins
    are the same on every clk. The idle programs keep the original length, so that
    loading takes as long and all engines start on the same turn."""
    cfg = EX["four_engines"]["cfg"]
    def idle(c):
        n = len(runner._assemble(c).words)
        return dict(title="idle", source="here: jmp here\n" + "nop\n" * (n - 1), period=c["period"])
    together = levels(runner.run(cfg))
    for e, c in enumerate(cfg["engines"]):
        others = [x if i == e else idle(x) for i, x in enumerate(cfg["engines"])]
        alone = runner.run(dict(cfg, engines=others))
        assert alone["ok"], alone["error"]
        mask = sum(1 << g for g in c["own"])
        assert [v & mask for v in levels(alone)] == [v & mask for v in together], c["title"]


@pytest.mark.skipif(not (shutil.which("sigrok-cli")), reason="needs sigrok-cli")
def test_four_engines_sigrok():
    """An independent decoder reads the same four messages from the pins."""
    from proto.bench import Capture
    from proto.sigrok import decode
    r = runner.run(EX["four_engines"]["cfg"])
    cap = Capture(levels={g: [v >> g & 1 for v in levels(r)] for g in range(19)}, cycles=r["cycles"])
    assert [a.text for a in decode(cap, "uart", {"rx": 8}, {"baudrate": 115200}, "rx-data")] == ["48", "69"]
    assert [a.text for a in decode(cap, "rgb_led_ws281x", {"din": 9}, ann="rgb")] == r["received"][1]["colors"]
    duty = [float(a.text.rstrip("%")) for a in decode(cap, "pwm", {"data": 10}, ann="duty-cycle")]
    frames = [200, 500, 800, 1100, 1400, 1700]
    bits = [(t << 5 | (t << 1 ^ t >> 3 ^ t >> 7) & 15) >> i & 1 for t in frames for i in range(15, -1, -1)]
    inside = [(d, b) for i, (d, b) in enumerate(zip(duty, bits)) if i % 16 != 15]
    assert len(inside) == 90 and all((d > 56) == bool(b) for d, b in inside), inside
    i2c = [a.text for a in decode(cap, "i2c", {"scl": 1, "sda": 0})]
    assert [t for t in i2c if ":" in t or t in ("ACK", "NACK")] == ["Address write: 50", "ACK", "Data write: 12", "ACK"]


def test_vga():
    """R34: the page's VGA example is the real firmware and picture. Its first lines are right."""
    cfg = EX["vga"]["cfg"]
    for e, name in enumerate(("vga_sync", "vga_pixels")):
        assert runner.assemble(cfg["engines"][e]["source"]).words == firmware(name)
    picture = (Path(__file__).parents[2] / "sw/protocols/vga_pixels/picture.txt").read_text().split()
    assert cfg["picture"] == picture
    r = runner.Engines(dict(cfg, cycles=1600 * 41, trace=[1600 * 36, 1600 * 37]))
    while not r.advance(6400):
        pass
    out = r.result()
    assert out["ok"] and out["received"][0]["errors"] == [], out["received"]
    want = [int("".join("01"[c == "#"] * 4 for c in row), 2) for row in picture[:2]]
    assert [int(x, 16) for x in r.picture(0)][:5] == [want[0]] * 4 + [want[1]]
    assert len(out["engines"][0]["trace"]["pc"]) == 1600
    assert all(t["ok"] for e in out["engines"] for t in e["timing"])


def test_engine_error_names_its_engine():
    cfg = EX["four_engines"]["cfg"]
    bad = [dict(x, source="jmp nowhere") if i == 2 else x for i, x in enumerate(cfg["engines"])]
    r = runner.run(dict(cfg, engines=bad))
    assert not r["ok"] and r["engine"] == 2 and r["error"].startswith("Motor"), r


def test_record_replay():
    r = runner.run(EX["record_replay"]["cfg"])
    assert r["ok"] and r["same"] and r["max_error"] < 4, r


def test_assembler_error_is_reported():
    r = runner.run({"source": "jmp nowhere_label_xyz\n"})
    assert not r["ok"] and "line 1" in r["error"]
