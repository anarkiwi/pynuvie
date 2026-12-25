"""Pack a NUFLI image into a NUVIE REU frame slot -- the inverse of the player.

This reproduces, in pure Python, what Crest's ``NUVIEmaker`` does when it stashes
a loaded NUFLI image into the REU: it runs a fixed table of C64->REU DMA
descriptors (recovered from NUVIEmaker's pack routine at ``$0e00``, table at
``$9800``). Each descriptor copies a run of the C64 source memory into the slot.

The C64 source memory is the loaded ``.nuf`` graphics at ``$2000+`` plus a fixed
player-displayer stub at ``$1000-$1FFF`` that NUVIEmaker supplies. We ship that
stub and the non-graphics fixed bytes as ``data/pack_source.bin`` and overlay the
encoder's graphics on top, then apply the descriptor table.

A pure-Python slot built this way reproduces NUVIEmaker's real packed slot
byte-for-byte (verified by injecting the same source into the real NUVIEmaker
under VICE and diffing the REU) and plays correctly on ``nuvieplayer1.0.prg``.

The pack table and the displayer stub are derived from Crest's NUVIEmaker and are
included here, with attribution, solely to interoperate with the NUVIE format.
"""

from __future__ import annotations

import os
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from itertools import islice

from ._displayer import COLOUR_COLS, DISPLAYER_LEN, generate
from ._resources import data_bytes, data_json
from .nufli import (
    _BITMAP_HI,
    _BITMAP_LO,
    _SPRITE_COLOUR_BASE,
    N_MAIN_SPRITES,
    NUFLI_LOAD_ADDR,
    NUIFLI_SCRAM,
    NufliImage,
    _flibug_sprite_offsets,
    _sprite_addr_map,
)
from .playlist import Playlist
from .reu import MAX_FRAMES, SLOT_SIZE, Nuvie

PART1_C64 = 0x1EE4  # source of the 80-byte part 1 (in the displayer stub)
PART1_LEN = 0x50
SOURCE_BASE = 0x1000  # pack_source.bin represents C64 $1000..$7A00
BODY_IN_SOURCE = NUFLI_LOAD_ADDR - SOURCE_BASE


@lru_cache(maxsize=1)
def _graphics_offsets() -> frozenset:
    """The NUFLI body offsets the encoder fills (bitmap, FLI screen RAM, the six
    main sprite bitmaps and their colour tables). These get overlaid on the
    fixed source template; everything else (displayer, flibug, pointers) is kept."""
    offs = set()
    o1, l1 = _BITMAP_HI
    o2, l2 = _BITMAP_LO
    offs.update(range(o1, o1 + l1))
    offs.update(range(o2, o2 + l2))
    for base in NUIFLI_SCRAM:
        for cx in range(40):
            offs.add(base + cx)
    for addr in _sprite_addr_map().values():
        offs.add(addr)
    for s in range(N_MAIN_SPRITES):
        for lp in range(100):
            offs.add(_SPRITE_COLOUR_BASE[s] + lp)
    return frozenset(offs)


@lru_cache(maxsize=1)
def _flibug_offsets() -> frozenset:
    """Body offsets of the flibug plane: sprite bitmaps, colour table, initial colours."""
    offs = {o for plane in _flibug_sprite_offsets() for row in plane for o in row}
    for base in COLOUR_COLS:
        offs.update(range(base - 1, base + 101))
    offs.update((0x1FF0, 0x1FF1, 0x1FF6, 0x1FF7))
    return frozenset(offs)


def build_slot(image: NufliImage) -> bytes:
    """Pack a :class:`~nuvie.nufli.NufliImage` into a 21840-byte NUVIE frame slot
    (part 1 + part 2) that plays on the reference player.

    When the image was encoded with ``flibug`` (``NufliImage.from_image(flibug=
    True)``) the body carries a generated flibug plane (sprite bitmaps + a 6-column
    colour table); the per-frame displayer is regenerated from that table (see
    :mod:`nuvie._displayer`) and spliced in, so the left 24px renders the picture
    instead of VIC FLI-bug corruption. Otherwise the displayer template is kept."""
    src = bytearray(data_bytes("pack_source.bin"))
    body = image.body
    for o in _graphics_offsets():
        src[o + BODY_IN_SOURCE] = body[o]
    if image.flibug:
        for o in _flibug_offsets():
            src[o + BODY_IN_SOURCE] = body[o]
        src[0:DISPLAYER_LEN] = generate(body)
    slot = bytearray(SLOT_SIZE)
    slot[0:PART1_LEN] = src[PART1_C64 - SOURCE_BASE : PART1_C64 - SOURCE_BASE + PART1_LEN]
    for d in data_json("pack_table.json"):
        si = d["c64"] - SOURCE_BASE
        slot[PART1_LEN + d["reu"] : PART1_LEN + d["reu"] + d["len"]] = src[si : si + d["len"]]
    return bytes(slot)


def _encode_slot(task) -> bytes:
    """Encode one image to its packed frame slot (top-level so it is picklable)."""
    img, backend, flibug, cohere, mufflon_bin = task
    nuf = NufliImage.from_image(
        img, backend=backend, flibug=flibug, cohere=cohere, mufflon_bin=mufflon_bin
    )
    return build_slot(nuf)


def _pin_blas_threads() -> None:
    """Worker initialiser: one BLAS thread per process, so the pool fills the cores."""
    for var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ[var] = "1"


def _available_cpus() -> int:
    """CPUs this process may run on (its affinity mask where the platform has one)."""
    try:
        return len(os.sched_getaffinity(0))
    except AttributeError:  # pragma: no cover
        return os.cpu_count() or 1


def _encode_slots(tasks: list, workers: int):
    """Yield each task's packed slot in order, from ``workers`` processes if > 1."""
    if workers <= 1:
        yield from map(_encode_slot, tasks)
        return
    with ProcessPoolExecutor(max_workers=workers, initializer=_pin_blas_threads) as pool:
        yield from pool.map(_encode_slot, tasks)


def build_movie(
    images,
    out_path: str | None = None,
    backend: str = "clean",
    flibug: bool = True,
    cohere: float = 600.0,
    mufflon_bin=None,
    workers: int = 1,
    progress: bool = False,
) -> Nuvie:
    """Encode an iterable of Pillow images into a full-colour, sequentially played NUVIE.

    ``backend``, ``flibug``, ``cohere`` and ``mufflon_bin`` are passed to
    :meth:`NufliImage.from_image`. ``workers`` sets the encoding processes (1 =
    serial, <=0 = one per CPU, capped at 32); ``progress`` shows a tqdm bar.
    """
    movie = Nuvie()
    tasks = [(img, backend, flibug, cohere, mufflon_bin) for img in islice(images, MAX_FRAMES)]
    if workers <= 0:
        workers = min(32, _available_cpus())
    slots = _encode_slots(tasks, min(workers, len(tasks)))
    if progress:
        from tqdm import tqdm

        slots = tqdm(slots, total=len(tasks), unit="frame", desc="encode")
    for i, slot in enumerate(slots):
        movie.set_frame(i, slot)
    movie.set_playlist(Playlist.sequential(len(tasks)))
    if out_path:
        movie.write(out_path)
    return movie
