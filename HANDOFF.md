# HANDOFF: trabajo pendiente

La técnica, el modelo de amenaza, la estrategia de resistencia y los resultados están en
`README.md`. Este documento contiene **solo lo que falta hacer**, cómo hacerlo y la bitácora.

Antes de tocar código, releé las reglas de `README.md` §6 (cero acusaciones falsas,
PSNR ≥ 42 dB, no tocar `THRESHOLDS`, `test_stegattack.py` completo, un cambio por vez).

---

## 1. Prioridades (en orden)

| # | Tarea | Por qué | Sección |
|---|---|---|---|
| 1 | ~~Sincronización geométrica: `instagram_feed_4x5` (67 %), `crop_10` (87 %) en `must`; `rotate_2`, `rotate_5`, `crop_mirror_filter_jpeg` en `should`~~ | **Hecho 2026-12-28**: suite completa 52 passed / 1 skipped, ningún fallo contra umbral (`reports/resilience_2026-12-28_1310.md`). Mejoras opcionales en §2 (tiempo del barrido de ángulo, ideas pendientes de 2.1/2.2) | §2 |
| 2 | ~~Regenerar la suite completa con el código actual, incluidos `steg_*` en la misma corrida~~ | Hecho 2026-12-28: `reports/resilience_2026-12-28.md` | §3 |
| 3 | Deuda de evaluación: ~~capacidad~~, ~~falsos positivos con sync~~ (hechos 2026-12-28); **falta plataformas reales** (requiere subir/descargar a mano) | Amenazas a la validez (`README.md` §9) | §3 |
| 4 | Implementar la estrategia de resistencia (niveles A–F, H) | `README.md` §7 | §4 |
| 5 | Registro de ventas + verificación forense | Sin esto, un transplante lleva a una atribución incorrecta | §4, paso 5 |
| 6 | Nivel G (IA), opcional | Solo reporte | §4, paso 4 |

---

## 2. Sincronización geométrica (crop / rotación / Instagram)

Corré el diagnóstico y mirá qué símbolo domina en los ataques que fallan:

```powershell
docker run --rm -v "${PWD}:/app" -w /app locker-poc python -m tools.sweep --blind --attacks none,crop_10,rotate_5,instagram_feed_4x5,screenshot_then_whatsapp --n 12
```

| Síntoma | Causa probable | Qué probar |
|---|---|---|
| Muchos `-` | La ACF no detecta la retícula | 2.1 |
| Muchos `0` | Retícula bien, pero alineación imprecisa o señal débil | 2.2 |
| `0` aumentó tras un cambio en pilotos | Los pilotos no alinean bien | 2.3 |
| Falla `none` | Bug, no un tema de parámetros | Revertí el último cambio |
| Baja el PSNR de 42 | `step` muy alto | Volvé a `step=16` |
| `extract max` > 15 s | Demasiados intentos | Bajá `tries` en `align` |

Causa raíz conocida de los `-`: la señal periódica que ve la ACF sale de las **zonas planas**.
En fotos muy texturadas el z-score del pico es de 2–5. Las fotos de 1170×2080 (ancho × alto,
verticales; son las primeras 12 del corpus) son las que más fallan.

Estado medido (2026-12-28, `--blind --n 12`, tokens fijos): none, crop_10, rotate_2, rotate_5,
instagram y screenshot_then_whatsapp **12/12**; `extract max` 11.8 s. Suite completa (45 fotos):
instagram 96 %, crop_10 98 %, rotate_2/5 98 %, sin acusaciones falsas. `crop_mirror_filter_jpeg`
56 → 91 % (45 fotos, `-k`), ver 2.4. `extract max` 13.5 s.

`sweep` ya usa tokens fijos por foto: dos corridas con el mismo código dan el mismo resultado.

**Ojo con el símbolo `0`**: `sweep` solo mira si `lattice()` devuelve algo, no si es la retícula
correcta. En instagram, `lattice()` devolvía retículas espurias (z > `MIN_Z`, período 110–210 px
en vez de 273). Antes de tocar parámetros, usá un **oráculo**: deshacé la geometría conocida del
ataque, llamá a `extract(..., mask)` y compará con `extract_blind`. Si el oráculo pasa, el problema
es de sync y no de señal.

### 2.1 Retícula no detectada (`-`)
Medí con `--blind --attacks crop_10,rotate_5,instagram_feed_4x5 --n 12`.

| Idea | Estado |
|---|---|
| `MIN_Z` 12 → 8 | Aplicado (valor actual 8). Bajarlo más es seguro contra acusaciones falsas (el MAC filtra) pero hace más lento `extract_blind` |
| `tile=24` (período 192 px) | Aplicado |
| Búsqueda de escala por fuerza bruta cuando `lattice()` devuelve `None` | Aplicado (`_scale_search`) |
| En `lattice()`, factor de rango `0.7` → `0.8` | **Pendiente**. Solo ayuda con imágenes chicas o angostas |
| En `lattice()`, sigma del blanqueo `GaussianBlur(P, (0, 0), 8)`: 4 y 12 | **Pendiente** |
| En `highpass()`, sigma `4` del blur: 2 y 6 | **Pendiente** |

