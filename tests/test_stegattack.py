"""Tests for the steganography-destruction pipeline (resilience.stegattack)."""

import io

import numpy as np
import pytest
from PIL import Image

from locker import image_wm as wm
from resilience import stegattack
from tests.conftest import KEY


@pytest.fixture(scope="module")
def image():
    """Synthetic 800x600 image with smooth gradients + texture."""
    rng = np.random.default_rng(0)
    h, w = 800, 600
    yy, xx = np.mgrid[:h, :w].astype(np.float32)
    img = np.stack(
        [
            120 + 60 * np.sin(xx / 200),
            110 + 50 * np.cos(yy / 180),
            100 + 40 * np.sin((xx + yy) / 300),
        ],
        -1,
    )
    img += rng.normal(0, 8, img.shape).astype(np.float32)
    return np.clip(img, 0, 255).astype(np.uint8)


@pytest.fixture(scope="module")
def marked(image):
    token = wm.new_token()
    return wm.embed(image, token, KEY), token


@pytest.mark.parametrize("profile", ["quick", "robust", "extreme"])
def test_pipeline_breaks_watermark(profile, marked):
    """Each profile should either destroy the watermark or corrupt it."""
    img, token = marked
    result = stegattack.run(img, stegattack.profiles()[profile], ssim_min=0.90)
    r = wm.extract_blind(result.image, KEY)
    assert not r.valid or r.message != token, (
        f"{profile}: watermark survived (valid={r.valid}, message={r.message!r})"
    )


def test_pipeline_preserves_quality(marked):
    """SSIM must stay above the configured threshold for the robust profile."""
    img, _ = marked
    result = stegattack.run(img, stegattack.profiles()["robust"], ssim_min=0.95)
    assert result.ssim >= 0.95, f"SSIM {result.ssim:.4f} < 0.95"
    assert result.psnr >= 30, f"PSNR {result.psnr:.2f} dB < 30 dB"


def test_sanitize_is_lossless(image):
    """Sanitization alone must not change pixels or SSIM."""
    result = stegattack.run(image, [stegattack.Step("sanitize", stegattack.sanitize)])
    assert result.ssim > 0.999
    assert result.psnr > 60


def test_individual_attacks(image):
    """Each attack function should run without error and preserve shape."""
    attacks = [
        stegattack.lsb_zero,
        stegattack.lsb_random,
        stegattack.gauss_noise,
        stegattack.median3,
        stegattack.gauss_blur,
        stegattack.resample,
        stegattack.rotate_crop,
        stegattack.elastic,
        stegattack.jpeg_recompress,
        stegattack.dwt_threshold,
        stegattack.fft_lowpass,
    ]
    for fn in attacks:
        out = fn(image, 0.5)
        assert out.shape == image.shape, f"{fn.__name__} changed shape"
        assert out.dtype == np.uint8, f"{fn.__name__} changed dtype"


@pytest.mark.parametrize("shape", [(64, 48), (63, 47)])
def test_dwt_threshold_perfect_reconstruction(shape):
    """2x2-constant blocks have zero detail subbands -> output == input."""
    rng = np.random.default_rng(1)
    h, w = shape
    blocks = rng.integers(0, 256, ((h + 1) // 2, (w + 1) // 2, 3), dtype=np.uint8)
    img = blocks.repeat(2, axis=0).repeat(2, axis=1)[:h, :w]
    out = stegattack.dwt_threshold(img, 0.5)
    assert out.shape == img.shape
    assert np.abs(out.astype(int) - img.astype(int)).max() <= 1


@pytest.mark.parametrize("profile", ["robust", "extreme"])
def test_dwt_step_is_applied(profile, marked):
    """The dwt step must actually run (not be skipped by an exception)."""
    img, _ = marked
    result = stegattack.run(img, stegattack.profiles()[profile], ssim_min=0.90)
    dwt = [s for s in result.steps if s.name == "dwt"]
    assert dwt and dwt[0].ok and dwt[0].intensity > 0


def test_ssim_and_psnr_metrics(image):
    """Metrics should be sane: identical -> SSIM~1, PSNR=inf; noisy -> lower."""
    assert stegattack.ssim(image, image) > 0.999
    assert stegattack.psnr(image, image) == float("inf")
    noisy = stegattack.gauss_noise(image, 1.0)
    assert stegattack.ssim(image, noisy) < 0.999
    assert stegattack.psnr(image, noisy) < 60


def test_pipeline_result_metadata(marked):
    """PipelineResult should record per-step metrics."""
    img, _ = marked
    result = stegattack.run(img, stegattack.profiles()["quick"], ssim_min=0.95)
    assert len(result.steps) == len(stegattack.profiles()["quick"])
    assert all(hasattr(s, "name") and hasattr(s, "ssim") for s in result.steps)
