"""Steganography-destruction pipeline.

Applies progressive attacks (sanitization -> spatial -> geometric -> frequency)
with perceptual-quality validation (SSIM/PSNR) after each step.  Designed to
evaluate how well the watermark in ``locker.image_wm`` survives a motivated
attacker who knows the embedding scheme.

Phases
------
0. Baseline      - metrics only (PSNR / SSIM)
1. Sanitization  - rebuild pixels, strip metadata (lossless)
2. Spatial       - LSB zeroing, Gaussian noise, median / Gaussian blur
3. Geometric     - resampling, small rotation + crop, elastic warp
4. Frequency     - JPEG recompression, Haar-DWT soft-threshold, FFT low-pass

Phase 5 (generative / diffusion purification) is intentionally left out: it
requires PyTorch + large pretrained models and is orthogonal to the classical
pipeline.  Add it later as additional ``Step`` entries if needed.
"""

from __future__ import annotations

import argparse
import io
from dataclasses import dataclass, field
from typing import Callable

import cv2
import numpy as np
from PIL import Image
from scipy.fft import dctn, fft2, idctn, ifft2
from scipy.ndimage import gaussian_filter

Fn = Callable[[np.ndarray, float], np.ndarray]

LUMA = np.array([0.299, 0.587, 0.114], dtype=np.float32)


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Step:
    """One attack step.  ``intensity`` is in [0, 1] and scaled per-attack."""
    name: str
    fn: Fn
    intensity: float = 1.0


@dataclass
class StepResult:
    name: str
    intensity: float
    ssim: float
    psnr: float
    ok: bool


@dataclass
class PipelineResult:
    image: np.ndarray
    ssim: float
    psnr: float
    steps: list[StepResult] = field(default_factory=list)
    ok: bool = True


# ---------------------------------------------------------------------------
# Metrics (phase 0)
# ---------------------------------------------------------------------------

def psnr(a: np.ndarray, b: np.ndarray) -> float:
    """Peak signal-to-noise ratio in dB."""
    mse = np.mean((a.astype(np.float64) - b.astype(np.float64)) ** 2)
    return float("inf") if mse == 0 else float(10 * np.log10(255.0 ** 2 / mse))


def ssim(a: np.ndarray, b: np.ndarray) -> float:
    """SSIM on the luminance channel, 11x11 Gaussian window (sigma=1.5)."""
    if a.ndim == 3:
        a = a.astype(np.float32) @ LUMA
        b = b.astype(np.float32) @ LUMA
    a = a.astype(np.float64)
    b = b.astype(np.float64)
    c1 = (0.01 * 255) ** 2
    c2 = (0.03 * 255) ** 2
    mu_a = gaussian_filter(a, 1.5)
    mu_b = gaussian_filter(b, 1.5)
    mu_a2 = mu_a * mu_a
    mu_b2 = mu_b * mu_b
    mu_ab = mu_a * mu_b
    sigma_a2 = gaussian_filter(a * a, 1.5) - mu_a2
    sigma_b2 = gaussian_filter(b * b, 1.5) - mu_b2
    sigma_ab = gaussian_filter(a * b, 1.5) - mu_ab
    ssim_map = ((2 * mu_ab + c1) * (2 * sigma_ab + c2)) / (
        (mu_a2 + mu_b2 + c1) * (sigma_a2 + sigma_b2 + c2)
    )
    return float(np.mean(ssim_map))


# ---------------------------------------------------------------------------
# Phase 1 - sanitization (always lossless)
# ---------------------------------------------------------------------------

def sanitize(img: np.ndarray, intensity: float = 1.0) -> np.ndarray:
    """Rebuild the image from raw pixels, stripping all metadata.

    For in-memory RGB arrays this is effectively a no-op, but it guarantees a
    clean, contiguous uint8 RGB buffer and removes any alpha / palette / EXIF
    baggage that may have survived decoding.
    """
    buf = io.BytesIO()
    Image.fromarray(img).save(buf, format="PNG")
    buf.seek(0)
    with Image.open(buf) as im:
        return np.asarray(im.convert("RGB"))