### 2.2 Retícula detectada pero decodificación fallida (`0`)

| Idea | Estado |
|---|---|
| `tries` 2 → 3 | Aplicado (valor actual 3); probar 4 |
| Refinamiento fino de escala/ángulo tras `lattice()` | Aplicado (`_refine_lattice`, ±0.6 % / ±0.3°) |
| En `_warp`, erosión de la máscara `np.ones((5, 5))` → `(9, 9)` | **Pendiente** |
| `step` 16 → 17 → 18 | **Pendiente**. Medí el PSNR cada vez (~−0.5 dB por +1) |
| Tokens fijos por foto en `tools/sweep.py` (derivados del índice) | Aplicado |
| Traslación subpíxel en `_locate` (parábola sobre los scores de las fases `px±1` y `py±1`) + re-warp con `INTER_CUBIC` en `_warp` | Probado y descartado (ver 2.5) |
| Si `_refine_lattice` rechaza la retícula de `lattice()`, caer a `_scale_search` | Aplicado: instagram 9 → 12/12 |
| Segundo nivel en `_refine_lattice` (±0.1 % / ±0.05°) | **Pendiente**. Hoy el paso es de 0.2 % / 0.1° y QIM necesita un corrimiento de < 0.5 px |

### 2.3 Los pilotos no alinean bien
1. `PILOT_FRACTION`: 0.1 → 0.2. Le saca capacidad al mensaje: corré los tests rápidos.
2. Alternativa: en `_locate` usá `q = step` también para slots de header/mensaje, con `|suma|`
   por grupo de bit. No es FFT-friendly: solo si 2.3.1 falla.

### 2.3b Rotación en el respaldo (fotos 5, 6, 9)
**Resuelto.** Medido: la cuenca de captura de `_locate` es **< 0.5° y < 0.5 % de escala**, tanto
en 256 como en 512 px (fuera de eso el score cae a ~4, el piso de ruido). La grilla gruesa
(pasos de 2° y ~4 %, sin 1.0 exacto) nunca cae dentro, y una grilla de 1° tampoco alcanzaría.
Se agregó a `_scale_search` un barrido solo de ángulo a escala 1 (−7.5° a 7.5°, paso 0.25°, más
dos refinamientos de 0.125° y 0.0625°). Si traba, se saltea la grilla gruesa. rotate_2/5 9 → 12/12.

### 2.4 Ataques específicos
- `screenshot_then_whatsapp`: escala ~0.82 + JPEG. Suele ser señal débil, no sync: probá `step`.
- `crop_mirror_filter_jpeg` (56 %, `should`, umbral 80 %): `crop_frac(0.1)` + espejo + `insta_like`
  + JPEG 75. `crop_10` (98 %), `mirror` (100 %) e `insta_like_filter` (100 %) pasan por separado:
  es la combinación. **Resuelto (91 %)**: el oráculo pasa en 12/12 (conf 0.52–0.68), así que era
  sync. Con JPEG 75 + `insta_like`, `lattice()` devuelve `None` y se cae a `_scale_search`, cuyo
  `probe` solo evaluaba `t=0`: con espejo hace falta `t=4`. Ahora `probe` toma el máximo de
  `t ∈ {0, 4}` (espejo horizontal; el vertical no queda cubierto en el respaldo).
  Eso subió `extract max` a 16.2 s. Se resolvió reutilizando el `t` ganador de la búsqueda
  gruesa en `refine` y en los refinamientos de ángulo: 13.5 s. El barrido de ángulo sigue en
  254 llamadas a `_locate` (rotate_2/5 en el respaldo, ~13 s): es el próximo cuello de botella.
- Tier `info` (`crop_40`, `perspective_3pct`, `downscale_640`, `collage_2x2`, `jpeg_15`,
  `blur_2.5`, colusión): no bloquean.

### 2.5 Ya probado y descartado (no repetir)
- **Plantilla aditiva de ruido blanco** periódica (strength 1): z≈5–8, no alcanza; baja el PSNR.
- **Plantilla de sinusoides dispersas** (12 y 200 frecuencias, log-polar + Nelder-Mead):
  strength 0.6 → z≈0 en la mitad de las fotos; strength 1.5 → PSNR ~41 dB.
- **Otros filtros antes de la ACF** (mediana 3/5, bilateral, signo, banda DCT): sin mejora.
- `tile=64`: el período de 512 px no entra en el rango de lags (0.7·576 = 403) de imágenes de
  1024×576.
- **Pasar los candidatos de `_scale_search` por `_refine_lattice`**: las rotaciones no mejoran
  (siguen fallando las mismas fotos) y `extract max` pasa de 20.8 a 28.5 s.
- **`INTER_LINEAR` → `INTER_CUBIC` en `_warp`**: resultado idéntico (instagram 9/12).
- **Traslación subpíxel en `_locate`** (parábola + desplazamiento fraccionario con `INTER_CUBIC`):
  resultado idéntico. Los `0` de instagram no eran de precisión sino de retícula espuria.
