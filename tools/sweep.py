import argparse
import dataclasses
import glob
import hashlib
import io
import time

import cv2
import numpy as np
from PIL import Image

from locker import image_wm as wm, sync
from resilience.attacks import ATTACKS

KEY = b"\x11" * 32


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--attacks", required=True, help="comma-separated attack ids, 'none' = no attack")
    ap.add_argument("--n", type=int, default=12, help="number of photos from testdata/photos")
    ap.add_argument("--blind", action="store_true", help="use extract_blind (includes sync) instead of extract")
    ap.add_argument("overrides", nargs="*", help="Config overrides, e.g. tile=32 step=16")
    args = ap.parse_args()

    kw = {}
    for o in args.overrides:
        k, v = o.split("=", 1)
        kw[k] = type(getattr(wm.Config(), k))(v)
    cfg = dataclasses.replace(wm.Config(), **kw)

    fns = {a.id: a.fn for a in ATTACKS}
    fns["none"] = lambda im: im
    ids = args.attacks.split(",")
    photos = sorted(glob.glob("testdata/photos/*"))[:args.n]
    res = {i: "" for i in ids}
    psnr, times = [], []
    for n, p in enumerate(photos):
        orig = wm.load(p)
        tok = hashlib.sha256(b"sweep%d" % n).digest()[:wm.TOKEN_LEN]
        marked = wm.load(io.BytesIO(wm.encode(wm.embed(orig, tok, KEY, cfg))))
        psnr.append(10 * np.log10(255 ** 2 / np.mean((orig.astype(float) - marked) ** 2)))
        for i in ids:
            att = np.asarray(fns[i](Image.fromarray(marked)))
            t0 = time.time()
            r = (wm.extract_blind if args.blind else wm.extract)(att, KEY, cfg)
            times.append(time.time() - t0)
            if r.message == tok:
                res[i] += "1"
                continue
            y = att.astype(np.float32) @ wm.LUMA
            s0 = min(1.0, sync.ANALYSIS_SIDE / max(y.shape))
            a = y if s0 >= 1 else cv2.resize(y, (round(y.shape[1] * s0), round(y.shape[0] * s0)),
                                             interpolation=cv2.INTER_AREA)
            res[i] += "0" if sync.lattice(sync.highpass(a), cfg.tile * 8) is not None else "-"
    print(f"cfg={kw}  psnr min={min(psnr):.1f} mean={np.mean(psnr):.1f}  extract max={max(times):.1f}s")
    for i, s in res.items():
        print(f"{i:<26} ok={s.count('1')}/{len(s)}  {s}")


if __name__ == "__main__":
    main()
