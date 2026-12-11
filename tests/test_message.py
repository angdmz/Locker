import io
import json

import cv2
import numpy as np
import pytest

from locker import image_wm as wm
from locker import protect, verify

KEY = b"k" * 32


@pytest.fixture(scope="module")
def image():
    rng = np.random.default_rng(0)
    h, w = 1600, 1200
    yy, xx = np.mgrid[:h, :w].astype(np.float32)
    img = np.stack([120 + 60 * np.sin(xx / 300), 110 + 50 * np.cos(yy / 250), 100 + 40 * np.sin((xx + yy) / 400)], -1)
    img = cv2.GaussianBlur(img + rng.normal(0, 6, img.shape).astype(np.float32), (0, 0), 1.2)
    return np.clip(img, 0, 255).astype(np.uint8)


def _roundtrip(image, message, cfg=wm.Config()):
    marked = wm.load(io.BytesIO(wm.encode(wm.embed(image, message, KEY, cfg))))
    return wm.extract(marked, KEY, cfg)


@pytest.mark.parametrize("message", [b"", b"x", wm.new_token(), "ñandú 🦤".encode("utf-8"), bytes(range(64))])
def test_roundtrip_bytes(image, message):
    r = _roundtrip(image, message)
    assert r.valid and r.message == message


def test_roundtrip_json(image):
    payload = json.dumps({"creator": "c_91", "photo": 1832, "sub": "u_77812", "ts": 1765462800}).encode()
    r = _roundtrip(image, payload)
    assert json.loads(r.message) == json.loads(payload)


def test_too_large_raises(image):
    cap = wm.capacity(*image.shape[:2])
    with pytest.raises(ValueError):
        wm.embed(image, b"\0" * (cap + 1), KEY)


def test_capacity_boundary_fits(image):
    cap = wm.capacity(*image.shape[:2])
    assert cap > 0
    assert _roundtrip(image, b"\xab" * cap).message == b"\xab" * cap


def test_repetition_decreases_with_size(image):
    reps = [wm.repetition(*image.shape[:2], n) for n in (8, 64, 256)]
    assert reps[0] > reps[1] > reps[2]


def test_wrong_key_invalid(image):
    marked = wm.embed(image, b"secret", KEY)
    assert not wm.extract(marked, b"z" * 32).valid


def test_entry_points(image, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("LOCKER_KEY", KEY.hex())
    src = tmp_path / "photo.png"
    src.write_bytes(wm.encode(image, "PNG"))
    message = '{"sub":"u_77812","photo":1832}'
    protect.main([str(src), message])
    out = json.loads(capsys.readouterr().out)["output"]
    with pytest.raises(SystemExit) as exc:
        verify.main([out])
    assert exc.value.code == 0
    assert json.loads(capsys.readouterr().out)["message"] == message