- **Ampliar el rango de `_scale_search` de 0.6–1.6 a 0.5–2.2**: sin efecto. Con fotos
  apaisadas, Instagram queda a escala 1.78 y aun así la ACF encuentra la retícula: los fallos son
  `0` y nunca llegan al respaldo. El recorte sí cambia la escala de trabajo (por `_work_size`),
  pero no es el cuello de botella.

### 2.6 Tabla de parámetros

| Parámetro | Dónde | Valor | Efecto de subirlo | Riesgo |
|---|---|---|---|---|
| `Config.step` | `image_wm.py` | 16 | más robusto | PSNR baja (~−0.5 dB por +1) |
| `Config.tile` | `image_wm.py` | 24 | período más largo | si período > 0.7·lado corto, la ACF falla |
| `Config.min_repeat` | `image_wm.py` | 20 | más votos por bit | baja la capacidad |
| `HEADER_FRACTION` | `image_wm.py` | 0.1 | header más robusto | menos slots de mensaje |
| `PILOT_FRACTION` | `image_wm.py` | 0.1 | `_locate` más robusto | menos slots de mensaje |
| `MIN_Z` | `sync.py` | 8 | menos falsos candidatos | menos detección |
| `MIN_LOCK` | `sync.py` | 6 | menos candidatos espurios | menos detección |
| `ANALYSIS_SIDE` | `sync.py` | 1024 | más resolución para la ACF | más lento |
| `tries` | `sync.align` | 3 | más candidatos decodificados | más lento |
| factor `0.7` | `sync.lattice` | 0.7 | lags más largos | picos de borde ruidosos |
| sigma blanqueo `8` | `sync.lattice` | 8 | — | probar 4–12 |
| sigma high-pass `4` | `sync.highpass` | 4 | — | probar 2–6 |

---

## 3. Deuda de evaluación

- [x] Suite completa con el código actual y `steg_*` en la misma corrida; actualizar `README.md` §8.
- [x] Repetir `resilience.capacity` después del fix de dither y con más de 1 foto (`--n 6`,
      `README.md` §8.4). Tope real: 213 bytes (un mosaico). Pendiente opcional: investigar la foto
      `707561360…`, que falla `crop_10` con cualquier tamaño de mensaje.
- [ ] Cargar casos reales en `testdata/real/manifest.json` para `test_real_platform`. Pasos:
      1. Marcar con la clave de test: `docker run --rm -e LOCKER_KEY=<64 hex, por defecto 11×32> -v "${PWD}:/app" -w /app locker-poc python -m locker.protect testdata/photos/<foto> <mensaje> -o testdata/real/<foto>_marked.jpg`.
      2. Subir la marcada a cada plataforma (WhatsApp estándar/HD, Instagram feed/historia,
         Discord, Telegram, X) y descargar lo que entrega la plataforma a `testdata/real/`.
      3. Agregar `{"file": "<descargado>", "message_hex": "<mensaje en hex>"}` a `manifest.json`
         (lista JSON). Si usás otra clave, pasala también como `LOCKER_TEST_KEY` al correr pytest.
- [x] Cubrir falsos positivos con **otra clave** a través de `extract_blind`:
      `test_no_false_positives_blind_other_key` (45 fotos, pasa, ~12 min). Falta: otra clave
      sobre imágenes atacadas.
- [ ] `stegattack.jpeg_recompress` codifica RGB como BGR. Para el plan de resistencia usá
      `attacks.jpeg(q)` (Pillow). No lo cambies sin revisar `tests/test_stegattack.py`.
- [ ] Semillas fijas en `stegattack.gauss_noise`, `lsb_random` y `attacks.noise`: en el plan
      de resistencia usá semilla por imagen (`stress._rng`).

---

## 4. Implementación de la estrategia de resistencia

Diseño y criterios en `README.md` §7. Cada paso termina con una verificación; no avances si falla.

### Paso 1: ataques parametrizados en `resilience/stress.py` (archivo nuevo)

Adaptadores `PIL → numpy → PIL` sobre las funciones existentes de `stegattack`, más las que
faltan. Esqueleto:

