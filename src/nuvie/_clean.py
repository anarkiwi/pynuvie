"""Clean-slate, FLI-structure-aware NUFLI encoder (not a mufflon port).

Picks each 8x2 cell's ink/paper and each 48px region's sprite colour jointly, then
dithers 2px sprite pairs with Floyd-Steinberg feedback, in weighted YUV. The
design is described in ``research/ENCODING.md``.
"""

from __future__ import annotations

import numpy as np
from numba import njit

from .nufli import (
    _BITMAP_HI,
    _BITMAP_LO,
    _SPRITE_COLOUR_BASE,
    NUFLI_BODY_SIZE,
    NUIFLI_SCRAM,
    _sprite_addr_map,
)
from .palette import C64_PALETTE

WIDTH, HEIGHT, FLI = 320, 200, 24
COLS, CELL_PX, N_SPRITES = WIDTH // 8, 16, 6
INK, PAPER, SPRITE = 0, 1, 2
# the 7 hardware-valid (left,right) source pairs for a 2px sprite-pair.
_COMB = np.array(
    [
        (INK, INK),
        (INK, SPRITE),
        (INK, PAPER),
        (PAPER, INK),
        (PAPER, PAPER),
        (SPRITE, SPRITE),
        (SPRITE, INK),
    ],
    np.int64,
)
_WT = np.array([1.0, 0.7, 0.7])  # YUV channel weights (luma-dominant, perceptual)


def _yuv(a):
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    y = 0.299 * r + 0.587 * g + 0.114 * b
    return np.stack([y, (b - y) * 0.493, (r - y) * 0.877], axis=-1)


_PAL = _yuv(np.array(C64_PALETTE, dtype=np.float64))

