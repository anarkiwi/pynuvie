"""Dump NUVIEmaker's code and pack descriptor table after a load."""

from nm_session import dump, load_frames, session, work_dir

if __name__ == "__main__":
    with session(work_dir("/tmp/d64V")) as bm:
        load_frames(bm)
        with bm.halted():
            code = bm.mem_get(0x0800, 0x2400)  # app code region
            desc = bm.mem_get(0x9800, 0x9900)  # pack descriptor table
            hi = bm.mem_get(0x8000, 0xA000)  # possible high code
        dump("/tmp/nm_code.bin", code)
        dump("/tmp/nm_desc.bin", desc)
        dump("/tmp/nm_hi.bin", hi)
        print(f"dumped code({len(code)}) desc({len(desc)}) hi({len(hi)})", flush=True)