```python
import io
import zlib

import cv2
import numpy as np
from PIL import Image

from resilience import stegattack as sa
from resilience.attacks import Attack, chain, jpeg, webp, WHATSAPP_STD

Fn = ...  # mismo tipo que attacks.Fn


def _np(fn):
    return lambda im: Image.fromarray(fn(np.ascontiguousarray(np.asarray(im))))


def _rng(a: np.ndarray) -> np.random.Generator:
    return np.random.default_rng(zlib.crc32(a[::7, ::7].tobytes()))


def sanitize_file(im: Image.Image) -> Image.Image:
    return Image.fromarray(np.array(im.convert("RGB")))


def lsb(bits: int, mode: str):
    def f(a):
        mask = np.uint8((1 << bits) - 1)
        if mode == "zero":
            return a & ~mask
        return (a & ~mask) | (_rng(a).integers(0, 256, a.shape, dtype=np.uint8) & mask)
    return _np(f)


def noise_gauss(sigma: float):
    return _np(lambda a: np.clip(a + _rng(a).normal(0, sigma, a.shape), 0, 255).astype(np.uint8))


def noise_uniform(amp: float):
    return _np(lambda a: np.clip(a + _rng(a).uniform(-amp, amp, a.shape), 0, 255).astype(np.uint8))


def rescale(f: float, interp: int = cv2.INTER_CUBIC):
    def g(a):
        h, w = a.shape[:2]
        return cv2.resize(cv2.resize(a, (round(w * f), round(h * f)), interpolation=interp), (w, h), interpolation=interp)
    return _np(g)


def rotate_crop(deg: float, border: int = 2):
    ...  # como sa.rotate_crop pero con ángulo y borde explícitos


def elastic(amp: float, period: float | None = None):
    ...  # como sa.elastic, con período configurable (None = w/3)


def dwt(t: float):
    return _np(lambda a: sa.dwt_threshold(a, (t - 2) / 8))  # sa usa t = 2 + 8·intensity


def fft_lowpass(sigma: float):
    return _np(lambda a: sa.fft_lowpass(a, (sigma - 0.03) / 0.12))


def dct_quantize(qstep: float):
    return _np(lambda a: sa.dct_quantize(a, (qstep - 24) / 72))


def clahe(clip: float, grid: int = 8):
    def g(a):
        lab = cv2.cvtColor(a, cv2.COLOR_RGB2LAB)
        lab[..., 0] = cv2.createCLAHE(clipLimit=clip, tileGridSize=(grid, grid)).apply(lab[..., 0])
        return cv2.cvtColor(lab, cv2.COLOR_LAB2RGB)
    return _np(g)


def lab_jitter(dl: float, dab: float, sigma: float = 32):
    ...  # campo aleatorio suave (GaussianBlur de ruido blanco, normalizado) sumado a L, a, b


def repeat(fn, k: int):
    return chain(*([fn] * k))
```

Después, las listas declarativas:

```python
SINGLE = [  # nivel A: (familia, parámetro, Fn)
    ("jpeg", 85, jpeg(85)),
    ("rescale", 0.98, rescale(0.98, cv2.INTER_LANCZOS4)),
    ...
]

CHAINS = [  # nivel B: Attack(id, category="stress_chain", tier, fn)
    Attack("chain_prod", "stress_chain", "must", chain(sanitize_file, rescale(0.99), jpeg(85))),
    Attack("chain_prod_webp", "stress_chain", "must", chain(sanitize_file, rescale(0.99), webp(80))),
    Attack("chain_robust", "stress_chain", "should", chain(sanitize_file, rotate_crop(0.3), dwt(6), jpeg(80))),
    Attack("chain_robust_webp", "stress_chain", "should", chain(sanitize_file, rotate_crop(0.3), dwt(6), webp(80))),
    Attack("chain_deep_classic", "stress_chain", "should", chain(sanitize_file, elastic(0.9), clahe(1.0), jpeg(85))),
]

S = {...}; G = {...}; F = {...}  # nivel C, tabla de README.md §7.2
```

Decisiones:
- **Semilla por imagen** (`_rng`) en vez de la semilla fija `0` de `stegattack`: con semilla
  fija todas las fotos reciben el mismo patrón de ruido y las repeticiones en cadena quedan
  correlacionadas.
- `jpeg`/`webp` se toman de `attacks.py` (Pillow, RGB correcto), no `sa.jpeg_recompress`.
- No agregues `pywt` ni `scikit-image`: `sa.dwt_threshold` y `sa.ssim` alcanzan.

Verificación:
```powershell
docker run --rm -v "${PWD}:/app" -w /app locker-poc python -c "from resilience import stress; print(len(stress.SINGLE), len(stress.CHAINS))"
```

### Paso 2: tests de pytest en `tests/test_stress.py` (archivo nuevo)

Solo lo que tiene criterio pass/fail: **A.1 (metadatos)** y **B (cadenas)**. Lo exploratorio
(A, C, D, E, F) va a la herramienta del paso 3.

```python
import io

import numpy as np
import pytest
from PIL import Image

from locker import image_wm as wm
from resilience import stegattack as sa
from resilience.attacks import THRESHOLDS
from resilience.stress import CHAINS
from tests.conftest import KEY, RESULTS, STRESS


@pytest.mark.stress
@pytest.mark.parametrize("attack", CHAINS, ids=lambda a: a.id)
def test_stress_chain(attack, corpus):
    ok, conf, ssims, psnrs = 0, [], [], []
    for p, marked, token in corpus:
        src = Image.open(io.BytesIO(marked)).convert("RGB")
        out = attack.fn(src)
        r = wm.extract_blind(np.asarray(out), KEY)
        assert r.message in (None, token), f"{p.name}: false accusation"
        ok += r.valid
        conf.append(r.confidence)
        a, b = np.asarray(src), np.asarray(out.resize(src.size) if out.size != src.size else out)
        ssims.append(sa.ssim(a, b))
        psnrs.append(sa.psnr(a, b))
    rate = ok / len(corpus)
    RESULTS.append({"id": attack.id, "category": attack.category, "tier": attack.tier,
                    "rate": rate, "confidence": float(np.mean(conf))})
    STRESS.append({"id": attack.id, "rate": rate, "ssim_min": min(ssims), "psnr_min": min(psnrs)})
    th = THRESHOLDS[attack.tier]
    if th is not None:
        assert rate >= th, f"{attack.id}: {rate:.0%} < {th:.0%}"


@pytest.mark.stress
@pytest.mark.parametrize("case", ["exif_icc_xmp", "png_text_chunks", "trailing_bytes", "exif_orientation"])
def test_metadata_sanitization(case, corpus):
    ...  # README.md §7.2 A.1: construir el archivo con metadatos, re-construir desde píxeles, extraer, 100 %
```