# ---------------------------------------------------------------------------
# Phase 2 - spatial attacks
# ---------------------------------------------------------------------------

def lsb_zero(img: np.ndarray, intensity: float) -> np.ndarray:
    """Zero the lowest 1-2 bits of every RGB channel."""
    n = 1 + int(round(intensity))  # 1 or 2 bits
    mask = np.uint8((0xFF << n) & 0xFF)
    return img & mask


def lsb_random(img: np.ndarray, intensity: float) -> np.ndarray:
    """Randomize the lowest 1-2 bits of every RGB channel."""
    n = 1 + int(round(intensity))
    mask = np.uint8((1 << n) - 1)
    rng = np.random.default_rng(0)
    noise = rng.integers(0, 1 << n, img.shape, dtype=np.uint8) & mask
    return (img & ~mask) | noise


def gauss_noise(img: np.ndarray, intensity: float) -> np.ndarray:
    """Add Gaussian noise, sigma in [0.5, 3.0]."""
    sigma = 0.5 + 2.5 * intensity
    rng = np.random.default_rng(0)
    return np.clip(
        img.astype(np.float32) + rng.normal(0, sigma, img.shape), 0, 255
    ).astype(np.uint8)


def median3(img: np.ndarray, intensity: float) -> np.ndarray:
    """3x3 median filter (intensity ignored, kept for interface uniformity)."""
    return cv2.medianBlur(img, 3)


def gauss_blur(img: np.ndarray, intensity: float) -> np.ndarray:
    """Gaussian blur, sigma in [0.5, 2.0]."""
    sigma = 0.5 + 1.5 * intensity
    return cv2.GaussianBlur(img, (0, 0), sigma)


# ---------------------------------------------------------------------------
# Phase 3 - geometric attacks
# ---------------------------------------------------------------------------

def resample(img: np.ndarray, intensity: float) -> np.ndarray:
    """Downscale by 0.5%-3% then upscale back with bicubic interpolation."""
    delta = 0.005 + 0.025 * intensity
    h, w = img.shape[:2]
    small = cv2.resize(
        img,
        (round(w * (1 - delta)), round(h * (1 - delta))),
        interpolation=cv2.INTER_CUBIC,
    )
    return cv2.resize(small, (w, h), interpolation=cv2.INTER_CUBIC)


def rotate_crop(img: np.ndarray, intensity: float) -> np.ndarray:
    """Rotate by 0.1-0.6 degrees, crop 1-2 px borders, resize back."""
    angle = 0.1 + 0.5 * intensity
    h, w = img.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    rotated = cv2.warpAffine(
        img, m, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE
    )
    b = 1 + int(round(intensity))
    cropped = rotated[b:-b, b:-b]
    return cv2.resize(cropped, (w, h), interpolation=cv2.INTER_CUBIC)


def elastic(img: np.ndarray, intensity: float) -> np.ndarray:
    """Sinusoidal displacement field, amplitude 0.3-1.0 px."""
    amp = 0.3 + 0.7 * intensity
    h, w = img.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    dx = amp * np.sin(2 * np.pi * xx / (w / 3) + 0.5)
    dy = amp * np.sin(2 * np.pi * yy / (h / 3) + 0.5)
    map_x = xx + dx
    map_y = yy + dy
    return cv2.remap(
        img, map_x, map_y, interpolation=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_REPLICATE,
    )


# ---------------------------------------------------------------------------
# Phase 4 - frequency attacks
# ---------------------------------------------------------------------------

def jpeg_recompress(img: np.ndarray, intensity: float) -> np.ndarray:
    """JPEG recompression, quality in [75, 95]."""
    quality = round(95 - 20 * intensity)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        return img
    return cv2.imdecode(buf, cv2.IMREAD_COLOR)


