import argparse
import csv
import io
import os
from pathlib import Path

import numpy as np
from PIL import Image

from locker import image_wm as wm
from resilience.attacks import ATTACKS

DEFAULT_SIZES = [8, 16, 32, 64, 128, 256, 512, 1024]
DEFAULT_ATTACKS = ["whatsapp_standard", "instagram_feed_4x5", "discord_webp", "screenshot_then_whatsapp",
                   "jpeg_50", "crop_10", "mirror", "reupload_chain_5"]


def _photos(path: Path) -> list[Path]:
    if path.is_file():
        return [path]
    return sorted(p for p in path.iterdir() if p.suffix.lower() in {".jpg", ".jpeg", ".png"})


def run(photos: list[Path], sizes: list[int], attack_ids: list[str], trials: int, cfg: wm.Config) -> list[dict]:
    attacks = {"none": lambda im: im} | {a.id: a.fn for a in ATTACKS if a.id in attack_ids}
    originals = [(p, wm.load(p)) for p in photos]
    rows = []
    for size in sizes:
        stats = {name: [] for name in attacks}
        reps = []
        for p, orig in originals:
            h, w = orig.shape[:2]
            if size > wm.capacity(h, w, cfg):
                continue
            reps.append(wm.repetition(h, w, size, cfg))
            for _ in range(trials):
                key, message = os.urandom(32), os.urandom(size)
                marked = Image.open(io.BytesIO(wm.encode(wm.embed(orig, message, key, cfg)))).convert("RGB")
                for name, fn in attacks.items():
                    r = wm.extract_blind(np.asarray(fn(marked)), key, cfg)
                    stats[name].append((r.message == message, r.message not in (None, message),
                                        r.confidence, r.ecc_used))
        for name, s in stats.items():
            rows.append({
                "size": size,
                "attack": name,
                "repetition": round(float(np.mean(reps)), 1) if reps else None,
                "n": len(s),
                "success": float(np.mean([x[0] for x in s])) if s else None,
                "wrong": int(sum(x[1] for x in s)),
                "confidence": float(np.mean([x[2] for x in s])) if s else None,
                "ecc_used": float(np.mean([x[3] for x in s])) if s else None,
            })
            print(f"size={size:<5} {name:<26} " + (
                f"ok={rows[-1]['success']:.0%} conf={rows[-1]['confidence']:.2f} ecc={rows[-1]['ecc_used']:.2f}"
                if s else "does not fit"), flush=True)
    return rows


def write(rows: list[dict], attack_names: list[str], out: Path, photos: list[Path], cfg: wm.Config) -> None:
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "capacity.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    sizes = sorted({r["size"] for r in rows})
    by = {(r["size"], r["attack"]): r for r in rows}
    caps = [wm.capacity(*wm.load(p).shape[:2], cfg) for p in photos]
    lines = [
        "# Capacity vs robustness", "",
        f"photos={len(photos)}  step={cfg.step}  work_long_side={cfg.work_long_side}  "
        f"capacity(min_repeat={cfg.min_repeat})={min(caps)} bytes", "",
        "Cell: success% / ecc_used (fraction of Reed-Solomon correction consumed; near 1 = about to fail).", "",
        "| bytes | reps/bit | " + " | ".join(attack_names) + " |",
        "|---|---|" + "---|" * len(attack_names),
    ]
    for size in sizes:
        cells = []
        for name in attack_names:
            r = by[(size, name)]
            cells.append("n/a" if r["success"] is None else f"{r['success']:.0%} / {r['ecc_used']:.2f}"
                         + (f" WRONG={r['wrong']}" if r["wrong"] else ""))
        rep = by[(size, attack_names[0])]["repetition"]
        lines.append(f"| {size} | {rep if rep is not None else 'n/a'} | " + " | ".join(cells) + " |")
    (out / "capacity.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="capacity")
    p.add_argument("path", help="a photo or a folder of photos")
    p.add_argument("--sizes", type=int, nargs="+", default=DEFAULT_SIZES)
    p.add_argument("--attacks", nargs="+", default=DEFAULT_ATTACKS)
    p.add_argument("--trials", type=int, default=2)
    p.add_argument("--min-repeat", type=int, default=1)
    p.add_argument("--n", type=int, default=0, help="use n photos evenly spaced in the folder (0 = all)")
    p.add_argument("--out", default="reports")
    a = p.parse_args(argv)
    photos = _photos(Path(a.path))
    if a.n and a.n < len(photos):
        photos = photos[::len(photos) // a.n][:a.n]
    cfg = wm.Config(min_repeat=a.min_repeat)
    rows = run(photos, a.sizes, a.attacks, a.trials, cfg)
    write(rows, ["none"] + [x for x in a.attacks if x != "none"], Path(a.out), photos, cfg)


if __name__ == "__main__":
    main()