Cambios necesarios en `tests/conftest.py` (mínimos):
1. Agregar `STRESS: list[dict] = []` junto a `RESULTS`.
2. En `pytest_sessionfinish`, si `STRESS` no está vacío, escribir `reports/stress.csv` con su
   propio `csv.DictWriter`.
3. Registrar el marker:
   ```python
   def pytest_configure(config):
       config.addinivalue_line("markers", "stress: pipeline de destrucción esteganográfica")
   ```

**Importante:** no agregues campos extra (`ssim`, `psnr`) a `RESULTS`. `write_report` usa las
claves de la primera fila como `fieldnames`; una fila con claves distintas hace fallar a
`csv.DictWriter`. Por eso las métricas de calidad van en `STRESS`.

Cambio en `resilience/report.py`: agregar `"stress_chain"` y `"stress_meta"` a `CATEGORIES`.
Si no, las filas aparecen en el CSV pero **no** en `resilience.md`.

Verificación:
```powershell
docker run --rm -v "${PWD}:/app" -w /app locker-poc pytest tests/test_stress.py -q -p no:cacheprovider -m stress
```

### Paso 3: herramienta exploratoria `tools/stress.py` (archivo nuevo)

Mismo estilo que `tools/sweep.py` (marca cada foto una vez, aplica N ataques, imprime una
línea por ataque). Agrega columnas de calidad y zona, y escribe `reports/stress_<nivel>.csv`.

```
python -m tools.stress --level {single,combo,order,gen,budget,ai} --n <fotos> [--budget strict|loose] [--family jpeg,rescale,...] [campo=valor ...]
```

| `--level` | Nivel | Qué recorre |
|---|---|---|
| `single` | A | `stress.SINGLE` (filtrable con `--family`) |
| `combo` | C | producto `S × G × F` |
| `order` | D | permutaciones de `chain_prod` y `chain_robust` |
| `gen` | E | `repeat(pasada, k)` para cada k |
| `budget` | F | búsqueda binaria de `i*` por ataque |
| `ai` | G | ataques de `resilience/stress_ai.py` (solo en la imagen GPU) |

Salida por línea (ejemplo):
```
jpeg q=75            ok=12/12  ssim=0.981 psnr=38.2  conf=0.41 ecc=0.12  GREEN   111111111111
dct_quantize q=32    ok= 2/12  ssim=0.993 psnr=44.0  conf=0.03 ecc=1.00  RED     000100000001
```
Usá los mismos símbolos que `sweep.py` (`1`, `0`, `-`) para que el árbol de decisión de §2 aplique directo.
Registrá siempre el `Config` efectivo en la salida (como hace `sweep.py` con `cfg=...`).

Verificación:
```powershell
docker run --rm -v "${PWD}:/app" -w /app locker-poc python -m tools.stress --level single --family jpeg --n 4
```

### Paso 4: entorno de IA (solo para el nivel G)

No toques `requirements.txt` ni `Dockerfile` (`locker-poc` tiene que seguir siendo liviana). Creá:
- `requirements-ai.txt`: `-r requirements.txt`, `torch`, `diffusers`, `transformers`,
  `accelerate`, `kornia`.
- `Dockerfile.ai`: base `pytorch/pytorch` con CUDA, `pip install -r requirements-ai.txt`.
- `resilience/stress_ai.py`: ataques de `README.md` §7.3 con import perezoso de `torch`
  (dentro de cada función), para que importar `resilience` no requiera `torch`.

Montá un volumen de caché de Hugging Face (`-v "${HOME}/.cache/huggingface:/root/.cache/huggingface"`).
Si un modelo pide token (`HF_TOKEN`), pasalo como variable de entorno, nunca en el código.

Verificación:
```powershell
docker build -f Dockerfile.ai -t locker-ai .
docker run --rm --gpus all -v "${PWD}:/app" -w /app locker-ai python -m tools.stress --level ai --n 4
```

### Paso 5: registro de ventas + verificación forense

#### 5.1 `locker/registry.py` (archivo nuevo, `sqlite3` de la stdlib)

| Tabla | Columnas |
|---|---|
| `images` | `image_id` (PK), `path_original`, `phash` (64 bits), `created_at` |
| `sales` | `token` (PK, hex), `buyer_id`, `image_id` (FK), `sold_at` |

- `register_image(path) -> image_id`: guarda la ruta del **original sin marcar** y su pHash.
- `record_sale(image_id, buyer_id) -> token`: genera el token, lo guarda y devuelve la copia
  marcada (envuelve `wm.protect`).
