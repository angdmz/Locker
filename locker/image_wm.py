import hashlib
import hmac
import io
import os
import secrets
import sys
from dataclasses import dataclass

import cv2
import numpy as np
from PIL import Image, ImageOps
from reedsolo import ReedSolomonError, RSCodec
from scipy.fft import dctn, idctn

TOKEN_LEN = 8
TAG_LEN = 4
HDR_LEN = 2
HDR_NSYM = 4
HDR_BITS = (HDR_LEN + HDR_NSYM) * 8
HEADER_FRACTION = 0.1
RS_CHUNK = 255
MAX_MESSAGE = 0xFFFF
LUMA = np.array([0.299, 0.587, 0.114], dtype=np.float32)


@dataclass(frozen=True)
class Config:
    step: float = 16.0
    work_long_side: int = 1024
    min_repeat: int = 20
    coeffs: tuple[tuple[int, int], ...] = ((1, 4), (2, 3), (3, 2), (4, 1), (2, 2), (3, 3))


@dataclass(frozen=True)
class ExtractResult:
    message: bytes | None
    valid: bool
    confidence: float
    ecc_used: float


_FAIL = ExtractResult(None, False, 0.0, 1.0)


def new_token() -> bytes:
    return secrets.token_bytes(TOKEN_LEN)


def capacity(height: int, width: int, cfg: Config = Config()) -> int:
    n_hdr, n_msg = _slot_counts(height, width, cfg)
    if n_hdr < HDR_BITS * cfg.min_repeat or _payload_bits(0) * cfg.min_repeat > n_msg:
        return -1
    lo, hi = 0, MAX_MESSAGE
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if _payload_bits(mid) * cfg.min_repeat <= n_msg:
            lo = mid
        else:
            hi = mid - 1
    return lo


def repetition(height: int, width: int, message_len: int, cfg: Config = Config()) -> float:
    return _slot_counts(height, width, cfg)[1] / _payload_bits(message_len)


def embed(rgb: np.ndarray, message: bytes, key: bytes, cfg: Config = Config()) -> np.ndarray:
    if len(message) > MAX_MESSAGE:
        raise ValueError(f"message too large (max {MAX_MESSAGE} bytes)")
    rgb_f = rgb.astype(np.float32)
    y = rgb_f @ LUMA
    hs, ws = _work_size(y.shape[0], y.shape[1], cfg)
    y_small = cv2.resize(y, (ws, hs), interpolation=cv2.INTER_AREA)
    delta = cv2.resize(_embed_y(y_small, message, key, cfg), (y.shape[1], y.shape[0]), interpolation=cv2.INTER_CUBIC)
    return np.clip(np.round(rgb_f + delta[..., None]), 0, 255).astype(np.uint8)


