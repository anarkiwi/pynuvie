"""The encoder's numba kernels: JIT against Python semantics, and what they produce."""

import hashlib

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("numba")
pytest.importorskip("PIL")

from PIL import Image

from nuvie._clean import _COMB as COMB
from nuvie._clean import _PAL as PAL
from nuvie._clean import _WT as WT
from nuvie._clean import _cell_tables as cell_tables
from nuvie._clean import _codesign_kernel as codesign_kernel
from nuvie._clean import _dither_kernel as dither_kernel
from nuvie._clean import _pick_pair as pick_pair
from nuvie._clean import _pick_sprite as pick_sprite
from nuvie._clean import _segment_dist as segment_dist
from nuvie._clean import _yuv as to_yuv
from nuvie._clean import encode_clean
from nuvie._flibug import _PAL as EDGE_PAL
from nuvie._flibug import _WEIGHTS as WEIGHTS
from nuvie._flibug import (
    COLOUR_COLS,
    encode_flibug,
)
from nuvie._flibug import _flibug_kernel as flibug_kernel
from nuvie._flibug import _line_cost as line_cost
from nuvie._flibug import _pair_cost as pair_cost
from nuvie._flibug import _pool as colour_pool
from nuvie.nufli import NUFLI_BODY_SIZE, NufliImage
from nuvie.pack import build_movie, build_slot
from nuvie.palette import C64_PALETTE
from nuvie.testpattern import make_frame

RNG = np.random.default_rng(7)
YUV = to_yuv(RNG.integers(0, 256, (6, 320, 3)).astype(np.float64))
PW = PAL * WT
PWPW = PW @ PW.T


def _tables():
    d, ppw = np.empty((40, 16, 16)), np.empty((40, 16, 16))
    cell_tables(YUV, 1, PAL, WT, PW, d, ppw)
    return d, ppw


def _segments(d, ppw, len2):
    seg = np.empty((16, 16, 16))
    segment_dist(d, ppw, PWPW, len2, seg)
    return seg


def _len2():
    gap = PWPW.diagonal()[:, None] + PWPW.diagonal() - 2 * PWPW
    return np.where(gap > 1e-9, gap, 1.0)


def _edge(rgb_rows):
    """Flibug kernel inputs for a (200,24,3) edge image."""
    arr = np.asarray(rgb_rows, dtype=np.int64)
    err = np.abs((arr[:, :, None, :] - EDGE_PAL) * WEIGHTS).sum(axis=3).astype(np.int64)
    nearest = err.argmin(axis=2)
    used = (nearest.reshape(-1, 3, 8, 1) == np.arange(16)).any(axis=2)
    return err, nearest, used


def _noise_edge(lines=8):
    return _edge(RNG.integers(0, 256, (lines, 24, 3)))


def _same(a, b):
    a, b = (x if isinstance(x, tuple) else (x,) for x in (a, b))
    return len(a) == len(b) and all(np.array_equal(x, y) for x, y in zip(a, b))


def _cases():
    d, ppw = _tables()
    len2 = _len2()
    seg = _segments(d[5], ppw[5], len2)
    ink, paper = RNG.integers(0, 16, (2, 40))
    err, nearest, used = _noise_edge()
    cols = np.array([3, 7, -1, -1, -1, -1, 1, 3, -1, 12])
    yield cell_tables, (YUV, 2, PAL, WT, PW, d.copy(), ppw.copy())
    yield segment_dist, (d[5], ppw[5], PWPW, len2, np.empty((16, 16, 16)))
    yield pick_pair, (d[5], seg, -1, 0.7, 600.0, -1, -1)
    yield pick_pair, (d[5], seg, 9, 0.7, 600.0, 2, 11)
    yield pick_pair, (d[5], seg, 9, 0.0, 600.0, 2, 11)
    yield pick_sprite, (d, ink, paper, 9, 600.0, 4)
    yield codesign_kernel, (YUV, PAL, WT, 3, 600.0, 0.7)
    yield codesign_kernel, (YUV, PAL, WT, 0, 600.0, 0.0)
    ink3, paper3, spr3 = codesign_kernel(YUV, PAL, WT, 3, 600.0, 0.7)
    yield dither_kernel, (
        YUV.copy(),
        PAL,
        WT,
        COMB,
        ink3,
        paper3,
        spr3,
    )
    yield pair_cost, (err[0, 0], err[0, 1], cols)
    yield pair_cost, (err[0, 0], err[0, 1], np.full(10, -1))
    yield line_cost, (err, used, 0, cols.copy(), np.empty((3, 2), np.int64))
    yield line_cost, (err, used, 1, cols.copy(), np.empty((3, 2), np.int64))
    yield colour_pool, (nearest, 2, np.empty(5, np.int64))
    yield flibug_kernel, (err, nearest, used)


@pytest.mark.parametrize("kernel,args", list(_cases()), ids=lambda v: getattr(v, "__name__", None))
def test_jit_matches_python(kernel, args):
    jit_args = tuple(a.copy() if isinstance(a, np.ndarray) else a for a in args)
    py_args = tuple(a.copy() if isinstance(a, np.ndarray) else a for a in args)
    assert _same(kernel(*jit_args), kernel.py_func(*py_args))
    assert _same(jit_args, py_args)


def test_segment_distance_is_geometric():
    d, ppw = _tables()
    seg = _segments(d[5], ppw[5], _len2())
    cell = YUV[2:4, 40:48].reshape(16, 3) * WT
    a, b = PW[:, None, :], PW[None, :, :]
    t = np.clip(((cell[:, None, None] - a) * (b - a)).sum(-1) / _len2(), 0, 1)
    nearest_on_segment = a + t[..., None] * (b - a)
    expected = ((cell[:, None, None] - nearest_on_segment) ** 2).sum(-1)
    np.testing.assert_allclose(seg, expected, rtol=1e-9, atol=1e-6)