- `lookup(token) -> (buyer_id, image_id) | None`.

#### 5.2 `locker/forensics.py` (archivo nuevo, solo `numpy` + `cv2`)
1. **pHash**: luma → `cv2.resize` 32×32 (`INTER_AREA`) → DCT → bloque 8×8 de baja frecuencia
   sin DC → umbral por mediana → 64 bits. En las 8 orientaciones; distancia de Hamming mínima.
2. **ORB + homografía** (solo si el pHash no coincide): `cv2.ORB_create(2000)`, `BFMatcher`
   Hamming con ratio test, `cv2.findHomography(..., cv2.RANSAC)`.

Umbrales iniciales (a calibrar en 5.4): pHash ≤ 10 de 64 bits, ORB ≥ 25 inliers.

#### 5.3 `forensics.attribute(leaked_rgb, key, registry)`
Devuelve los veredictos de `README.md` §7.5 (`NO_MARK`, `ATTRIBUTED`, `FORGERY_SUSPECTED`,
`UNKNOWN_TOKEN`) con evidencia (`confidence`, `ecc_used`, distancia pHash / inliers).
`locker/verify.py` puede sumar `--registry <db>` para imprimirlo; sin el flag, sigue como hoy.

#### 5.4 `tests/test_forensics.py` (archivo nuevo)
1. **Positivos**: para cada ataque de `ATTACKS` y `CHAINS` donde la extracción tiene éxito, la
   coincidencia de contenido también da positivo (tasa de `ATTRIBUTED` = tasa de extracción).
2. **Negativos**: todos los pares de imágenes **distintas** del corpus (45 × 44) dan "no
   coincide". 0 falsos positivos. Si hay ráfagas muy parecidas, agregá un caso explícito.
3. **`forge_flow`** (nivel H): nunca `ATTRIBUTED` al comprador cuyo token se transplantó.
4. **Registro**: `record_sale` + `lookup` devuelven el mismo `(buyer_id, image_id)`; un token
   inexistente da `UNKNOWN_TOKEN`.
5. **Granularidad**: dos ventas al mismo comprador generan tokens **distintos**; transplantar
   la marca de "B, X" sobre Y, cuando B también compró Y, da `FORGERY_SUSPECTED`.

Calibración: corré 1 y 2 juntos y elegí los umbrales que separan las dos distribuciones.
Anotá los valores en la bitácora.

```powershell
docker run --rm -v "${PWD}:/app" -w /app locker-poc pytest tests/test_forensics.py -q -p no:cacheprovider
```

### Nivel H: `resilience/forgery.py` (archivo nuevo)
Implementar el transplante QIM residual de `README.md` §7.4 y los casos `forge_transplant*`
(info) y `forge_flow` (must, depende del paso 5).

---

## 5. Comandos

```powershell
# Tests rápidos (esperado: todos pasan)
docker run --rm -v "${PWD}:/app" -w /app locker-poc pytest tests -q -p no:cacheprovider --ignore=tests/test_resilience.py

# Suite de resiliencia completa (~20 min); solo un subconjunto con -k
docker run --rm -v "${PWD}:/app" -w /app locker-poc pytest tests/test_resilience.py -q -p no:cacheprovider
docker run --rm -v "${PWD}:/app" -w /app locker-poc pytest tests/test_resilience.py -q -p no:cacheprovider -k "crop_10 or discord or instagram_feed"

# tools/sweep.py
docker run --rm -v "${PWD}:/app" -w /app locker-poc python -m tools.sweep --attacks <ids> --n <fotos> [--blind] [campo=valor ...]

# Stress (una vez implementado §4)
docker run --rm -v "${PWD}:/app" -w /app locker-poc pytest tests/test_stress.py -q -p no:cacheprovider -m stress
docker run --rm -v "${PWD}:/app" -v "${PWD}/testdata/photos_smoke:/app/testdata/photos" -w /app locker-poc pytest tests/test_stress.py -q -p no:cacheprovider -m stress
docker run --rm -v "${PWD}:/app" -w /app locker-poc python -m tools.stress --level single --n 12
docker run --rm -v "${PWD}:/app" -w /app locker-poc python -m tools.stress --level combo --n 8
docker run --rm -v "${PWD}:/app" -w /app locker-poc python -m tools.stress --level order --n 12
docker run --rm -v "${PWD}:/app" -w /app locker-poc python -m tools.stress --level gen --n 12
docker run --rm -v "${PWD}:/app" -w /app locker-poc python -m tools.stress --level budget --budget strict --n 12
docker run --rm -v "${PWD}:/app" -w /app locker-poc python -m tools.stress --level budget --budget loose --n 12

# CLI de stegattack sobre una imagen
docker run --rm -v "${PWD}:/app" -w /app locker-poc python -m resilience.stegattack in.jpg out.jpg --profile robust --ssim-min 0.95
```

`tools/sweep.py`:
- `--attacks`: ids de `resilience/attacks.py`, separados por coma. `none` = sin ataque.
- `--blind`: usa `extract_blind` (con sync). Sin el flag: `extract` directo (más rápido).
- `campo=valor`: override de `Config`, por ejemplo `step=18 tile=24`.
- Salida por foto: `1` = ok · `0` = retícula detectada pero falló la decodificación ·
  `-` = retícula NO detectada.
