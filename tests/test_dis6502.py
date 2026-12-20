"""Check address relocation and NMOS instruction widths in research dumps."""

import pytest
from research.nuviemaker_flibug.dis6502 import disasm


def test_relocated_branches_and_illegal_opcodes():
    assert disasm(bytes.fromhex("a900d0fca701"), 0x1000, 0x1002, 0x1005) == [
        (0x1002, "BNE $1000", 2),
        (0x1004, "LAX $01", 2),
    ]


@pytest.mark.parametrize("start,end", [(0, 1), (1, 3), (1, 2)])
def test_invalid_range_or_missing_operand(start, end):
    with pytest.raises(ValueError):
        disasm(bytes([169]), 1, start, end)
