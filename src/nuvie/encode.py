"""Encode ordinary images / video into NUVIE frames.

:func:`encode_video` is the end-to-end entry point: it decodes a video and writes
a player-ready ``.reu`` using the FLI-aware :mod:`nuvie._clean` encoder (or the
``mufflon`` backend). :func:`encode_frame_slot` is a lightweight single-image
two-colour hi-res encoder used by the fast pipeline regression tests; it places
the hi-res bitmap at the player's bitmap address via :mod:`nuvie.slotmap`.
"""

from __future__ import annotations

import subprocess

from .nufli import HEIGHT, WIDTH
from .palette import LUMA, nearest_index
from .playlist import Playlist
from .reu import MAX_FRAMES, SLOT_SIZE, Nuvie
from .slotmap import runs

# The player streams the hi-res bitmap to this C64 address (VIC bank 3 + $2000).
BITMAP_C64_BASE = 0xE000
BITMAP_SIZE = 8000


def _hires_bitmap(indices: list[list[int]], ink: int, paper: int) -> bytearray:
    """Standard C64 hi-res bitmap: bit set where the pixel is closer to ink."""
    bmp = bytearray(BITMAP_SIZE)
    ink_luma, paper_luma = LUMA[ink], LUMA[paper]
    for y in range(HEIGHT):
        for x in range(WIDTH):
            v = LUMA[indices[y][x]]
            if abs(v - ink_luma) <= abs(v - paper_luma):
                cell = (y >> 3) * 320 + (x >> 3) * 8 + (y & 7)
                bmp[cell] |= 1 << (7 - (x & 7))
    return bmp


def _quantise(img) -> list[list[int]]:
    img = img.convert("RGB").resize((WIDTH, HEIGHT))
    px = img.load()
    return [[nearest_index(px[x, y]) for x in range(WIDTH)] for y in range(HEIGHT)]


def encode_frame_slot(img, ink: int = 1, paper: int = 0) -> bytes:
    """Encode one image into a 21840-byte NUVIE frame slot (two-colour hi-res)."""
    indices = _quantise(img)
    bmp = _hires_bitmap(indices, ink, paper)
    screen = (ink << 4) | paper
    slot = bytearray(SLOT_SIZE)
    for r in runs():
        for k in range(r.length):
            ca = r.c64 + k
            if BITMAP_C64_BASE <= ca < BITMAP_C64_BASE + BITMAP_SIZE:
                slot[r.slot + k] = bmp[ca - BITMAP_C64_BASE]
            else:
                slot[r.slot + k] = screen
    return bytes(slot)


def _video_frames(video: str, fps: float, max_frames: int):
    """Yield up to ``max_frames`` 320x200 RGB Pillow images decoded by ffmpeg."""
    from PIL import Image

    cmd = [
        "ffmpeg",
        "-nostdin",
        "-loglevel",
        "error",
        "-i",
        video,
        "-vf",
        f"fps={fps},scale={WIDTH}:{HEIGHT}",
        "-frames:v",
        str(max_frames),
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-",
    ]
    frame_size = WIDTH * HEIGHT * 3
    with subprocess.Popen(cmd, stdout=subprocess.PIPE) as proc:
        try:
            while len(chunk := proc.stdout.read(frame_size)) == frame_size:
                yield Image.frombytes("RGB", (WIDTH, HEIGHT), chunk)
        except GeneratorExit:
            proc.kill()
            raise
        if proc.wait() != 0:
            raise subprocess.CalledProcessError(proc.returncode, cmd)


def build_reu(frame_slots: list[bytes], out_path: str | None = None) -> Nuvie:
    """Pack frame slots into a NUVIE with a sequential play-through playlist."""
    movie = Nuvie()
    n = min(len(frame_slots), MAX_FRAMES)
    for i in range(n):
        movie.set_frame(i, frame_slots[i])
    movie.set_playlist(Playlist.sequential(n))
    if out_path:
        movie.write(out_path)
    return movie


def encode_video(
    video: str,
    out_path: str,
    fps: float = 12.5,
    max_frames: int = MAX_FRAMES,
    backend: str = "clean",
    flibug: bool = True,
    cohere: float = 600.0,
    mufflon_bin=None,
    workers: int = 1,
    progress: bool = False,
) -> int:
    """Encode a video file into a full-colour, player-ready NUVIE ``.reu``.

    Decodes the video to frames, NUFLI-encodes each (``backend`` = ``"clean"``
    pynuvie FLI-aware encoder, or ``"mufflon"`` to drive the real binary; plus the
    generated left-24px flibug edge when ``flibug`` is set), packs them into REU
    slots with NUVIEmaker's layout, and writes a sequential-playback ``.reu`` that
    runs on the reference player. Returns the frame count. ``workers`` parallelises
    the per-frame encode (0 = auto per CPU, 1 = serial).
    """
    from .pack import build_movie

    frames = list(_video_frames(video, fps, max_frames))
    build_movie(
        frames,
        out_path,
        backend=backend,
        flibug=flibug,
        cohere=cohere,
        mufflon_bin=mufflon_bin,
        workers=workers,
        progress=progress,
    )
    return len(frames)