- Con `--n 12` y `--blind`, 4–5 ataques tardan **~10 min** (no 1–2). Usá 12–16 fotos para iterar y
  la suite completa solo para confirmar.
- El token es aleatorio por corrida (`new_token()`): ±2/12 de ruido entre corridas idénticas.
- Las primeras 12 fotos de `testdata/photos` son todas 1170×2080 (verticales). Para probar
  fotos apaisadas, rotalas 90° antes de marcar (script por stdin, ver §6).

Perfiles de ejecución estimados: smoke (4 fotos) pocos minutos; iteración por familia 1–3 min;
exploración (combo/order/gen/budget con 8–12 fotos) 20–60 min; completa > 20 min. Medilos en
la primera corrida y corregí estos valores.

Resultados: `reports/resilience.{csv,md}`, `reports/stress.csv`, `reports/stress_<nivel>.csv`.
Todos se **sobrescriben** en cada corrida; copialos antes si querés comparar.

---

## 6. Trampas conocidas
- PowerShell: para pasar un script por stdin usá `Get-Content archivo -Raw | docker run ... -i ... python -`.
- No reintroduzcas imports de `scipy.optimize` ni `map_coordinates` en `sync.py`: eran de la plantilla descartada.
- `reports/` se regenera con cada corrida. No lo commitees como "resultado final" sin la suite completa.
- Ataques que cambian el tamaño: para medir calidad, redimensioná al tamaño de la marcada;
  para extraer, usá la salida sin tocar. Nunca al revés.
- `sanitize` (fase 1) no cambia píxeles: si su supervivencia da < 100 %, el bug está en la
  carga/decodificación, no en la marca.

---

## 7. Bitácora de experimentos (agregá filas, no borres)

Para experimentos del plan de resistencia, indicá el nivel (A–H) en la columna "Cambio" y las
celdas rojas en "Resultado".

