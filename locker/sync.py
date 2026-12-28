import cv2
import numpy as np

ANALYSIS_SIDE = 1024
MIN_SCALE = 0.3
MAX_CANON = 3000
MIN_Z = 8.0
MIN_LOCK = 6.0
SEARCH_SIDE = 512


def align(y: np.ndarray, kernels: np.ndarray, ref: np.ndarray, q: float,
          tries: int = 3) -> list[tuple[np.ndarray, np.ndarray]]:
    p = ref.shape[0] * 8
    s0 = min(1.0, ANALYSIS_SIDE / max(y.shape))
    a = y if s0 >= 1 else cv2.resize(y, (round(y.shape[1] * s0), round(y.shape[0] * s0)), interpolation=cv2.INTER_AREA)
    lat = lattice(highpass(a), p)
    refined = None if lat is None else _refine_lattice(a, lat, p, kernels, ref, q)
    lats = _scale_search(a, p, kernels, ref, q) if refined is None else [refined]
    found = []
    for lat in lats:
        canon, mask = _warp(a, lat / p)
        if canon is None:
            continue
        for t in range(8):
            img, m = _dihedral(canon, t), _dihedral(mask, t)
            score, pad = _locate(img, m, kernels, ref, q)
            found.append((score, img, m, pad))
    out = []
    for _, img, m, pad in sorted(found, key=lambda f: -f[0])[:tries]:
        out.append((np.pad(img, pad), np.pad(m, pad)))
    return out


def highpass(a: np.ndarray) -> np.ndarray:
    g = a - cv2.GaussianBlur(a, (0, 0), 4)
    return g / (np.sqrt(cv2.GaussianBlur(g * g, (0, 0), 8)) + 2)


def lattice(h: np.ndarray, p: int) -> np.ndarray | None:
    H, W = h.shape
    R = int(0.7 * min(H, W))
    if R < MIN_SCALE * p * 2:
        return None
    win = np.outer(np.hanning(H), np.hanning(W)).astype(np.float32)
    P = np.fft.fftshift(np.abs(np.fft.fft2((h - h.mean()) * win, s=(2 * H, 2 * W))) ** 2).astype(np.float32)
    Pw = np.fft.ifftshift(np.clip(P / (cv2.GaussianBlur(P, (0, 0), 8) + 1e-9) - 1, 0, None))
    acf = np.fft.fftshift(np.real(np.fft.ifft2(Pw)))[H - R:H + R + 1, W - R:W + R + 1]
    yy, xx = np.mgrid[-R:R + 1, -R:R + 1]
    r = np.hypot(yy, xx)
    valid = (r >= MIN_SCALE * p) & (r <= R - 3) & ((yy > 0) | ((yy == 0) & (xx > 0)))
    peaks = (acf == cv2.dilate(acf, np.ones((5, 5), np.uint8))) & valid
    ys, xs = np.nonzero(peaks)
    if ys.size < 2:
        return None
    z = acf / (acf[valid].std() + 1e-12)
    order = np.argsort(-z[ys, xs])[:40]
    vecs = np.stack([xs - R, ys - R], 1)[order].astype(np.float64)
    vals = z[ys, xs][order]
    if vals[0] < MIN_Z:
        return None
    v1 = vecs[0]
    hx, hy = np.round(v1 / 2).astype(int) + R
    if np.hypot(*v1) / 2 >= MIN_SCALE * p and z[hy - 1:hy + 2, hx - 1:hx + 2].max() > max(MIN_Z, 0.4 * vals[0]):
        v1 = v1 / 2
    n1 = np.hypot(*v1)
    a = _refine(acf, v1, R)
    b = np.array([-a[1], a[0]])
    for v, val in zip(vecs[1:], vals[1:]):
        n = np.hypot(*v)
        if val >= MIN_Z / 2 and abs(v @ v1) / (n * n1) < 0.3 and 0.7 < n / n1 < 1.4:
            b = _refine(acf, v, R)
            break
    if abs(a[0]) < abs(b[0]):
        a, b = b, a
    return np.stack([a * np.sign(a[0]), b * np.sign(b[1])], 1)


