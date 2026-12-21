#!/usr/bin/env python3
"""Check (or write) PINNED.txt for the carried SPU lifter: the pinned ps3recomp commit, the SHA-256 of every patch in
series.txt and of every carried file in ps3recomp/. The same check as lift/ppu/pinned.py, on this folder.

    pinned.py [--write]

Exit 0 when every hash matches (or after --write), 1 on any difference (each one named), 2 on usage errors.
"""
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True  # no __pycache__ in lift/ppu, even under python3 -I
_spec = importlib.util.spec_from_file_location("ppu_pinned", os.path.join(HERE, "..", "ppu", "pinned.py"))
ppu_pinned = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ppu_pinned)
COMMIT = ppu_pinned.COMMIT  # ps3recomp v0.19.0, the PPU lifter's pin


def main(argv=None, root=HERE):
    return ppu_pinned.main(argv, root=root)


if __name__ == "__main__":
    sys.exit(main())
