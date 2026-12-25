"""End-to-end regression test of the encoder, with no emulator required.

Each generated frame carries a binary barcode of its index (see
``tests/integration/make_movie.py``). We encode frames, pack them into a REU,
read it back, reconstruct each frame's C64 bitmap via the player DMA map, and
decode the barcode. If any link in encode → slot → container → DMA-map → bitmap
regresses, a frame's barcode stops matching its index.
"""

import io
import os
import subprocess
import sys

import pytest

from nuvie import encode, slotmap
from nuvie.encode import (
    BITMAP_C64_BASE,
    BITMAP_SIZE,
    _video_frames,
    build_reu,
    encode_frame_slot,
)
from nuvie.reu import SLOT_SIZE, Nuvie

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "integration"))
make_movie = pytest.importorskip("make_movie")
pytest.importorskip("PIL")

FRAMES = [0, 1, 2, 3, 14, 42, 100, 255, 256, 500, 767]


def _bitmap_bit(bmp, x, y):
    cell = (y >> 3) * 320 + (x >> 3) * 8 + (y & 7)
    return (bmp[cell] >> (7 - (x & 7))) & 1


def _read_barcode(bmp):
    bits = []
    for cx, _ in make_movie.barcode_cell_centers():
        s = t = 0
        for yy in range(make_movie.BARCODE_Y0 + 4, make_movie.BARCODE_Y0 + make_movie.CELL_H - 4):
            for xx in range(cx - 5, cx + 5):
                s += _bitmap_bit(bmp, xx, yy)
                t += 1
        bits.append(1 if s > t / 2 else 0)
    return bits


def _decode_index(bmp):
    bits = _read_barcode(bmp)
    assert bits[0] == 1 and bits[-1] == 1, "guard bars missing"
    val = 0
    for b in bits[1:-1]:
        val = (val << 1) | b
    return val


def test_encoded_frame_is_lossless_through_container():
    slot = encode_frame_slot(make_movie.make_frame(0))
    assert len(slot) == SLOT_SIZE
    movie = build_reu([slot])
    movie2 = Nuvie.from_bytes(movie.to_bytes())
    assert movie2.frame(0) == slot
    assert movie2.is_valid()


@pytest.mark.parametrize("frame", FRAMES)
def test_barcode_survives_full_pipeline(frame):
    slot = encode_frame_slot(make_movie.make_frame(frame))
    movie = build_reu([bytes(SLOT_SIZE)] * frame + [slot]) if frame else build_reu([slot])
    movie = Nuvie.from_bytes(movie.to_bytes())
    mem = slotmap.scatter(movie.frame(frame))
    bmp = mem[BITMAP_C64_BASE : BITMAP_C64_BASE + BITMAP_SIZE]
    assert _decode_index(bmp) == frame % 1024


def test_build_reu_playlist_and_validity():
    slots = [encode_frame_slot(make_movie.make_frame(i)) for i in range(3)]
    movie = build_reu(slots)
    assert movie.is_valid()
    pl = list(movie.playlist)
    assert pl[0].image_number == 0
    assert pl[-1].is_end()


FRAME_BYTES = 320 * 200 * 3


class _FakeFfmpeg:
    def __init__(self, cmd, payload, returncode):
        self.cmd = cmd
        self.stdout = io.BytesIO(payload)
        self._exit = returncode
        self.returncode = None
        self.killed = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.stdout.close()
        self.wait()

    def wait(self):
        if self.returncode is None:
            self.returncode = self._exit
        return self.returncode

    def kill(self):
        self.killed = True
        self.returncode = -9


def _fake_popen(monkeypatch, payload, returncode=0):
    made = []

    def popen(cmd, **kwargs):
        assert kwargs["stdout"] is subprocess.PIPE
        proc = _FakeFfmpeg(cmd, payload, returncode)
        made.append(proc)
        return proc

    monkeypatch.setattr(encode.subprocess, "Popen", popen)
    return made


def test_video_frames_streams_raw_rgb(monkeypatch):
    raw = [bytes([10, 20, 30]) * (320 * 200), bytes([200, 100, 50]) * (320 * 200)]
    made = _fake_popen(monkeypatch, raw[0] + raw[1] + b"trailing partial frame")
    frames = list(_video_frames("in.mp4", 12.5, 7))
    assert [f.size for f in frames] == [(320, 200)] * 2
    assert [f.tobytes() for f in frames] == raw
    cmd = made[0].cmd
    assert cmd[cmd.index("-i") + 1] == "in.mp4"
    assert cmd[cmd.index("-vf") + 1] == "fps=12.5,scale=320:200"
    assert cmd[cmd.index("-frames:v") + 1] == "7"
    assert cmd[cmd.index("-pix_fmt") + 1] == "rgb24" and cmd[-1] == "-"
    assert not made[0].killed


def test_video_frames_raises_on_ffmpeg_failure(monkeypatch):
    _fake_popen(monkeypatch, bytes(FRAME_BYTES), returncode=1)
    gen = _video_frames("bad.mp4", 12.5, 4)
    assert next(gen).size == (320, 200)
    with pytest.raises(subprocess.CalledProcessError):
        next(gen)


def test_video_frames_kills_ffmpeg_when_closed_early(monkeypatch):
    made = _fake_popen(monkeypatch, bytes(FRAME_BYTES * 3))
    gen = _video_frames("in.mp4", 12.5, 3)
    next(gen)
    gen.close()
    assert made[0].killed
