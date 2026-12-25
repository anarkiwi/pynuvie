"""Find the code that writes the hires flibug initial colour, by a watchpoint on $1ff7."""

import time

from vice_driver.binmon import CHECK_STORE

from nm_session import PC, dump, enter_prefix, session, work_dir

if __name__ == "__main__":
    with session(work_dir("/tmp/d64V")) as bm:
        bm.checkpoint_set(0x1FF7, 0x1FF7, op=CHECK_STORE, stop_when_hit=True)
        enter_prefix(bm)
        hits = []
        for _ in range(8):
            try:
                bm.run_until_pc(0x1FF7, timeout=8)  # never reached: the watchpoint stops it
            except Exception:
                pass
            pc = bm.registers_get().get(PC)
            if pc is not None:
                hits.append(pc)
            time.sleep(0.2)
        print("PCs near $1ff7 store:", [hex(h) for h in hits], flush=True)
        with bm.halted():
            code = bm.mem_get(0x0800, 0x2400)
        dump("/tmp/nm_code2.bin", code)