def _shown(label, ink, paper, spr):
    """Colour index at each pixel, from the dither labels and the chosen colours."""
    sprite = np.full((spr.shape[0], 320), -1)
    sprite[:, 24:312] = np.repeat(spr, 48, axis=1)
    layers = [np.repeat(np.repeat(a, 2, 0), 320 // a.shape[1], 1) for a in (ink, paper, sprite)]
    return np.choose(label, layers)


def test_codesign_and_dither_reproduce_a_two_colour_image():
    stripes = np.where(np.arange(320) // 4 % 2 == 0, 2, 3)
    target = np.tile(stripes, (4, 1))
    yuv = to_yuv(np.array(C64_PALETTE, np.float64)[target])
    ink, paper, spr = codesign_kernel(yuv, PAL, WT, 3, 600.0, 0.7)
    assert {tuple(sorted(pair)) for pair in zip(ink.ravel(), paper.ravel())} == {(2, 3)}
    label = dither_kernel(yuv, PAL, WT, COMB, ink, paper, spr)
    assert np.array_equal(_shown(label, ink, paper, spr), target)


def test_coherence_keeps_the_colours_above():
    yuv = to_yuv(RNG.integers(0, 256, (6, 320, 3)).astype(np.float64))
    free = codesign_kernel(yuv, PAL, WT, 3, 0.0, 0.7)
    ink, paper, spr = codesign_kernel(yuv, PAL, WT, 3, 1e12, 0.7)
    assert np.array_equal(spr[1:], spr[:-1]) and not np.array_equal(free[2][1:], free[2][:-1])
    for below in (ink[1:], paper[1:]):
        assert ((below == ink[:-1]) | (below == paper[:-1])).all()
    assert not ((free[0][1:] == free[0][:-1]) | (free[0][1:] == free[1][:-1])).all()
    assert all(np.array_equal(a[0], b[0]) for a, b in zip(free, (ink, paper, spr)))


def _render_edge(fb, inkpap, planes):
    """Colour index shown at each edge pixel, from the kernel's outputs."""
    bitmap, hires, multi = (np.unpackbits(p, axis=1) for p in planes)
    pair = np.repeat(multi[:, 0::2] * 2 + multi[:, 1::2], 2, axis=1)
    fb_px = np.repeat(fb, 2, axis=0)
    ink, paper = (np.repeat(np.repeat(inkpap[..., k], 2, 0), 8, 1) for k in (0, 1))
    multi_colour = np.choose(pair, [paper, fb_px[:, 1:2], fb_px[:, 3:4], fb_px[:, 2:3]])
    return np.where(bitmap == 1, ink, np.where(hires == 1, fb_px[:, 0:1], multi_colour))


@pytest.mark.parametrize("colours", [(6,), (2, 5), (2, 5, 14), (0, 1, 7, 13)])
def test_flibug_reproduces_a_representable_edge(colours):
    stripes = np.array(colours)[(np.arange(24) // 2) % len(colours)]
    target = np.tile(stripes, (200, 1))
    err, nearest, used = _edge(np.array(C64_PALETTE)[target])
    assert np.array_equal(nearest, target)
    assert np.array_equal(_render_edge(*flibug_kernel(err, nearest, used)), target)


def test_flibug_pool_orders_by_use_then_first_seen():
    nearest = np.array([[4] * 6 + [9] * 6 + [1] * 10 + [3, 2], [4] * 6 + [9] * 6 + [1] * 12])
    pool = np.empty(5, np.int64)
    assert colour_pool(nearest, 0, pool) == 4
    assert pool[:4].tolist() == [1, 4, 9, 3]


def test_flibug_switches_only_land_in_free_table_cells():
    img = make_frame(3)
    rgb = np.asarray(img, dtype=np.uint8)
    main = encode_clean(rgb)
    body = bytearray(main)
    encode_flibug(img, body, has_main=True)
    switched = 0
    for base in (c - 1 for c in COLOUR_COLS):
        for lp in range(1, 100):
            if body[base + lp] != main[base + lp] and body[base + lp] >> 4 != 0x1:
                switched += 1
                assert main[base + lp] == main[base + lp - 1]
                assert body[base + lp] >> 4 in (0x5, 0x6, 0x7, 0xE)
    assert switched


def test_flibug_alone_fills_the_colour_table():
    body = bytearray(NUFLI_BODY_SIZE)
    encode_flibug(make_frame(3), body, has_main=False)
    cells = {body[c - 1 + lp] for c in COLOUR_COLS for lp in range(101)}
    assert 0x0F in cells and 0x00 not in cells
    assert {cell >> 4 for cell in cells} <= {0x0, 0x1, 0x5, 0x6, 0x7, 0xE}


def test_encoder_output_is_pinned():
    digest = hashlib.sha256()
    for i in (0, 7):
        nuf = NufliImage.from_image(make_frame(i, "colour"))
        digest.update(nuf.body + build_slot(nuf))
    assert digest.hexdigest() == "608494d72645101d50d327bdd87f9458f1bdf88805d3900af910d137f4195638"


def test_build_movie_reports_progress(capsys):
    imgs = [Image.new("RGB", (320, 200), C64_PALETTE[k]) for k in (2, 5)]
    movie = build_movie(imgs, progress=True)
    assert movie.count_frames() == 2
    assert "2/2" in capsys.readouterr().err
