import functools
import io
import os
from dataclasses import dataclass
from typing import Callable

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps

from locker import image_wm as wm
from resilience import stegattack

Fn = Callable[[Image.Image], Image.Image]
THRESHOLDS = {"must": 0.95, "should": 0.80, "info": None}


@dataclass(frozen=True)
class Attack:
    id: str
    category: str
    tier: str
    fn: Fn


def chain(*fns: Fn) -> Fn:
    return lambda im: functools.reduce(lambda acc, f: f(acc), fns, im)


def _arr(fn):
    return lambda im: Image.fromarray(np.clip(fn(np.asarray(im, np.float32)), 0, 255).astype(np.uint8))


def jpeg(q: int, subsampling: int = 2) -> Fn:
    def f(im):
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=q, subsampling=subsampling)
        buf.seek(0)
        return Image.open(buf).convert("RGB")
    return f


def webp(q: int) -> Fn:
    def f(im):
        buf = io.BytesIO()
        im.save(buf, "WEBP", quality=q)
        buf.seek(0)
        return Image.open(buf).convert("RGB")
    return f


def fit(long_side: int) -> Fn:
    def f(im):
        s = long_side / max(im.size)
        return im if s >= 1 else im.resize((round(im.width * s), round(im.height * s)), Image.LANCZOS)
    return f


def fit_width(width: int) -> Fn:
    return lambda im: im if im.width <= width else im.resize((width, round(im.height * width / im.width)), Image.LANCZOS)