def _refine(acf: np.ndarray, v: np.ndarray, R: int) -> np.ndarray:
    for k in range(1, int((R - 3) / np.hypot(*v)) + 1):
        cx, cy = np.round(k * v).astype(int) + R
        win = acf[cy - 2:cy + 3, cx - 2:cx + 3]
        if win.shape != (5, 5):
            break
        dy, dx = np.unravel_index(np.argmax(win), win.shape)
        x, y = cx + dx - 2, cy + dy - 2
        if not (1 <= x < acf.shape[1] - 1 and 1 <= y < acf.shape[0] - 1):
            break
        v = np.array([x + _parabola(*acf[y, x - 1:x + 2]), y + _parabola(*acf[y - 1:y + 2, x])]) - R
        v = v / k
    return v


def _parabola(l: float, c: float, r: float) -> float:
    d = l - 2 * c + r
    return 0.0 if d >= 0 else 0.5 * (l - r) / d


def _scale_search(a: np.ndarray, p: int, kernels: np.ndarray, ref: np.ndarray,
                  q: float) -> list[np.ndarray]:
    def rot(deg: float) -> np.ndarray:
        r = np.deg2rad(deg)
        return np.array([[np.cos(r), -np.sin(r)], [np.sin(r), np.cos(r)]])

    def probe(A: np.ndarray, img: np.ndarray = a, ts: tuple[int, ...] = (0, 4)) -> tuple[float, int]:
        canon, mask = _warp(img, A)
        if canon is None:
            return -np.inf, 0
        return max((_locate(_dihedral(canon, t), _dihedral(mask, t), kernels, ref, q)[0], t) for t in ts)

    def refine(s: float, d: float, t: int, dd: float = 1.5) -> tuple[float, float]:
        best, bs, bd = probe(s * rot(d), ts=(t,))[0], s, d
        ds = 0.05
        for _ in range(3):
            for s_, d_ in ((bs * m, bd + e) for m in (1 - ds, 1, 1 + ds) for e in (-dd, 0, dd)):
                score = probe(s_ * rot(d_), ts=(t,))[0]
                if score > best:
                    best, bs, bd = score, s_, d_
            ds, dd = ds / 3, dd / 3
        return bs, bd

    sub = _center_crop(a, SEARCH_SIDE)
    cand = []
    best, bt = -np.inf, 0
    for s in np.geomspace(0.6, 1.6, 60):
        score, t = probe(s * np.eye(2), sub)
        if score > best:
            best, bs, bt = score, s, t
    if best >= MIN_LOCK:
        s, d = refine(bs, 0.0, bt, dd=0.0)
        cand.append(s * rot(d) * p)
        return cand
    best, bd, bt = -np.inf, 0.0, 0
    for d in np.arange(-7.5, 7.51, 0.25):
        score, t = probe(rot(d), sub)
        if score > best:
            best, bd, bt = score, d, t
    if best >= MIN_LOCK:
        for dd in (0.125, 0.0625):
            for d in (bd - dd, bd + dd):
                score = probe(rot(d), sub, (bt,))[0]
                if score > best:
                    best, bd = score, d
        cand.append(rot(bd) * p)
        return cand
    best, bs, bd, bt = -np.inf, 1.0, 0.0, 0
    for s in np.geomspace(0.85, 1.18, 8):
        for d in (-7, -5, -3, -1, 1, 3, 5, 7):
            score, t = probe(s * rot(d), sub)
            if score > best:
                best, bs, bd, bt = score, s, d, t
    if best >= MIN_LOCK:
        s, d = refine(bs, bd, bt)
        cand.append(s * rot(d) * p)
    return cand


def _center_crop(a: np.ndarray, side: int) -> np.ndarray:
    h, w = a.shape
    ch, cw = min(h, side), min(w, side)
    y0, x0 = (h - ch) // 2, (w - cw) // 2
    return a[y0:y0 + ch, x0:x0 + cw]