def extract(rgb: np.ndarray, key: bytes, cfg: Config = Config(), mask: np.ndarray | None = None) -> ExtractResult:
    y = rgb.astype(np.float32) @ LUMA
    hs, ws = _work_size(y.shape[0], y.shape[1], cfg)
    blocks, _, _ = _blocks(cv2.resize(y, (ws, hs), interpolation=cv2.INTER_AREA))
    d = dctn(blocks, axes=(2, 3), norm="ortho")
    rows, cols = _coeff_index(cfg)
    c = d[:, :, rows, cols].reshape(-1)
    hdr_slots, msg_slots, dither = _layout(key, c.size, cfg.step)
    if hdr_slots.size < HDR_BITS * cfg.min_repeat:
        return _FAIL
    weights = np.ones(c.size, dtype=np.float32)
    if mask is not None:
        mb, _, _ = _blocks(cv2.resize(mask.astype(np.float32), (ws, hs), interpolation=cv2.INTER_AREA))
        valid = mb.min(axis=(2, 3)) > 0.99
        weights = np.repeat(valid[..., None], len(cfg.coeffs), axis=2).reshape(-1).astype(np.float32)
    soft = (_qdist(c, dither + cfg.step / 2, cfg.step) - _qdist(c, dither, cfg.step)) * weights
    hdr_votes = np.bincount(np.arange(hdr_slots.size) % HDR_BITS, weights=soft[hdr_slots], minlength=HDR_BITS)
    try:
        length = int.from_bytes(bytes(RSCodec(HDR_NSYM).decode(_votes_to_bytes(hdr_votes))[0]), "big")
    except ReedSolomonError:
        return _FAIL
    n_bits = _payload_bits(length)
    if msg_slots.size < n_bits * cfg.min_repeat:
        return _FAIL
    idx = np.arange(msg_slots.size) % n_bits
    votes = np.bincount(idx, weights=soft[msg_slots], minlength=n_bits)
    counts = np.maximum(np.bincount(idx, weights=weights[msg_slots], minlength=n_bits), 1)
    confidence = float(np.mean(np.abs(votes) / counts) / (cfg.step / 2))
    received = _votes_to_bytes(votes)
    n = length + TAG_LEN
    nsym = _nsym(n)
    codec = RSCodec(nsym, nsize=RS_CHUNK)
    try:
        data = bytes(codec.decode(received)[0])
    except ReedSolomonError:
        return ExtractResult(None, False, confidence, 1.0)
    corrected = sum(a != b for a, b in zip(codec.encode(data), received))
    ecc_used = corrected / (((len(received) - n) // nsym) * (nsym // 2))
    message, tag = data[:length], data[length:]
    if not hmac.compare_digest(tag, _tag(key, message)):
        return ExtractResult(None, False, confidence, ecc_used)
    return ExtractResult(message, True, confidence, ecc_used)


def extract_blind(rgb: np.ndarray, key: bytes, cfg: Config = Config()) -> ExtractResult:
    best = _FAIL
    for base in _candidates(rgb):
        for k in range(4):
            for flip in (False, True):
                img = np.rot90(base, k)
                r = extract(img[:, ::-1] if flip else img, key, cfg)
                if r.valid:
                    return r
                if r.confidence > best.confidence:
                    best = r
    return best


def _candidates(rgb: np.ndarray) -> list[np.ndarray]:
    trimmed = _trim_borders(rgb)
    return [rgb] if trimmed is None else [rgb, trimmed]


def _trim_borders(rgb: np.ndarray, tol: int = 12) -> np.ndarray | None:
    g = rgb.astype(np.int16)
    content = np.abs(g - g[0, 0]).max(axis=2) > tol
    rows, cols = np.flatnonzero(content.any(axis=1)), np.flatnonzero(content.any(axis=0))
    if rows.size == 0:
        return None
    t = rgb[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]
    return None if t.shape == rgb.shape or min(t.shape[:2]) < 64 else t


def load(src) -> np.ndarray:
    with Image.open(src) as im:
        return np.asarray(ImageOps.exif_transpose(im).convert("RGB"))


def encode(rgb: np.ndarray, fmt: str = "JPEG", quality: int = 95) -> bytes:
    buf = io.BytesIO()
    opts = {"quality": quality, "subsampling": 0} if fmt.upper() == "JPEG" else {}
    Image.fromarray(rgb).save(buf, format=fmt, **opts)
    return buf.getvalue()


def protect(data: bytes, key: bytes, message: bytes, fmt: str = "JPEG",
            quality: int = 95, cfg: Config = Config()) -> bytes:
    return encode(embed(load(io.BytesIO(data)), message, key, cfg), fmt, quality)


def verify(data: bytes, key: bytes, cfg: Config = Config()) -> ExtractResult:
    return extract_blind(load(io.BytesIO(data)), key, cfg)


def key_from_env() -> bytes:
    k = os.environ.get("LOCKER_KEY")
    if not k:
        sys.exit("LOCKER_KEY (hex) env var required")
    return bytes.fromhex(k)


def _tag(key: bytes, message: bytes) -> bytes:
    return hmac.new(key, b"msg" + message, hashlib.sha256).digest()[:TAG_LEN]


def _nsym(n: int) -> int:
    return min(64, max(8, n // 2))


def _payload_bits(message_len: int) -> int:
    n = message_len + TAG_LEN
    nsym = _nsym(n)
    chunks = -(-n // (RS_CHUNK - nsym))
    return (n + chunks * nsym) * 8


def _encode_message(key: bytes, message: bytes) -> tuple[np.ndarray, np.ndarray]:
    data = message + _tag(key, message)
    body = RSCodec(_nsym(len(data)), nsize=RS_CHUNK).encode(data)
    hdr = RSCodec(HDR_NSYM).encode(len(message).to_bytes(HDR_LEN, "big"))
    return (np.unpackbits(np.frombuffer(bytes(hdr), dtype=np.uint8)),
            np.unpackbits(np.frombuffer(bytes(body), dtype=np.uint8)))


def _votes_to_bytes(votes: np.ndarray) -> bytes:
    return bytes(np.packbits((votes < 0).astype(np.uint8)))


def _slot_counts(height: int, width: int, cfg: Config) -> tuple[int, int]:
    hs, ws = _work_size(height, width, cfg)
    n_slots = (hs // 8) * (ws // 8) * len(cfg.coeffs)
    n_hdr = int(n_slots * HEADER_FRACTION)
    return n_hdr, n_slots - n_hdr


def _layout(key: bytes, n_slots: int, step: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    seed = int.from_bytes(hmac.new(key, b"layout", hashlib.sha256).digest()[:8], "big")
    rng = np.random.default_rng(seed)
    perm = rng.permutation(n_slots)
    dither = rng.uniform(0, step, n_slots).astype(np.float32)
    n_hdr = int(n_slots * HEADER_FRACTION)
    return perm[:n_hdr], perm[n_hdr:], dither


def _qdist(c: np.ndarray, offset: np.ndarray, step: float) -> np.ndarray:
    return np.abs(c - (step * np.round((c - offset) / step) + offset))


def _coeff_index(cfg: Config) -> tuple[np.ndarray, np.ndarray]:
    return np.array([r for r, _ in cfg.coeffs]), np.array([c for _, c in cfg.coeffs])


def _work_size(h: int, w: int, cfg: Config) -> tuple[int, int]:
    s = min(1.0, cfg.work_long_side / max(h, w))
    return max(8, round(h * s)), max(8, round(w * s))


def _embed_y(y: np.ndarray, message: bytes, key: bytes, cfg: Config) -> np.ndarray:
    blocks, h, w = _blocks(y)
    d = dctn(blocks, axes=(2, 3), norm="ortho")
    rows, cols = _coeff_index(cfg)
    c = d[:, :, rows, cols].reshape(-1)
    hdr_slots, msg_slots, dither = _layout(key, c.size, cfg.step)
    hdr_bits, msg_bits = _encode_message(key, message)
    if hdr_slots.size < HDR_BITS * cfg.min_repeat or msg_slots.size < msg_bits.size * cfg.min_repeat:
        raise ValueError(f"message of {len(message)} bytes does not fit with min_repeat={cfg.min_repeat}")
    bits = np.empty(c.size, dtype=np.float32)
    bits[hdr_slots] = hdr_bits[np.arange(hdr_slots.size) % HDR_BITS]
    bits[msg_slots] = msg_bits[np.arange(msg_slots.size) % msg_bits.size]
    offset = dither + bits * (cfg.step / 2)
    d[:, :, rows, cols] = (cfg.step * np.round((c - offset) / cfg.step) + offset).reshape(d.shape[0], d.shape[1], -1)
    delta = np.zeros_like(y)
    delta[:h, :w] = _unblocks(idctn(d, axes=(2, 3), norm="ortho") - blocks, h, w)
    return delta


def _blocks(y: np.ndarray) -> tuple[np.ndarray, int, int]:
    h, w = y.shape[0] // 8 * 8, y.shape[1] // 8 * 8
    return y[:h, :w].reshape(h // 8, 8, w // 8, 8).transpose(0, 2, 1, 3), h, w


def _unblocks(b: np.ndarray, h: int, w: int) -> np.ndarray:
    return b.transpose(0, 2, 1, 3).reshape(h, w)
