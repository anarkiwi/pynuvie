"""NUVIEmaker running in VICE, driven through its binary monitor."""

import contextlib
import logging
import sys
import time

from vice_driver import BinMon, ViceContainer
from vice_driver.binmon import TAP_MODE_FIXED
from vice_driver.keys import chord_to_keys, text_to_chords
from vice_driver.screen import parse_screen_response
from vice_driver.vice_docker import WORKDIR

logging.basicConfig(level=logging.ERROR)

DISK = f"{WORKDIR}/nuvie.d64"
PC = 3
CODE = 0x9000
BUFFER = 0x8000
SLOT_BYTES = 0x5600
SLOT_CHUNK = 0x800


def container(work):
    """The VICE container with host directory ``work`` holding ``nuvie.d64``."""
    return ViceContainer(
        image="nuviemaker:local",
        entrypoint="/usr/local/bin/x64sc",
        workdir=work,
        autostart=DISK,
        extra_args=["-8", DISK, "-drive8type", "1541"]
        + ["-reu", "-reusize", "16384", "-reuimage", f"{WORKDIR}/out.reu", "-reuimagerw"],
    )


def text(bm):
    return parse_screen_response(bm.screen_get()).text()


def waitfor(bm, kw, t=60):
    for _ in range(int(t * 2)):
        if kw.lower() in text(bm).lower():
            return True
        time.sleep(0.5)
    return False


def tap(bm, *n):
    bm.keymatrix_tap(chord_to_keys(*n), mode=TAP_MODE_FIXED, frames=15)
    time.sleep(0.6)


@contextlib.contextmanager
def session(work):
    """A monitor connection with NUVIEmaker waiting for a frame prefix."""
    with container(work) as vice:
        time.sleep(5)
        bm = BinMon(*vice.binmon_address())
        bm.connect(timeout=20, attempts=160, retry_delay=0.25)
        with contextlib.closing(bm):
            bm.exit()
            waitfor(bm, "proceed", 40)
            tap(bm, "space")
            waitfor(bm, "music")
            tap(bm, "return")
            waitfor(bm, "prefix")
            time.sleep(1)
            yield bm


def enter_prefix(bm, prefix="aa"):
    for ch in text_to_chords(prefix):
        tap(bm, *ch)
    tap(bm, "return")


def load_frames(bm):
    """Enter the prefix and let the frames load."""
    enter_prefix(bm)
    waitfor(bm, "loading", 20)
    time.sleep(10)


def dump(path, data):
    with open(path, "wb") as f:
        f.write(data)


def reu_read(bm, off, length, target=BUFFER):
    """``length`` bytes of the REU from ``off``, fetched by DMA to ``target``."""
    dma = (*target.to_bytes(2, "little"), *off.to_bytes(3, "little"), *length.to_bytes(2, "little"))
    regs = [*zip(range(0x02, 0x09), dma), (0x0A, 0x00), (0x01, 0x91)]
    # lda #value / sta $df00+reg for each register, then nop / rts: the monitor stops on the
    # opcode after the command write before the DMA has run
    code = b"".join(bytes([0xA9, value, 0x8D, reg, 0xDF]) for reg, value in regs) + b"\xea\x60"
    with bm.halted():
        bm.mem_set(CODE, code)
        bm.registers_set({PC: CODE})
    bm.run_until_pc(CODE + len(code) - 1, timeout=6)
    return bm.mem_get(target, target + length - 1)


def capture_slot(work, name):
    """Write the displayer NUVIEmaker generates for the frame on the disk in ``work``, and
    the REU slot it packs, to ``/tmp/<name>_displayer.bin`` and ``/tmp/<name>_slot.bin``."""
    with session(work) as bm:
        load_frames(bm)
        print("SCREEN after load:\n", text(bm)[:400], flush=True)
        with bm.halted():
            disp = bm.mem_get(0x1000, 0x1FFF)
        dump(f"/tmp/{name}_displayer.bin", disp)
        print("displayer $1000-$1fff captured, nonzero", sum(map(bool, disp)), flush=True)
        # pack frame 0
        with bm.halted():
            bm.mem_set(0x12, bytes([0x01, 0x00]))
            bm.registers_set({PC: 0x0E00})
        bm.run_until_pc(0x0E7F, timeout=10)
        slot = b"".join(
            reu_read(bm, off, min(SLOT_CHUNK, SLOT_BYTES - off))
            for off in range(0, SLOT_BYTES, SLOT_CHUNK)
        )
        dump(f"/tmp/{name}_slot.bin", slot)
        print("packed slot captured, nonzero", sum(map(bool, slot)), flush=True)


def work_dir(default):
    """The directory named on the command line, else ``default``."""
    return sys.argv[1] if len(sys.argv) > 1 else default