def _haar_dwt_threshold_luma(img: np.ndarray, intensity: float) -> np.ndarray:
    """Single-level Haar DWT on luma, soft-threshold detail subbands."""
    y = img.astype(np.float32) @ LUMA
    h, w = y.shape
    ph, pw = h + (h % 2), w + (w % 2)
    yp = np.pad(y, ((0, ph - h), (0, pw - w)), mode="edge")
    b = yp.reshape(ph // 2, 2, pw // 2, 2).transpose(0, 2, 1, 3)
    a, bb, c, d = b[..., 0, 0], b[..., 0, 1], b[..., 1, 0], b[..., 1, 1]
    s = (a + bb + c + d) / 2
    dx = (a + bb - c - d) / 2
    dy = (a - bb + c - d) / 2
    dd = (a - bb - c + d) / 2
    t = 2.0 + 8.0 * intensity  # threshold 2..10

    def soft(x: np.ndarray) -> np.ndarray:
        return np.sign(x) * np.maximum(np.abs(x) - t, 0)

    dx, dy, dd = soft(dx), soft(dy), soft(dd)
    a2 = (s + dx + dy + dd) / 2
    b2 = (s + dx - dy - dd) / 2
    c2 = (s - dx + dy - dd) / 2
    d2 = (s - dx - dy + dd) / 2
    rec = (
        np.stack([a2, b2, c2, d2], axis=-1)
        .reshape(ph // 2, pw // 2, 2, 2)
        .transpose(0, 2, 1, 3)
        .reshape(ph, pw)[:h, :w]
    )
    alpha = 0.5 + 0.5 * intensity
    delta = alpha * (rec - y)
    return np.clip(img.astype(np.float32) + delta[..., None], 0, 255).astype(np.uint8)


def dwt_threshold(img: np.ndarray, intensity: float) -> np.ndarray:
    """Haar DWT soft-thresholding on high-frequency subbands (luma)."""
    return _haar_dwt_threshold_luma(img, intensity)


def fft_lowpass(img: np.ndarray, intensity: float) -> np.ndarray:
    """Gaussian low-pass in the 2D FFT domain, sigma in [0.03, 0.15]."""
    sigma = 0.03 + 0.12 * intensity
    h, w = img.shape[:2]
    fy = np.fft.fftfreq(h)[:, None]
    fx = np.fft.fftfreq(w)[None, :]
    r2 = fx * fx + fy * fy
    mask = np.exp(-r2 / (2 * sigma * sigma)).astype(np.float32)
    out = np.empty_like(img, dtype=np.float32)
    for ch in range(3):
        f = fft2(img[..., ch].astype(np.float32))
        out[..., ch] = np.real(ifft2(f * mask))
    return np.clip(out, 0, 255).astype(np.uint8)


# Watermark carrier coefficients (must match locker.image_wm.Config.coeffs).
_WM_COEFFS = ((1, 4), (2, 3), (3, 2), (4, 1), (2, 2), (3, 3))


def dct_quantize(img: np.ndarray, intensity: float) -> np.ndarray:
    """Re-quantize the watermark's DCT coefficients with a coarser step.

    The watermark embeds by nudging 6 mid-frequency DCT coefficients per 8x8
    luma block to a lattice of spacing ``step=16``.  Quantizing those same
    coefficients to a wider lattice (``qstep`` in [24, 96]) destroys the
    embedded offsets while leaving the image visually almost unchanged,
    because the perturbation is confined to a handful of coefficients.
    """
    qstep = 24.0 + 72.0 * intensity  # 24..96
    y = img.astype(np.float32) @ LUMA
    h, w = y.shape[0] // 8 * 8, y.shape[1] // 8 * 8
    blocks = y[:h, :w].reshape(h // 8, 8, w // 8, 8).transpose(0, 2, 1, 3)
    d = dctn(blocks, axes=(2, 3), norm="ortho")
    rows = np.array([r for r, _ in _WM_COEFFS])
    cols = np.array([c for _, c in _WM_COEFFS])
    c = d[:, :, rows, cols]
    d[:, :, rows, cols] = qstep * np.round(c / qstep)
    rec = idctn(d, axes=(2, 3), norm="ortho").transpose(0, 2, 1, 3).reshape(h, w)
    delta = np.zeros_like(y)
    delta[:h, :w] = rec - y[:h, :w]
    return np.clip(img.astype(np.float32) + delta[..., None], 0, 255).astype(np.uint8)


# ---------------------------------------------------------------------------
# Pipeline runner
# ---------------------------------------------------------------------------

def run(
    img: np.ndarray,
    steps: list[Step],
    ssim_min: float = 0.95,
    max_retries: int = 3,
    reference: np.ndarray | None = None,
) -> PipelineResult:
    """Execute ``steps`` sequentially, validating SSIM after each one.

    If a step drops SSIM below ``ssim_min`` it is retried with reduced
    intensity (``intensity *= 0.6``) up to ``max_retries`` times.  Steps that
    still fail are skipped and reported as ``ok=False``.
    """
    ref = reference if reference is not None else img
    cur = img.copy()
    results: list[StepResult] = []
    ok = True
    for step in steps:
        intensity = step.intensity
        applied = False
        for _ in range(max_retries + 1):
            try:
                candidate = step.fn(cur, intensity)
                if candidate.shape != cur.shape:
                    candidate = cv2.resize(
                        candidate, (cur.shape[1], cur.shape[0])
                    )
                s = ssim(ref, candidate)
                p = psnr(ref, candidate)
                if s >= ssim_min or step.name == "sanitize":
                    cur = candidate
                    results.append(StepResult(step.name, intensity, s, p, True))
                    applied = True
                    break
            except Exception:
                pass
            intensity *= 0.6
        if not applied:
            results.append(
                StepResult(step.name, 0.0, ssim(ref, cur), psnr(ref, cur), False)
            )
            ok = False
    return PipelineResult(cur, ssim(ref, cur), psnr(ref, cur), results, ok)


# ---------------------------------------------------------------------------
# Threat profiles
# ---------------------------------------------------------------------------

def profiles() -> dict[str, list[Step]]:
    """Predefined attack sequences for different threat models."""
    return {
        "quick": [
            Step("sanitize", sanitize),
            Step("gauss_noise", gauss_noise, 0.4),
            Step("jpeg", jpeg_recompress, 0.5),  # Q~85
        ],
        "robust": [
            Step("sanitize", sanitize),
            Step("resample", resample, 0.6),
            Step("rotate", rotate_crop, 0.5),
            Step("dwt", dwt_threshold, 0.5),
            Step("jpeg", jpeg_recompress, 0.6),  # Q~83
        ],
        "extreme": [
            Step("sanitize", sanitize),
            Step("resample", resample, 0.8),
            Step("rotate", rotate_crop, 0.7),
            Step("elastic", elastic, 0.6),
            Step("dwt", dwt_threshold, 0.7),
            Step("fft_lowpass", fft_lowpass, 0.5),
            Step("jpeg", jpeg_recompress, 0.7),  # Q~81
        ],
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(
        prog="stegattack",
        description="Steganography-destruction pipeline with quality validation.",
    )
    p.add_argument("input", help="input image file")
    p.add_argument("output", help="output image file")
    p.add_argument(
        "--profile",
        choices=["quick", "robust", "extreme"],
        default="robust",
        help="attack profile (default: robust)",
    )
    p.add_argument(
        "--ssim-min",
        type=float,
        default=0.95,
        help="minimum acceptable SSIM (default: 0.95)",
    )
    p.add_argument(
        "--list",
        action="store_true",
        help="list available profiles and exit",
    )
    a = p.parse_args(argv)

    if a.list:
        for name, steps in profiles().items():
            print(f"{name}: " + " -> ".join(s.name for s in steps))
        return

    img = np.asarray(Image.open(a.input).convert("RGB"))
    result = run(img, profiles()[a.profile], ssim_min=a.ssim_min)
    Image.fromarray(result.image).save(a.output, quality=95)
    print(f"profile={a.profile} ssim={result.ssim:.4f} psnr={result.psnr:.2f} ok={result.ok}")
    for s in result.steps:
        status = "OK" if s.ok else "SKIP"
        print(
            f"  {s.name:<15} intensity={s.intensity:.2f} "
            f"ssim={s.ssim:.4f} psnr={s.psnr:.2f} [{status}]"
        )


if __name__ == "__main__":
    main()
