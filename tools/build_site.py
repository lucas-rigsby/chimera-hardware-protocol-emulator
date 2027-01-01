#!/usr/bin/env python3
"""Copy the real assembler, reference model and firmware into the playground.

The browser loads site/playground/py/* into Pyodide, so the playground always
runs the same sw/asm and sw/iss code the tests use. Run after any change to them:

    python3 tools/build_site.py
"""
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "site" / "playground" / "py"

FILES = {
    "asm/__init__.py": ROOT / "sw/asm/__init__.py",
    "asm/asm.py": ROOT / "sw/asm/asm.py",
    "asm/timing.py": ROOT / "sw/asm/timing.py",
    "iss/__init__.py": ROOT / "sw/iss/__init__.py",
    "iss/iss.py": ROOT / "sw/iss/iss.py",
    "proto/__init__.py": ROOT / "sw/proto/__init__.py",
    "proto/bench.py": ROOT / "sw/proto/bench.py",
    "protocols/industrial_peers.py": ROOT / "sw/protocols/industrial_peers.py",
    "protocols/serial_peers.py": ROOT / "sw/protocols/serial_peers.py",
    "protocols/video_peers.py": ROOT / "sw/protocols/video_peers.py",
    "runner.py": ROOT / "site/playground/runner.py",
}
FILES.update({f"programs/{p.name}": p for p in sorted((ROOT / "sw/programs").glob("*.asm"))})


def main():
    if OUT.exists():
        shutil.rmtree(OUT)
    for rel, src in FILES.items():
        dst = OUT / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
    (OUT / "manifest.json").write_text(json.dumps(sorted(FILES), indent=1) + "\n")
    print(f"copied {len(FILES)} files to {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
