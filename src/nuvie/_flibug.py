"""Encode the NUFLI "flibug" left-edge plane (leftmost 24px), mufflon-free.

NUFLI hides the VIC-II FLI bug behind a hi-res and a multicolour sprite recoloured
per line-pair. This picks those colours and emits the edge bitmap, both sprite
bitmaps and the colour switches; ``docs/FORMAT.md`` describes the layout.
"""

from __future__ import annotations

import numpy as np
from numba import njit

from ._displayer import COLOUR_COLS
from .nufli import _BITMAP_HI, _BITMAP_LO, NUIFLI_SCRAM, _flibug_sprite_offsets
from .palette import C64_PALETTE

WIDTH, HEIGHT, FLI = 320, 200, 0x18
BLOCKS = FLI // 8
INK, PAPER = 0, 1
FLISPRITE, M1, M2, M3 = 6, 7, 8, 9
_CH = (FLISPRITE, M1, M2, M3)

# valid (left, right) source pairs for a 2px group (mufflon combinations_flibug); first wins ties.
_COMB = np.array(
    [
        (PAPER, PAPER),
        (PAPER, FLISPRITE),
        (FLISPRITE, PAPER),
        (M1, M1),
        (M1, FLISPRITE),
        (M2, M2),
        (M2, FLISPRITE),
        (M3, M3),
        (M3, FLISPRITE),
        (FLISPRITE, FLISPRITE),
        (FLISPRITE, M1),
        (FLISPRITE, M2),
        (FLISPRITE, M3),
        (INK, PAPER),
        (PAPER, INK),
        (M3, INK),
        (M2, INK),
        (M1, INK),
        (FLISPRITE, INK),
        (INK, M3),
        (INK, M2),
        (INK, M1),
        (INK, FLISPRITE),
        (INK, INK),
    ],
    np.int64,
)

_SWITCH = {FLISPRITE: 0x70, M1: 0x50, M2: 0x60, M3: 0xE0}  # mufflon switch_vals
_MSPR_BITS = np.array([0, 0, 0, 0, 0, 0, 0, 0b01, 0b11, 0b10], np.int64)  # by channel
_INIT_OFF = {FLISPRITE: 0x1FF7, M1: 0x1FF1, M2: 0x1FF0, M3: 0x1FF6}
# sprite-pointer (multiplex) switches in column 5, the same for every image.
_PTR_SWITCHES = {70: 0x1F, 72: 0x1D, 74: 0x1B, 76: 0x19, 78: 0x17, 79: 0x15, 80: 0x13, 81: 0x11}

_NO_COST = 1 << 60
_WEIGHTS = np.array([0.299, 0.587, 0.114])
_PAL = np.array(C64_PALETTE, np.int64)
_HSPR_IDX, _MSPR_IDX = (np.array(offsets) for offsets in _flibug_sprite_offsets())
_SCRAM_IDX = np.array(NUIFLI_SCRAM)[:, None] + np.arange(BLOCKS)


def _edge_bitmap_index() -> np.ndarray:
    """Body offset of the hi-res bitmap byte for each (line, block) of the edge."""
    y = np.arange(HEIGHT)[:, None]
    logical = (y >> 3) * WIDTH + np.arange(BLOCKS) * 8 + (y & 7)
    return np.where(
        logical < _BITMAP_HI[1], _BITMAP_HI[0] + logical, _BITMAP_LO[0] + logical - _BITMAP_HI[1]
    )


_BITMAP_IDX = _edge_bitmap_index()


@njit(cache=True, nogil=True)
def _pair_cost(e0, e1, cols):
    """Cheapest valid source pair for a 2px group: ``(cost, left, right)`` channels.

    ``e0``/``e1`` are the two pixels' error to each colour, ``cols`` the colour
    held by each channel (-1 = unavailable).
    """
    best, ra, rb = _NO_COST, -1, -1
    for t in range(_COMB.shape[0]):
        ca, cb = _COMB[t, 0], _COMB[t, 1]
        c0, c1 = cols[ca], cols[cb]
        if c0 < 0 or c1 < 0 or (c0 == c1 and ca != cb):
            continue
        d = e0[c0] + e1[c1]
        if d < best:
            best, ra, rb = d, ca, cb
    return best, ra, rb


@njit(cache=True, nogil=True)
def _line_cost(err, used, lp, cols, inkpap):
    """Edge error of line-pair ``lp`` for the sprite colours already in ``cols``.

    Chooses the best ink/paper per block into ``inkpap`` (3,2). Only the two FLI
    lines that start a character row can take the block's own colours as ink/paper.
    """
    y = lp * 2
    afli = (y & 7) < 2
    cand = np.empty(16, np.int64)
    total = 0
    for b in range(BLOCKS):
        n = 0
        if afli:
            for k in range(16):
                if used[y, b, k]:
                    cand[n] = k
                    n += 1
        best, bi, bp = _NO_COST, 0x0F, -1
        for a in range(n if afli else 1):
            for q in range(n + 1 if afli else 1):
                cols[INK] = cand[a] if afli else 0x0F
                cols[PAPER] = cand[q] if q < n else -1
                c = 0
                for yy in range(y, y + 2):
                    for x in range(b * 8, b * 8 + 8, 2):
                        c += _pair_cost(err[yy, x], err[yy, x + 1], cols)[0]
                if c < best:
                    best, bi, bp = c, cols[INK], cols[PAPER]
        total += best
        inkpap[b, 0], inkpap[b, 1] = bi, bp
    return total


