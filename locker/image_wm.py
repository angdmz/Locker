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

from locker import sync

TOKEN_LEN = 8
TAG_LEN = 4
HDR_LEN = 2
HDR_NSYM = 4
HDR_BITS = (HDR_LEN + HDR_NSYM) * 8
HEADER_FRACTION = 0.1
PILOT_FRACTION = 0.1
RS_CHUNK = 255
MAX_MESSAGE = 0xFFFF
LUMA = np.array([0.299, 0.587, 0.114], dtype=np.float32)


@dataclass(frozen=True)
class Config:
    step: float = 16.0
    work_long_side: int = 1024
    min_repeat: int = 20
    coeffs: tuple[tuple[int, int], ...] = ((1, 4), (2, 3), (3, 2), (4, 1), (2, 2), (3, 3))
    tile: int = 24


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
    if n_hdr < HDR_BITS * cfg.min_repeat or not _fits(0, n_msg, cfg):
        return -1
    lo, hi = 0, MAX_MESSAGE
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if _fits(mid, n_msg, cfg):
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
    valid = None
    if mask is not None:
        valid = _valid_blocks(cv2.resize(mask.astype(np.float32), (ws, hs), interpolation=cv2.INTER_AREA))
    return _extract_y(cv2.resize(y, (ws, hs), interpolation=cv2.INTER_AREA), key, cfg, valid)


def _extract_y(y: np.ndarray, key: bytes, cfg: Config, valid: np.ndarray | None = None) -> ExtractResult:
    blocks, _, _ = _blocks(y)
    d = dctn(blocks, axes=(2, 3), norm="ortho")
    rows, cols = _coeff_index(cfg)
    c = d[:, :, rows, cols].reshape(-1)
    hdr_bit, msg_rank, dither, _ = _layout(key, cfg)
    tidx = _tile_index(d.shape[0], d.shape[1], cfg)
    weights = np.ones(c.size, dtype=np.float32)
    if valid is not None:
        weights = np.repeat(valid.reshape(-1), len(cfg.coeffs)).astype(np.float32)
    dt = dither[tidx]
    soft = (_qdist(c, dt + cfg.step / 2, cfg.step) - _qdist(c, dt, cfg.step)) * weights
    hb = hdr_bit[tidx]
    hs = hb >= 0
    if weights[hs].sum() < HDR_BITS * cfg.min_repeat:
        return _FAIL
    hdr_votes = np.bincount(hb[hs], weights=soft[hs], minlength=HDR_BITS)
    try:
        length = int.from_bytes(bytes(RSCodec(HDR_NSYM).decode(_votes_to_bytes(hdr_votes))[0]), "big")
    except ReedSolomonError:
        return _FAIL
    n_bits = _payload_bits(length)
    mr = msg_rank[tidx]
    ms = mr >= 0
    if n_bits > _tile_counts(cfg)[1] or weights[ms].sum() < n_bits * cfg.min_repeat:
        return _FAIL
    idx = mr[ms] % n_bits
    votes = np.bincount(idx, weights=soft[ms], minlength=n_bits)
    counts = np.maximum(np.bincount(idx, weights=weights[ms], minlength=n_bits), 1)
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
    y = rgb.astype(np.float32) @ LUMA
    _, _, dither, pilot = _layout(key, cfg)
    ref = np.where(pilot, np.exp(2j * np.pi * dither / cfg.step), 0).reshape(cfg.tile, cfg.tile, len(cfg.coeffs))
    for canon, mask in sync.align(y, _dct_kernels(cfg), ref, cfg.step):
        r = _extract_y(canon, key, cfg, _valid_blocks(mask))
        if r.valid:
            return r
        if r.confidence > best.confidence:
            best = r
    return best


def _valid_blocks(mask: np.ndarray) -> np.ndarray:
    mb, _, _ = _blocks(mask)
    return mb.min(axis=(2, 3)) > 0.99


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
    return n_hdr, n_slots - n_hdr - int(n_slots * PILOT_FRACTION)