| Fecha | Cambio | Ataques medidos | Resultado | ¿Se queda? |
|---|---|---|---|---|
| 2026-12 | mosaico tile=32 + sync ACF | suite completa | instagram 0→38 %, crop_10 0→40 %, rotate_2/5 0→44/47 %, reupload_chain_5 2→98 %; regresiones: discord_webp 89→44 %, reddit_webp 100→91 %, denoise_nlm 69→24 % | sí |
| 2026-12 | plantilla aditiva ruido blanco / sinusoides | crop, rotate | sin mejora, PSNR peor | no |
| 2026-12 | dither ±step/4 (monkeypatch, sin pilotos) | discord, denoise, jpeg_30 | 16/16 todas, PSNR 43.5 | implementado con pilotos |
| 2026-12 | dither ±step/4 + pilotos 10% | directa: discord,denoise,jpeg_30,whatsapp → 16/16 c/u; blind: none 12/12, crop_10 6/12, rotate_5 7/12, instagram 6/12, screenshot 9/12; PSNR min 43.5 | regresión webp/denoise resuelta, sync no peor | sí |
| 2026-12 | fix `stegattack.dwt_threshold` + `test_pipeline_breaks_watermark` invertido a `test_watermark_survives_pipeline` | tests rápidos | 23 passed | sí |
| 2026-12 | re-medición `steg_*` con DWT activo (`-k steg_`, 45 fotos, 17 min) | steg_quick / steg_robust / steg_extreme | 100% / 98% / 91% (antes sin DWT: 100 / 100 / 93); conf. 0.75 / 0.54 / 0.26; sin acusaciones falsas. CSV en `reports/resilience_steg.csv` | sí |
| 2026-12 | baseline sweep `--blind --n 12` (las 12 fotos son 1170×2080 verticales) | none, crop_10, rotate_2, rotate_5, instagram | 12 / 12 / 9 / 9 / 10 de 12; fallos de rotación en fotos 5, 6, 9; `extract max` 20.8 s (ya > 15 s) | — |
| 2026-12 | candidatos de `_scale_search` también por `_refine_lattice` | none, rotate_2, rotate_5, instagram | 12 / 9 / 9 / 8; mismas fotos fallan en rotación; `extract max` 28.5 s. Ojo: `sweep` usa `new_token()` aleatorio → ruido de ±2/12 entre corridas (instagram 10→8 es ruido: ese camino no cambió) | no |
| 2026-12 | rango `_scale_search` 0.6–1.6 → 0.5–2.2 (90 pasos) | instagram sobre las fotos rotadas 90° (apaisadas, escala relativa 1.78), 8 fotos, tokens fijos | 6/8 antes y después, mismo tiempo: los fallos son `0` (ACF ok, decodificación falla), nunca llegan al respaldo | no |
| 2026-12 | tokens fijos por foto en `tools/sweep.py` (`sha256(b"sweep%d" % i)[:8]`); nueva línea base `--blind --n 12` | none, crop_10, rotate_2, rotate_5, instagram | 12 / 12 / 9 / 9 / 9; rotación `-` en fotos 6, 7, 10 (1-indexado); instagram `0` en 10, 11, 12; PSNR min 43.5; `extract max` 20.8 s | sí |
| 2026-12 | `_warp` `INTER_LINEAR` → `INTER_CUBIC` | mismos 5 | idéntico; 21.0 s | no |
| 2026-12 | traslación subpíxel en `_locate` + shift fraccionario cúbico | mismos 5 | idéntico; 21.2 s | no |
| 2026-12 | diagnóstico con oráculo (deshacer geometría + `extract` con máscara) | instagram fotos 9–12, rotate_2/5 fotos 1, 6, 7, 10 | oráculo ok en todas (conf 0.70–0.84): no es señal. Instagram: `lattice()` da retícula espuria y `_refine_lattice` la rechaza sin caer al respaldo. Rotación: cuenca de `_locate` < 0.5° / < 0.5 %, la grilla gruesa no cae dentro | — |
| 2026-12 | `align`: si `_refine_lattice` devuelve `None`, usar `_scale_search` | mismos 5 | 12 / 12 / 9 / 9 / **12**; 31.4 s | sí |
| 2026-12 | `_scale_search`: barrido de ángulo a escala 1 (paso 0.25° + 2 refinamientos), saltea grilla gruesa si traba | + screenshot_then_whatsapp | **12 / 12 / 12 / 12 / 12 / 12**; 32.7 s | sí |
| 2026-12 | `_locate`: `cv2.polarToCart` en `float32`/`complex64` en vez de `np.exp` `complex128` + `np.stack` (315 → 150 ms por llamada) | mismos 6 | idéntico; 17.9 s | sí |
| 2026-12 | `_scale_search`: return temprano si la búsqueda de escala pura traba | mismos 6 | idéntico (todo 12/12), PSNR min 43.5; **11.8 s**; tests rápidos 23 passed | sí |
| 2026-12-28 | suite completa con el código actual (45 fotos, 1 h 12 min) | todos | 1 failed / 51 passed / 1 skipped; sin acusaciones falsas. instagram 67→96 %, crop_10 87→98 %, rotate_2 76→98 %, rotate_5 78→98 %; `crop_mirror_filter_jpeg` 60→56 % (FAIL); steg 100/100/93 %. `reports/resilience_2026-12-28.md` | — |
| 2026-12-28 | oráculo sobre `crop_mirror_filter_jpeg` (12 fotos; variantes sin insta, sin JPEG, sin espejo) | crop_mirror_filter_jpeg | oráculo 12/12 en todas las variantes, blind 8/12: es sync. Fotos 6, 7, 10, 12: `lattice()` = `None`, `_scale_search` = `[]`, aunque `_locate` con la A verdadera da 12–14 en `t=4` | — |
| 2026-12-28 | `_scale_search.probe`: máximo de `_locate` sobre `t ∈ {0, 4}` | sweep: los 6 de siempre + crop_mirror_filter_jpeg; `-k "crop_mirror or mirror or crop_10"` (45 fotos) | sweep: todo 12/12 (crop_mirror 8→12), PSNR min 43.5, **16.1 s**; 45 fotos: crop_mirror 56→**91 %**, crop_10 98 %, mirror 100 %, sin acusaciones falsas; tests rápidos 23 passed | sí |
| 2026-12-28 | `_scale_search`: `probe` devuelve `(score, t)`; `refine` y refinamientos de ángulo usan solo el `t` ganador | 6 ataques (crop_10, rotate_2/5, instagram, screenshot, crop_mirror) × 12 fotos, tiempo y llamadas a `_locate` por foto | 72/72 ok; respaldo de escala 184 → 156 llamadas, instagram con retícula rechazada 192 → 164; máx **16.2 → 13.5 s**; tests rápidos 23 passed | sí |
| 2026-12-28 | suite completa tras los dos cambios de `_scale_search` (45 fotos, 2 h 1 min) | todos | **52 passed / 1 skipped**, sin acusaciones falsas. crop_mirror 56→**96 %**, instagram 98 %, crop_10 96 %, crop_25 96 %, rotate_2/5 98 %, screenshot_then_whatsapp 93 %; resto dentro de ±1–3 fotos (tokens aleatorios). `reports/resilience_2026-12-28_1310.md`, log `reports/suite_2026-12-28_1310.log` | — |
| 2026-12-28 | nuevo `test_no_false_positives_blind_other_key` (marcadas + otra clave por `extract_blind`) | 45 fotos | pasa, 0 falsos positivos; 727 s (~16 s/foto, con CPU compartida con capacity). `test_no_false_positives` sigue pasando (896 s) | sí |
| 2026-12-28 | `resilience.capacity --n 6` (código actual; `--n` nuevo: fotos espaciadas) | 9 ataques × 8…1024 bytes × 2 pruebas | tope 213 bytes (un mosaico; ≥ 256 no entran). discord_webp 100 % hasta 32 bytes, 83 % en 64, 50 % en 128; screenshot 67 % en 128. crop_10 83 % fijo = foto `707561360…` (falla también con `min_repeat=20` y clave fija → sync). Viejo reporte en `reports/capacity_old_1photo.md` | sí |