@njit(cache=True, nogil=True)
def _pool(nearest, y, pool):
    """Fill ``pool`` with up to four most-used colours of lines y, y+1; returns the count.

    Ties keep the colour seen first scanning left to right.
    """
    count = np.zeros(16, np.int64)
    order = np.empty(16, np.int64)
    n = 0
    for x in range(FLI):
        for yy in range(y, y + 2):
            c = nearest[yy, x]
            if count[c] == 0:
                order[n] = c
                n += 1
            count[c] += 1
    size = min(n, 4)
    for i in range(size):
        top = -1
        for j in range(n):
            if count[order[j]] > 0 and (top < 0 or count[order[j]] > count[top]):
                top = order[j]
        pool[i] = top
        count[top] = 0
    return size


@njit(cache=True, nogil=True)
def _flibug_kernel(err, nearest, used):
    """Choose and render the flibug plane from per-pixel colour errors.

    Returns the four sprite colours per line-pair (hill-climbed over the colours
    present), the ink/paper per block, and the (line, block) bitmap, hi-res sprite
    and multicolour sprite bytes.
    """
    nlp = err.shape[0] // 2
    fb = np.empty((nlp, 4), np.int64)
    inkpap = np.empty((nlp, BLOCKS, 2), np.int64)
    planes = np.zeros((3, nlp * 2, BLOCKS), np.uint8)
    cols = np.full(10, -1, np.int64)
    pool = np.empty(5, np.int64)
    for lp in range(nlp):
        size = _pool(nearest, lp * 2, pool)
        pool[size] = -1
        best = fb[lp]
        best[:] = pool[0]
        cols[FLISPRITE:] = best
        best_cost = _line_cost(err, used, lp, cols, inkpap[lp])
        for _ in range(2):
            for i in range(4):
                for q in range(size + 1):
                    if pool[q] == best[i]:
                        continue
                    cols[FLISPRITE:] = best
                    cols[FLISPRITE + i] = pool[q]
                    c = _line_cost(err, used, lp, cols, inkpap[lp])
                    if c < best_cost:
                        best_cost, best[i] = c, pool[q]
        cols[FLISPRITE:] = best
        _line_cost(err, used, lp, cols, inkpap[lp])
        for y in range(lp * 2, lp * 2 + 2):
            for b in range(BLOCKS):
                cols[INK], cols[PAPER] = inkpap[lp, b, 0], inkpap[lp, b, 1]
                for k in range(0, 8, 2):
                    _, ca, cb = _pair_cost(err[y, b * 8 + k], err[y, b * 8 + k + 1], cols)
                    if ca == INK:
                        planes[0, y, b] |= 0x80 >> k
                    elif ca == FLISPRITE:
                        planes[1, y, b] |= 0x80 >> k
                    else:
                        planes[2, y, b] |= _MSPR_BITS[ca] << (6 - k)
                    if cb == INK:
                        planes[0, y, b] |= 0x40 >> k
                    elif cb == FLISPRITE:
                        planes[1, y, b] |= 0x40 >> k
    return fb, inkpap, planes


def _edge_inputs(arr):
    """Kernel inputs for an (n,FLI,3) RGB edge: palette error, nearest colour, block use."""
    err = np.abs((arr[:, :, None, :] - _PAL) * _WEIGHTS).sum(axis=3).astype(np.int64)
    nearest = err.argmin(axis=2)
    used = (nearest.reshape(-1, BLOCKS, 8, 1) == np.arange(16)).any(axis=2)
    return err, nearest, used


def encode_flibug(img, body: bytearray, has_main: bool = False) -> None:
    """Overlay the flibug plane for Pillow image ``img`` onto NUFLI ``body``.

    Writes the left-24px bitmap and ink/paper, both sprite bitmaps, the initial
    colours and the colour-table switches. ``has_main`` says the table already
    holds the underlay's sprite colours, so switches go only into free slots.
    """
    arr = np.asarray(img.convert("RGB").resize((WIDTH, HEIGHT)), dtype=np.int64)
    fb, inkpap, planes = _flibug_kernel(*_edge_inputs(arr[:, :FLI]))

    view = np.frombuffer(body, np.uint8)
    view[_BITMAP_IDX], view[_HSPR_IDX], view[_MSPR_IDX] = planes
    ink, paper = inkpap[..., 0], inkpap[..., 1]
    view[_SCRAM_IDX] = ((ink & 0xF) << 4) | np.where(paper >= 0, paper & 0xF, 0)
    del view
    fb = fb.tolist()
    for i, ch in enumerate(_CH):
        body[_INIT_OFF[ch]] = fb[0][i] & 0xF

    # A switch may only replace a table cell whose main colour is unchanged from the line above.
    base0 = [c - 1 for c in COLOUR_COLS]
    if not has_main:
        for base in base0:
            body[base : base + 101] = b"\x0f" * 101
    main = [body[base : base + 101] for base in base0]
    for lp, val in _PTR_SWITCHES.items():
        body[base0[5] + lp] = val
    prev = [-1, -1, -1, -1]
    for lp, colours in enumerate(fb):
        taken = set()
        for ch, colour, before in zip(_CH, colours, prev):
            if colour == before or colour < 0:
                continue
            for col in range(6):
                if col in taken or (col == 5 and lp in _PTR_SWITCHES):
                    continue
                if has_main and lp > 0 and main[col][lp] != main[col][lp - 1]:
                    continue
                body[base0[col] + lp] = _SWITCH[ch] | colour
                taken.add(col)
                break
        prev = colours