def _fits(message_len: int, n_msg: int, cfg: Config) -> bool:
    bits = _payload_bits(message_len)
    return bits * cfg.min_repeat <= n_msg and bits <= _tile_counts(cfg)[1]


def _tile_counts(cfg: Config) -> tuple[int, int]:
    n = cfg.tile * cfg.tile * len(cfg.coeffs)
    n_hdr = int(n * HEADER_FRACTION)
    return n_hdr, n - n_hdr - int(n * PILOT_FRACTION)


def _tile_index(n_rows: int, n_cols: int, cfg: Config) -> np.ndarray:
    t, k = cfg.tile, len(cfg.coeffs)
    r, c = np.arange(n_rows) % t, np.arange(n_cols) % t
    return ((r[:, None, None] * t + c[None, :, None]) * k + np.arange(k)[None, None, :]).reshape(-1)


def _layout(key: bytes, cfg: Config) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    seed = int.from_bytes(hmac.new(key, b"layout", hashlib.sha256).digest()[:8], "big")
    rng = np.random.default_rng(seed)
    n = cfg.tile * cfg.tile * len(cfg.coeffs)
    perm = rng.permutation(n)
    dither = rng.uniform(0, cfg.step, n)
    dither = np.where(dither < cfg.step / 2, cfg.step / 4, 3 * cfg.step / 4).astype(np.float32)
    n_pilot = int(n * PILOT_FRACTION)
    n_hdr, n_msg = _tile_counts(cfg)
    pilot = np.zeros(n, dtype=bool)
    pilot[perm[:n_pilot]] = True
    hdr_bit = np.full(n, -1)
    hdr_bit[perm[n_pilot:n_pilot + n_hdr]] = np.arange(n_hdr) % HDR_BITS
    msg_rank = np.full(n, -1)
    msg_rank[perm[n_pilot + n_hdr:]] = np.arange(n_msg)
    return hdr_bit, msg_rank, dither, pilot


def _dct_kernels(cfg: Config) -> np.ndarray:
    x = np.arange(8)
    basis = np.cos(np.pi * (2 * x[None, :] + 1) * x[:, None] / 16) * np.sqrt(2 / 8)
    basis[0] /= np.sqrt(2)
    return np.stack([np.outer(basis[u], basis[v]) for u, v in cfg.coeffs]).astype(np.float32)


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
    hdr_bit, msg_rank, dither, _ = _layout(key, cfg)
    hdr_bits, msg_bits = _encode_message(key, message)
    n_hdr = int(c.size * HEADER_FRACTION)
    if n_hdr < HDR_BITS * cfg.min_repeat or not _fits(len(message), c.size - n_hdr - int(c.size * PILOT_FRACTION), cfg):
        raise ValueError(f"message of {len(message)} bytes does not fit with min_repeat={cfg.min_repeat}")
    tile_bits = np.zeros(hdr_bit.size, dtype=np.float32)
    tile_bits[hdr_bit >= 0] = hdr_bits[hdr_bit[hdr_bit >= 0]]
    tile_bits[msg_rank >= 0] = msg_bits[msg_rank[msg_rank >= 0] % msg_bits.size]
    tidx = _tile_index(d.shape[0], d.shape[1], cfg)
    offset = dither[tidx] + tile_bits[tidx] * (cfg.step / 2)
    d[:, :, rows, cols] = (cfg.step * np.round((c - offset) / cfg.step) + offset).reshape(d.shape[0], d.shape[1], -1)
    delta = np.zeros_like(y)
    delta[:h, :w] = _unblocks(idctn(d, axes=(2, 3), norm="ortho") - blocks, h, w)
    return delta


def _blocks(y: np.ndarray) -> tuple[np.ndarray, int, int]:
    h, w = y.shape[0] // 8 * 8, y.shape[1] // 8 * 8
    return y[:h, :w].reshape(h // 8, 8, w // 8, 8).transpose(0, 2, 1, 3), h, w


def _unblocks(b: np.ndarray, h: int, w: int) -> np.ndarray:
    return b.transpose(0, 2, 1, 3).reshape(h, w)