def _refine_lattice(a: np.ndarray, lat: np.ndarray, p: int, kernels: np.ndarray,
                    ref: np.ndarray, q: float) -> np.ndarray | None:
    A0 = lat / p
    canon, mask = _warp(a, A0)
    if canon is None:
        return lat
    scores = [_locate(_dihedral(canon, t), _dihedral(mask, t), kernels, ref, q)[0] for t in range(8)]
    t0 = int(np.argmax(scores))
    if scores[t0] < MIN_LOCK:
        return None
    best, best_A = -np.inf, A0
    for k in range(-3, 4):
        for j in range(-3, 4):
            r = np.deg2rad(0.1 * j)
            P = (1 + 0.002 * k) * np.array([[np.cos(r), -np.sin(r)], [np.sin(r), np.cos(r)]])
            c2, m2 = _warp(a, A0 @ P)
            if c2 is None:
                continue
            score = _locate(_dihedral(c2, t0), _dihedral(m2, t0), kernels, ref, q)[0]
            if score > best:
                best, best_A = score, A0 @ P
    return best_A * p


def _warp(a: np.ndarray, A: np.ndarray) -> tuple[np.ndarray | None, np.ndarray | None]:
    H, W = a.shape
    if abs(np.linalg.det(A)) < 1e-6:
        return None, None
    u = np.linalg.inv(A) @ np.array([[0, W, 0, W], [0, 0, H, H]], np.float64)
    u0 = u.min(1)
    wc, hc = np.ceil(u.max(1) - u0).astype(int)
    if max(wc, hc) > MAX_CANON or min(wc, hc) < 64:
        return None, None
    M = np.hstack([A, (A @ u0)[:, None]])
    flags = cv2.WARP_INVERSE_MAP
    canon = cv2.warpAffine(a, M, (wc, hc), flags=cv2.INTER_LINEAR | flags, borderMode=cv2.BORDER_REPLICATE)
    mask = cv2.warpAffine(np.ones_like(a), M, (wc, hc), flags=cv2.INTER_NEAREST | flags,
                          borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    return canon, cv2.erode(mask, np.ones((5, 5), np.uint8))


def _locate(img: np.ndarray, mask: np.ndarray, kernels: np.ndarray, ref: np.ndarray,
            q: float) -> tuple[float, tuple[tuple[int, int], tuple[int, int]]]:
    T = ref.shape[0]
    box = np.full((8, 8), 1 / 64, np.float32)
    valid = cv2.filter2D(mask, -1, box, anchor=(0, 0), borderType=cv2.BORDER_CONSTANT) > 0.999
    v = valid.astype(np.float32)
    phase = np.empty(img.shape + (len(kernels),), np.complex64)
    for i, k in enumerate(kernels):
        ang = np.float32(2 * np.pi / q) * cv2.filter2D(img.astype(np.float32), -1, k, anchor=(0, 0),
                                                        borderType=cv2.BORDER_CONSTANT)
        phase[..., i].real, phase[..., i].imag = cv2.polarToCart(v, ang)
    Fd = np.fft.fft2(ref, axes=(0, 1))
    best = (-np.inf, 0, 0)
    for py in range(8):
        for px in range(8):
            E = _fold(phase[py::8, px::8], T)
            s = np.real(np.fft.ifft2(Fd * np.conj(np.fft.fft2(E, axes=(0, 1))), axes=(0, 1))).sum(-1)
            a, b = np.unravel_index(np.argmax(s), s.shape)
            score = s[a, b] / (s.std() + 1e-9)
            if score > best[0]:
                best = (score, py + 8 * (-a % T), px + 8 * (-b % T))
    score, oy, ox = best
    return float(score), ((-oy % (8 * T), 0), (-ox % (8 * T), 0))


def _fold(x: np.ndarray, T: int) -> np.ndarray:
    x = np.pad(x, ((0, -x.shape[0] % T), (0, -x.shape[1] % T), (0, 0)))
    return x.reshape(x.shape[0] // T, T, x.shape[1] // T, T, -1).sum(axis=(0, 2))


def _dihedral(x: np.ndarray, t: int) -> np.ndarray:
    x = np.rot90(x, t % 4)
    return np.ascontiguousarray(x[:, ::-1] if t >= 4 else x)
