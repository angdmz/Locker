import io
import json
import os

import numpy as np
import pytest
from PIL import Image

from locker import image_wm as wm
from resilience.attacks import ATTACKS, THRESHOLDS
from tests.conftest import KEY, REPORTS, RESULTS, ROOT


def _psnr(a, b):
    mse = np.mean((a.astype(np.float64) - b.astype(np.float64)) ** 2)
    return 10 * np.log10(255 ** 2 / mse) if mse else float("inf")


def _record(id_, category, tier, rate, confidence):
    RESULTS.append({"id": id_, "category": category, "tier": tier, "rate": rate, "confidence": confidence})


def test_imperceptibility(corpus):
    values = [_psnr(wm.load(p), wm.load(io.BytesIO(m))) for p, m, _ in corpus]
    worst = min(values)
    _record(f"psnr_min_ge_42 ({worst:.1f}dB)", "quality", "must", float(worst >= 42), 0.0)
    assert worst >= 42, f"min PSNR {worst:.2f} dB"


def test_no_false_positives(corpus):
    other = os.urandom(32)
    for p, marked, _ in corpus:
        orig = wm.load(p)
        assert not wm.extract_blind(orig, KEY).valid, p.name
        assert not wm.extract(wm.load(io.BytesIO(marked)), other).valid, p.name


def test_no_false_positives_blind_other_key(corpus):
    other = os.urandom(32)
    for p, marked, _ in corpus:
        r = wm.extract_blind(wm.load(io.BytesIO(marked)), other)
        assert not r.valid and r.message is None, p.name


@pytest.mark.parametrize("attack", ATTACKS, ids=lambda a: a.id)
def test_attack(attack, corpus):
    ok, conf = 0, []
    for i, (p, marked, token) in enumerate(corpus):
        attacked = attack.fn(Image.open(io.BytesIO(marked)).convert("RGB"))
        if i == 0:
            (REPORTS / "samples").mkdir(parents=True, exist_ok=True)
            attacked.save(REPORTS / "samples" / f"{attack.id}.jpg", quality=90)
        r = wm.extract_blind(np.asarray(attacked), KEY)
        assert r.message in (None, token), f"{p.name}: false accusation"
        ok += r.valid
        conf.append(r.confidence)
    rate = ok / len(corpus)
    _record(attack.id, attack.category, attack.tier, rate, float(np.mean(conf)))
    threshold = THRESHOLDS[attack.tier]
    if threshold is not None:
        assert rate >= threshold, f"{attack.id}: {rate:.0%} < {threshold:.0%}"


@pytest.mark.parametrize("k", [2, 3, 5])
def test_collusion(k, corpus):
    hits = 0
    sample = corpus[:3]
    for p, _, _ in sample:
        orig = wm.load(p)
        tokens = [wm.new_token() for _ in range(k)]
        copies = [wm.load(io.BytesIO(wm.encode(wm.embed(orig, t, KEY)))) for t in tokens]
        avg = np.round(np.mean(copies, axis=0)).astype(np.uint8)
        r = wm.extract_blind(avg, KEY)
        assert r.message is None or r.message in tokens, "collusion produced an innocent token"
        hits += r.valid
    _record(f"average_{k}_copies", "collusion", "info", hits / len(sample), 0.0)


def _real_cases():
    manifest = ROOT / "testdata" / "real" / "manifest.json"
    return json.loads(manifest.read_text(encoding="utf-8")) if manifest.exists() else []


@pytest.mark.parametrize("case", _real_cases(), ids=lambda c: c["file"])
def test_real_platform(case):
    base = ROOT / "testdata"
    r = wm.extract_blind(wm.load(base / "real" / case["file"]), KEY)
    expected = bytes.fromhex(case["message_hex"])
    _record(case["file"], "real", "must", float(r.message == expected), r.confidence)
    assert r.message == expected
