"""The port library's symbols, and which of them are lifted functions (func_XXXXXXXX, the guest address in hex).

Shared by crash_map.py and hot_funcs.py. Reads the symbol table with llvm-nm (the static table, or the dynamic one
when the library is stripped); needs no debug information.
"""
import bisect
import os
import re
import shutil
import subprocess

LIFTED = re.compile(r"^func_([0-9A-Fa-f]{8})(?:\(|$)")


class ToolError(Exception):
    pass


def guest(name):
    """The guest address of a lifted function's symbol (demangled or not), else None."""
    m = LIFTED.match(name or "")
    return int(m.group(1), 16) if m else None


def tool(name, given=None):
    path = given or shutil.which(name)
    if not path:
        raise ToolError(f"{name} not found (it is in the LLVM tools; use the flake's shell or pass its path)")
    return path


class Symbols:
    """Defined code symbols of one library, sorted by address."""

    def __init__(self, lib, nm=None):
        self.lib = lib
        nm = tool("llvm-nm", nm)
        rows = self._read(nm, lib, [])
        if not rows:
            rows = self._read(nm, lib, ["-D"])
        rows.sort()
        self.starts = [r[0] for r in rows]
        self.names = [r[1] for r in rows]

    @staticmethod
    def _read(nm, lib, extra):
        p = subprocess.run([nm, "--defined-only", "--demangle", *extra, lib], capture_output=True, text=True)
        if p.returncode != 0:
            if "no symbols" in p.stderr:
                return []
            raise ToolError(f"llvm-nm failed on {os.path.basename(lib)}: {p.stderr.strip()[:200]}")
        rows = []
        for line in p.stdout.splitlines():
            parts = line.split(" ", 2)
            if len(parts) == 3 and parts[1] in "tTwW" and len(parts[1]) == 1:
                rows.append((int(parts[0], 16), parts[2]))
        return rows

    def find(self, off):
        """(name, start) of the symbol that holds the offset, or (None, None)."""
        i = bisect.bisect_right(self.starts, off) - 1
        if i < 0:
            return None, None
        return self.names[i], self.starts[i]
