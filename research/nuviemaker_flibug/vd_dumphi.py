"""Dump the RAM under the ROMs after a load."""

from nm_session import dump, load_frames, session, work_dir

if __name__ == "__main__":
    with session(work_dir("/tmp/d64V")) as bm:
        load_frames(bm)
        with bm.halted():
            hi = bm.mem_get(0xC000, 0xFFFF)  # RAM under ROM (CPU view while halted in NM)
        dump("/tmp/nm_high.bin", hi)
        at = 0xEDD6 - 0xC000
        print(f"dumped high $c000-$ffff ({len(hi)}) at $edd6: {hi[at : at + 16].hex()}", flush=True)
