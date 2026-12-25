#!/usr/bin/env python3
"""Time the clean NUFLI encoder and fingerprint its output.

Encodes a fixed image set and prints ms/frame per stage plus a SHA-256 per image
over the NUFLI body and packed slot; equal digests before and after an encoder
change mean the output is byte-identical.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import make_movie
import numpy as np
from PIL import Image
from tqdm import tqdm

from nuvie.nufli import HEIGHT, WIDTH, NufliImage
from nuvie.pack import build_slot
from nuvie.testpattern import make_frame


def images() -> dict:
    """The named benchmark images, identical on every run."""
    rng = np.random.default_rng(0)
    noise = Image.fromarray(rng.integers(0, 256, (HEIGHT, WIDTH, 3), dtype=np.uint8), "RGB")
    coarse = Image.fromarray(rng.integers(0, 256, (13, 20, 3), dtype=np.uint8), "RGB")
    out = {f"colour{i}": make_frame(i, "colour") for i in (0, 7, 33)}
    out.update({f"grey{i}": make_frame(i, "greyscale") for i in (0, 7)})
    out["barcode5"] = make_movie.make_frame(5)
    out["noise"] = noise
    out["smooth"] = coarse.resize((WIDTH, HEIGHT), Image.Resampling.BICUBIC)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repeat", type=int, default=1, help="timed passes over the image set")
    args = ap.parse_args(argv)

    imgs = images()
    NufliImage.from_image(next(iter(imgs.values())))
    stages = {"encode": 0.0, "pack": 0.0, "decode": 0.0}
    digests = {}
    work = [(name, img) for _ in range(args.repeat) for name, img in imgs.items()]
    for name, img in tqdm(work, unit="frame"):
        t0 = time.perf_counter()
        nuf = NufliImage.from_image(img)
        t1 = time.perf_counter()
        slot = build_slot(nuf)
        t2 = time.perf_counter()
        nuf.decode_indices()
        t3 = time.perf_counter()
        stages["encode"] += t1 - t0
        stages["pack"] += t2 - t1
        stages["decode"] += t3 - t2
        digests[name] = hashlib.sha256(nuf.body + slot).hexdigest()

    for name, digest in digests.items():
        print(f"{name:10s} {digest}")
    print("all        " + hashlib.sha256("".join(digests.values()).encode()).hexdigest())
    for stage, total in stages.items():
        print(f"{stage:7s} {1000 * total / len(work):8.2f} ms/frame")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
