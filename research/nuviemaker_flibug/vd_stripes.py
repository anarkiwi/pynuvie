"""Capture the displayer and packed slot of the stripes frame."""

from nm_session import capture_slot, work_dir

if __name__ == "__main__":
    capture_slot(work_dir("/tmp/d64S"), "stripes")