_SCRAM_IDX = np.array(NUIFLI_SCRAM)[:, None] + np.arange(COLS)
_COLOUR_IDX = np.array(_SPRITE_COLOUR_BASE)[None, :] + np.arange(HEIGHT // 2)[:, None]
_SPRITE_IDX = np.array(list(_sprite_addr_map().values())).reshape(HEIGHT, N_SPRITES * 3)


@njit(cache=True, nogil=True)
def _dither_kernel(work, palv, wt, comb, ink, paper, spr):
    """Serpentine 2px-pair Floyd-Steinberg over ``work`` (H,W,3, mutated in place).

    Each pair takes the cheapest hardware-valid (left,right) source combo from
    {ink, paper, sprite} and diffuses its residual. Returns per-pixel source labels.
    """
    h, w = work.shape[0], work.shape[1]
    label = np.zeros((h, w), np.int8)
    for y in range(h):
        lp = y >> 1
        has_nxt = y + 1 < h
        l2r = (y & 1) == 0
        direction = 1 if l2r else -1
        x = 0 if l2r else w - 2
        while 0 <= x <= w - 2:
            c = x >> 3
            s = (c - 3) // 6 if 3 <= c <= 38 else -1
            ci, cp = ink[lp, c], paper[lp, c]
            cs = spr[lp, s] if s >= 0 else -1
            best, bca, bcb = 1e30, 0, 0
            for t in range(comb.shape[0]):
                ca, cb = comb[t, 0], comb[t, 1]
                k0 = ci if ca == 0 else (cp if ca == 1 else cs)
                k1 = ci if cb == 0 else (cp if cb == 1 else cs)
                if k0 < 0 or k1 < 0:
                    continue
                cost = 0.0
                for ch in range(3):
                    e0 = (work[y, x, ch] - palv[k0, ch]) * wt[ch]
                    e1 = (work[y, x + 1, ch] - palv[k1, ch]) * wt[ch]
                    cost += e0 * e0 + e1 * e1
                if cost < best:
                    best, bca, bcb = cost, ca, cb
            label[y, x], label[y, x + 1] = bca, bcb
            k0 = ci if bca == 0 else (cp if bca == 1 else cs)
            k1 = ci if bcb == 0 else (cp if bcb == 1 else cs)
            for which in range(2):
                xx = x + which
                kk = k0 if which == 0 else k1
                fx = xx + direction
                for ch in range(3):
                    qe = work[y, xx, ch] - palv[kk, ch]
                    if 0 <= fx < w:
                        work[y, fx, ch] += (7.0 / 16.0) * qe
                    if has_nxt:
                        if 0 <= xx - direction < w:
                            work[y + 1, xx - direction, ch] += (3.0 / 16.0) * qe
                        work[y + 1, xx, ch] += (5.0 / 16.0) * qe
                        if 0 <= fx < w:
                            work[y + 1, fx, ch] += (1.0 / 16.0) * qe
            x += 2 * direction
    return label


@njit(cache=True, nogil=True)
def _cell_tables(img, lp, pal, wt, pw, d, ppw):
    """Fill line-pair ``lp``'s per-cell-pixel tables, both (col,px,16).

    ``d`` is the weighted squared distance to each colour and ``ppw`` the dot of
    the weighted pixel with each weighted colour ``pw``.
    """
    ncol, npx, ncolour = d.shape
    for c in range(ncol):
        for p in range(npx):
            px = img[2 * lp + p // 8, 8 * c + p % 8]
            for k in range(ncolour):
                dist = 0.0
                dot = 0.0
                for ch in range(3):
                    e = (px[ch] - pal[k, ch]) * wt[ch]
                    dist += e * e
                    dot += (px[ch] * wt[ch]) * pw[k, ch]
                d[c, p, k] = dist
                ppw[c, p, k] = dot


@njit(cache=True, nogil=True, error_model="numpy")
def _segment_dist(d, ppw, pwpw, len2, seg):
    """Fill ``seg[p,i,j]``: a cell pixel's squared distance to palette segment i..j.

    Projects onto the segment (squared length ``len2``), clamps to its ends, and
    takes the line distance by Pythagoras from ``d`` and ``ppw``.
    """
    npx, ncolour = d.shape
    for p in range(npx):
        for i in range(ncolour):
            di, pi, wi = d[p, i], ppw[p, i], pwpw[i, i]
            for j in range(ncolour):
                t = ((ppw[p, j] - pi) - (pwpw[i, j] - wi)) / len2[i, j]
                tc = max(min(t, 1.0), 0.0)
                seg[p, i, j] = d[p, j] if t > 1 else di - (tc * tc) * len2[i, j]


@njit(cache=True, nogil=True)
def _pick_pair(d, seg, sprite, texture, cohere, above_ink, above_paper):
    """Best (ink, paper) for one cell: ``d`` (px,16), ``seg`` (px,16,16).

    Cost blends nearest-endpoint error with segment (dithered) error by
    ``texture``; ``sprite`` (or -1) is a third point in both. ``above_ink < 0``
    means there is no line-pair above to stay coherent with.
    """
    npx, ncolour = d.shape
    m = d.copy()
    reach = np.full(npx, np.inf)
    if sprite >= 0:
        for p in range(npx):
            reach[p] = d[p, sprite]
            for k in range(ncolour):
                m[p, k] = min(d[p, k], reach[p])
    near = np.empty(ncolour)
    segsum = np.zeros(ncolour)
    best, bi, bj = np.inf, 0, 0
    for i in range(ncolour):
        near[:] = 0.0
        for p in range(npx):
            mi = m[p, i]
            for j in range(ncolour):
                near[j] += min(mi, m[p, j])
        if texture > 0:
            segsum[:] = 0.0
            for p in range(npx):
                sd = reach[p]
                for j in range(ncolour):
                    segsum[j] += min(seg[p, i, j], sd)
        for j in range(ncolour):
            cost = (1 - texture) * near[j] + texture * segsum[j] if texture > 0 else near[j]
            if above_ink >= 0:
                if i not in (above_ink, above_paper):
                    cost += cohere
                if j not in (above_ink, above_paper):
                    cost += cohere
            if cost < best:
                best, bi, bj = cost, i, j
    return bi, bj


@njit(cache=True, nogil=True)
def _pick_sprite(d, ink, paper, c0, cohere, above):
    """Best sprite colour for the six cells from column ``c0`` of one line-pair."""
    npx, ncolour = d.shape[1], d.shape[2]
    total = np.zeros(ncolour)
    cell = np.empty(ncolour)
    for c in range(c0, c0 + 6):
        cell[:] = 0.0
        for p in range(npx):
            bb = min(d[c, p, ink[c]], d[c, p, paper[c]])
            for k in range(ncolour):
                cell[k] += min(bb, d[c, p, k])
        total += cell
    best, bk = np.inf, 0
    for k in range(ncolour):
        cost = total[k] + cohere if above >= 0 and k != above else total[k]
        if cost < best:
            best, bk = cost, k
    return bk


@njit(cache=True, nogil=True)
def _codesign_kernel(img, pal, wt, iters, cohere, texture):
    """Choose ink/paper per cell and sprite colour per region, top to bottom.

    ``img`` is YUV (2*lp,320,3). A region alternates cell and sprite choices up to
    ``iters`` times, stopping at a fixed point; ``cohere`` penalises differing
    from the line-pair above.
    """
    nlp, ncol, ncolour = img.shape[0] // 2, img.shape[1] // 8, pal.shape[0]
    pw = pal * wt
    pwpw = np.empty((ncolour, ncolour))
    len2 = np.empty((ncolour, ncolour))
    for i in range(ncolour):
        for j in range(ncolour):
            pwpw[i, j] = pw[i, 0] * pw[j, 0] + pw[i, 1] * pw[j, 1] + pw[i, 2] * pw[j, 2]
    for i in range(ncolour):
        for j in range(ncolour):
            gap = pwpw[i, i] + pwpw[j, j] - 2 * pwpw[i, j]
            len2[i, j] = gap if gap > 1e-9 else 1.0
    ink = np.zeros((nlp, ncol), np.int64)
    paper = np.zeros((nlp, ncol), np.int64)
    spr = np.full((nlp, N_SPRITES), -1, np.int64)
    d = np.empty((ncol, CELL_PX, ncolour))
    ppw = np.empty((ncol, CELL_PX, ncolour))
    seg = np.empty((6, CELL_PX, ncolour, ncolour))
    for lp in range(nlp):
        _cell_tables(img, lp, pal, wt, pw, d, ppw)
        for c in range(ncol):
            if iters > 0 and not 3 <= c <= 38:
                if texture > 0:
                    _segment_dist(d[c], ppw[c], pwpw, len2, seg[0])
                ai, ap = (ink[lp - 1, c], paper[lp - 1, c]) if lp > 0 else (-1, -1)
                ink[lp, c], paper[lp, c] = _pick_pair(d[c], seg[0], -1, texture, cohere, ai, ap)
        for s in range(N_SPRITES):
            c0 = 3 + 6 * s
            if texture > 0:
                for k in range(6):
                    _segment_dist(d[c0 + k], ppw[c0 + k], pwpw, len2, seg[k])
            for _ in range(iters):
                shown = spr[lp, s]
                for k in range(6):
                    c = c0 + k
                    ai, ap = (ink[lp - 1, c], paper[lp - 1, c]) if lp > 0 else (-1, -1)
                    ink[lp, c], paper[lp, c] = _pick_pair(
                        d[c], seg[k], shown, texture, cohere, ai, ap
                    )
                above = spr[lp - 1, s] if lp > 0 else -1
                spr[lp, s] = _pick_sprite(d, ink[lp], paper[lp], c0, cohere, above)
                if spr[lp, s] == shown:
                    break
    return ink, paper, spr


def encode_clean(
    rgb: np.ndarray, iters: int = 3, cohere: float = 600.0, texture: float = 0.7
) -> bytearray:
    """FLI-aware encode of ``rgb`` (200,320,3) to a NUFLI body, flibug edge excluded.

    ``cohere`` penalises changing a cell's ink/paper or a region's sprite colour
    from the line-pair above (higher = less streaking). ``texture`` (0..1) blends
    the colour choice from nearest-endpoint error (flat) to dithered segment error.
    """
    img = _yuv(rgb.astype(np.float64))
    ink, paper, spr = _codesign_kernel(img, _PAL, _WT, iters, float(cohere), float(texture))
    label = _dither_kernel(img, _PAL, _WT, _COMB, ink, paper, spr)

    body = np.zeros(NUFLI_BODY_SIZE, np.uint8)
    body[_SCRAM_IDX] = (ink << 4) | paper
    body[_COLOUR_IDX] = np.maximum(spr, 0)
    hires = np.packbits(label == INK, axis=1).reshape((HEIGHT // 8, 8, COLS)).swapaxes(1, 2)
    (hi, split), (lo, rest) = _BITMAP_HI, _BITMAP_LO
    body[hi : hi + split] = hires.reshape(-1)[:split]
    body[lo : lo + rest] = hires.reshape(-1)[split:]
    sprites = np.packbits(label[:, FLI : WIDTH - 8 : 2] == SPRITE, axis=1)
    lit = sprites != 0
    body[_SPRITE_IDX[lit]] = sprites[lit]
    return bytearray(body)