def crop_aspect(ratio: float) -> Fn:
    def f(im):
        w, h = im.size
        if w / h > ratio:
            nw = round(h * ratio)
            return im.crop(((w - nw) // 2, 0, (w - nw) // 2 + nw, h))
        nh = round(w / ratio)
        return im.crop((0, (h - nh) // 2, w, (h - nh) // 2 + nh))
    return f


def crop_frac(frac: float) -> Fn:
    def f(im):
        w, h = im.size
        dx, dy = int(w * frac), int(h * frac)
        return im.crop((dx // 3, dy // 3, w - dx + dx // 3, h - dy + dy // 3))
    return f


def rotate(deg: float, expand: bool = False) -> Fn:
    return lambda im: im.rotate(deg, resample=Image.BICUBIC, expand=expand)


def perspective(strength: float) -> Fn:
    def f(im):
        a = np.asarray(im)
        h, w = a.shape[:2]
        d = strength * min(w, h)
        src = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
        dst = np.float32([[d, 0], [w - d / 2, d / 2], [w, h], [0, h - d]])
        return Image.fromarray(cv2.warpPerspective(a, cv2.getPerspectiveTransform(src, dst), (w, h)))
    return f


def gamma(g: float) -> Fn:
    return lambda im: im.point([round(255 * (v / 255) ** g) for v in range(256)] * 3)


def hue_shift(deg: float) -> Fn:
    def f(im):
        hsv = cv2.cvtColor(np.asarray(im), cv2.COLOR_RGB2HSV)
        hsv[..., 0] = ((hsv[..., 0].astype(np.int16) + round(deg / 2)) % 180).astype(np.uint8)
        return Image.fromarray(cv2.cvtColor(hsv, cv2.COLOR_HSV2RGB))
    return f


def insta_like(im: Image.Image) -> Image.Image:
    a = (np.asarray(im, np.float32) / 255) ** 0.9
    a[..., 0] *= 1.06
    a[..., 2] *= 0.92
    a = (a - 0.5) * 1.1 + 0.5
    h, w = a.shape[:2]
    yy, xx = np.ogrid[:h, :w]
    r = np.sqrt(((xx - w / 2) / (w / 2)) ** 2 + ((yy - h / 2) / (h / 2)) ** 2)
    a *= (1 - 0.35 * np.clip(r - 0.5, 0, 1))[..., None]
    return Image.fromarray(np.clip(a * 255, 0, 255).astype(np.uint8))


def noise(sigma: float) -> Fn:
    rng = np.random.default_rng(0)
    return _arr(lambda a: a + rng.normal(0, sigma, a.shape))


def denoise(im: Image.Image) -> Image.Image:
    return Image.fromarray(cv2.fastNlMeansDenoisingColored(np.ascontiguousarray(np.asarray(im)), None, 5, 5, 7, 21))


def overlay(frac: float) -> Fn:
    def f(im):
        im = im.copy()
        w, h = im.size
        side = int((frac * w * h) ** 0.5)
        ImageDraw.Draw(im).rectangle((w - side - 20, h - side - 20, w - 20, h - 20), fill=(255, 40, 120))
        return im
    return f


def collage(im: Image.Image) -> Image.Image:
    half = im.resize((im.width // 2, im.height // 2), Image.LANCZOS)
    rng = np.random.default_rng(1)
    canvas = Image.fromarray(rng.integers(0, 255, (im.height, im.width, 3), dtype=np.uint8))
    canvas.paste(half, (0, 0))
    return jpeg(80)(canvas)


def phone_screenshot(im: Image.Image) -> Image.Image:
    shown = im.copy()
    shown.thumbnail((1170, 2532), Image.LANCZOS)
    screen = Image.new("RGB", (1170, 2532))
    screen.paste(shown, ((1170 - shown.width) // 2, (2532 - shown.height) // 2))
    return screen


def reupload_chain(n: int) -> Fn:
    rng = np.random.default_rng(2)
    steps = []
    for _ in range(n):
        steps += [jpeg(int(rng.integers(70, 90))),
                  lambda im: im.resize((int(im.width * 0.95), int(im.height * 0.95)), Image.LANCZOS)]
    return chain(*steps)


def rewatermark(im: Image.Image) -> Image.Image:
    return Image.fromarray(wm.embed(np.asarray(im), wm.new_token(), os.urandom(32)))


WHATSAPP_STD = chain(fit(1600), jpeg(75))

PLATFORM = [
    Attack("whatsapp_standard", "platform", "must", WHATSAPP_STD),
    Attack("whatsapp_hd", "platform", "must", chain(fit(4096), jpeg(80))),
    Attack("telegram_photo", "platform", "must", chain(fit(2560), jpeg(87))),
    Attack("instagram_feed_4x5", "platform", "must", chain(crop_aspect(4 / 5), fit_width(1080), jpeg(80))),
    Attack("instagram_story_9x16", "platform", "should", chain(crop_aspect(9 / 16), fit_width(1080), jpeg(75))),
    Attack("facebook", "platform", "must", chain(fit(2048), jpeg(85))),
    Attack("x_twitter", "platform", "must", chain(fit(4096), jpeg(85))),
    Attack("reddit_webp", "platform", "must", chain(fit(1920), webp(80))),
    Attack("discord_webp", "platform", "must", chain(fit(1600), webp(75))),
    Attack("phone_screenshot", "platform", "must", phone_screenshot),
    Attack("screenshot_then_whatsapp", "platform", "should", chain(phone_screenshot, WHATSAPP_STD)),
    Attack("reupload_chain_5", "platform", "should", reupload_chain(5)),
]

ATTACKER = [
    Attack("jpeg_50", "attacker", "must", jpeg(50)),
    Attack("jpeg_30", "attacker", "should", jpeg(30)),
    Attack("crop_10", "attacker", "must", crop_frac(0.10)),
    Attack("crop_25", "attacker", "should", crop_frac(0.25)),
    Attack("crop_40", "attacker", "info", crop_frac(0.40)),
    Attack("mirror", "attacker", "must", ImageOps.mirror),
    Attack("rotate_2", "attacker", "should", rotate(2)),
    Attack("rotate_5", "attacker", "should", rotate(5)),
    Attack("rotate_90", "attacker", "must", rotate(90, expand=True)),
    Attack("perspective_3pct", "attacker", "info", perspective(0.03)),
    Attack("brightness_1.15", "attacker", "should", lambda im: ImageEnhance.Brightness(im).enhance(1.15)),
    Attack("contrast_1.15", "attacker", "should", lambda im: ImageEnhance.Contrast(im).enhance(1.15)),
    Attack("saturation_1.3", "attacker", "must", lambda im: ImageEnhance.Color(im).enhance(1.3)),
    Attack("gamma_0.8", "attacker", "should", gamma(0.8)),
    Attack("hue_shift_15", "attacker", "must", hue_shift(15)),
    Attack("grayscale", "attacker", "must", lambda im: ImageOps.grayscale(im).convert("RGB")),
    Attack("autocontrast", "attacker", "should", lambda im: ImageOps.autocontrast(im, cutoff=1)),
    Attack("equalize", "attacker", "info", ImageOps.equalize),
    Attack("insta_like_filter", "attacker", "should", insta_like),
    Attack("blur_1", "attacker", "should", lambda im: im.filter(ImageFilter.GaussianBlur(1))),
    Attack("median_3", "attacker", "should", lambda im: im.filter(ImageFilter.MedianFilter(3))),
    Attack("sharpen", "attacker", "must", lambda im: im.filter(ImageFilter.UnsharpMask(2, 150, 3))),
    Attack("noise_s4", "attacker", "must", noise(4)),
    Attack("denoise_nlm", "attacker", "info", chain(fit(2048), denoise)),
    Attack("overlay_sticker_10", "attacker", "should", overlay(0.10)),
    Attack("collage_2x2", "attacker", "info", collage),
    Attack("crop_mirror_filter_jpeg", "attacker", "should",
           chain(crop_frac(0.1), ImageOps.mirror, insta_like, jpeg(75))),
]

ADVERSARIAL = [
    Attack("jpeg_15", "adversarial", "info", jpeg(15)),
    Attack("noise_s12", "adversarial", "info", noise(12)),
    Attack("blur_2.5", "adversarial", "info", lambda im: im.filter(ImageFilter.GaussianBlur(2.5))),
    Attack("downscale_640", "adversarial", "info", chain(fit(640), jpeg(80))),
    Attack("rewatermark_other_key", "adversarial", "info", rewatermark),
]


def _stegattack_fn(profile: str) -> Fn:
    def f(im: Image.Image) -> Image.Image:
        img = np.asarray(im)
        result = stegattack.run(img, stegattack.profiles()[profile], ssim_min=0.90)
        return Image.fromarray(result.image)
    return f


STEGATTACK = [
    Attack("steg_quick", "stegattack", "info", _stegattack_fn("quick")),
    Attack("steg_robust", "stegattack", "info", _stegattack_fn("robust")),
    Attack("steg_extreme", "stegattack", "info", _stegattack_fn("extreme")),
]

ATTACKS = PLATFORM + ATTACKER + ADVERSARIAL + STEGATTACK
