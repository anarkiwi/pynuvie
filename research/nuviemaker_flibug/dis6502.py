"""List 6510 instructions from a NuvieMaker memory dump."""

import sys
from pathlib import Path

import numpy as np
from dejennings import insn_text


def disasm(mem, base, start, end):
    """List instructions starting in [start, end) at their original addresses."""
    limit = base + len(mem)
    if not 0 <= base <= start <= end <= limit <= 65536:
        raise ValueError("range outside the loaded 6510 image")
    image = np.zeros(65536, dtype=np.uint8)
    image[base:limit] = np.frombuffer(mem, dtype=np.uint8)
    rows = []
    pc = start
    while pc < end:
        size, text = insn_text(image, pc)
        if pc + size > limit:
            raise ValueError(f"truncated instruction at ${pc:04x}")
        rows.append((pc, text, size))
        pc += size
    return rows


if __name__ == "__main__":
    for address, instruction, _ in disasm(
        Path(sys.argv[1]).read_bytes(), *(int(arg, 16) for arg in sys.argv[2:])
    ):
        print(f"${address:04x}: {instruction}")
