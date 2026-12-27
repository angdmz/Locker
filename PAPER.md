# Locker: marca de agua forense ciega para imágenes vendidas

**Técnicas de protección, modelo de amenaza, ataques y metodología de evaluación**

Estado del código descripto: `HEAD` del repositorio + cambios sin commitear a la fecha (dic. 2026).
Todo lo que figura como "planificado" **no está implementado**; se marca explícitamente.

---

## Resumen

Locker inserta en cada copia vendida de una imagen un **token único de 8 bytes** mediante
*Quantization Index Modulation* (QIM) con *dither* sobre 6 coeficientes DCT de frecuencia media
de bloques 8×8 de la luma, calculados a una escala de trabajo fija (lado largo 1024 px). El
mensaje se protege con un **MAC HMAC-SHA256 truncado a 32 bits** y **Reed-Solomon**, y se repite
en un **mosaico periódico** de 24×24 bloques cuyo layout y dither dependen solo de la clave
secreta. La extracción es **ciega** (no necesita el original): prueba las 8 orientaciones
diédricas y, si falla, **resincroniza** geométricamente estimando la retícula del mosaico por
autocorrelación y ubicando su fase mediante **pilotos** (10 % de los slots con bit conocido).

La propiedad que nunca se negocia es **cero acusaciones falsas**: el extractor devuelve el token
correcto o `None`. La imperceptibilidad mínima exigida es **PSNR ≥ 42 dB** (medido: 43.5 dB).

Se evalúa contra 47 transformaciones (plataformas simuladas, ataques de usuario, ataques
adversariales y un pipeline de destrucción esteganográfica con control de SSIM), más colusión
por promedio, sobre un corpus de 45 fotos. En la última corrida completa sobreviven todas las
transformaciones de plataforma salvo `instagram_feed_4x5` (67 %), y los fallos remanentes se
concentran en recortes y rotaciones (sincronización geométrica). No se observó ninguna
acusación falsa.

---

## 1. Contexto y modelo de responsabilidad

- Una creadora vende imágenes. **Cada venta genera una copia con un token distinto**
  (`new_token()`, 8 bytes de `secrets`).
- El comprador es **responsable de su copia**: si la copia de B aparece filtrada, B responde,
  la haya publicado B o un tercero.
- Invariante de granularidad: **un token por venta, nunca por comprador** (si no, un
  transplante de marca entre dos imágenes que B compró sería indetectable).
- La conclusión forense correcta no es "el token dice B" sino "esta imagen es la copia de la
  venta *n* (comprador B, imagen X)". Eso exige además verificar que el contenido coincide con X
  (verificación forense: **planificada**, §9).

---

## 2. Supuestos y precondiciones del esquema de protección

### 2.1 Supuestos criptográficos y operativos

| Id | Supuesto | Consecuencia si se rompe |
|---|---|---|
| P1 | **Kerckhoffs**: el algoritmo y `Config` (`step`, `coeffs`, `tile`, `work_long_side`) son públicos; la seguridad descansa solo en la **clave de 32 bytes** (`LOCKER_KEY`, hex por variable de entorno). | Con la clave, cualquiera puede leer, borrar o falsificar marcas. |
| P2 | La clave **no se filtra** y es **única por creadora/deployment**. Todas las imágenes marcadas con la misma clave comparten layout, dither y pilotos. | Ver H6 (el layout es independiente de la imagen). |
| P3 | Los tokens son **aleatorios e impredecibles** (64 bits de `secrets`). | Colisiones o tokens adivinables. |
| P4 | Existe (o existirá) un **registro token → venta** fuera de la marca. Hoy **no existe**: `verify` solo devuelve el token. | Sin registro, el token no es atribuible. |

### 2.2 Supuestos sobre la imagen

| Id | Supuesto |
|---|---|
| P5 | La imagen tiene suficiente área: a escala de trabajo deben entrar al menos `48 × 20 = 960` slots de header y `bits × 20` de mensaje (`min_repeat = 20`). Si no, `embed` lanza `ValueError` (`capacity()` devuelve el máximo). |
| P6 | La marca vive **solo en píxeles de luma**. No depende de metadatos (EXIF/ICC/XMP). `load()` aplica `exif_transpose` antes de marcar, para que la marca quede alineada con lo que ve el usuario. |
| P7 | La salida se entrega como **JPEG Q95 con submuestreo 4:4:4** (`encode`). Esa compresión ya forma parte del "estado marcado" del que parte cualquier ataque. |
| P8 | La imagen tiene zonas suficientemente planas o texturas no periódicas, de modo que la señal periódica del mosaico sea detectable por autocorrelación (relevante solo para la resincronización). |

### 2.3 Supuestos sobre las transformaciones que se pretenden resistir

| Id | Supuesto |
|---|---|
| P9 | Las transformaciones geométricas son **globales y aproximadamente afines** (escala, rotación, recorte, espejo, múltiplos de 90°). Deformaciones locales (elástica, perspectiva) quedan fuera del modelo de `sync.align`. |
| P10 | La escala relativa al original está en ~[0.6, 1.6] y la rotación en ~±7° (rango de la búsqueda de respaldo), o la retícula es detectable por ACF. |
| P11 | Las transformaciones de color/tono que no alteran mucho la luma relativa (saturación, hue, grayscale) no afectan la marca, porque el delta se suma **igual en R, G y B** (cambia solo Y). |
| P12 | Un atacante "casual" o una plataforma no pueden degradar la imagen arbitrariamente: existe un presupuesto de calidad aceptable (formalizado en `ESTRATEGIA_RESISTENCIA.md` como SSIM ≥ 0.95 y PSNR ≥ 35 dB contra la marcada). |

---

## 3. Técnica de protección

Implementación: `locker/image_wm.py` (inserción/extracción) y `locker/sync.py` (resincronización).

### 3.1 Dominio de inserción

1. Luma `Y = 0.299 R + 0.587 G + 0.114 B` en `float32`.
2. Reducción a **escala de trabajo**: lado largo 1024 px (solo si la imagen es más grande),
   `INTER_AREA`. Así la marca tiene siempre el mismo tamaño "físico" relativo y sobrevive a
   reescalados de plataforma.
3. DCT ortonormal por bloques 8×8.
4. Coeficientes portadores (frecuencia media, simétricos):
   `(1,4) (2,3) (3,2) (4,1) (2,2) (3,3)` → **6 slots por bloque**.

Justificación: las frecuencias medias sobreviven a JPEG/WebP moderados (las bajas son muy
visibles, las altas se descartan al comprimir).

### 3.2 QIM con dither

Para cada slot con bit `b ∈ {0,1}` y dither `d`:

```
o  = d + b · Δ/2
c' = Δ · round((c − o) / Δ) + o          Δ = step = 16
```

- **Dither binario** `d ∈ {Δ/4, 3Δ/4}` elegido por clave. Con este valor el coeficiente `0`
  queda **equidistante** de las dos retículas: cuando WebP o un denoiser aplastan coeficientes
  hacia 0, el error resultante es aleatorio y no sesgado (con dither uniforme y mosaico
  periódico, todas las copias de un bit se equivocaban en la misma dirección; ver
  `HANDOFF.md` §3a).
- El delta espacial se calcula a escala de trabajo, se lleva a resolución completa con
  `INTER_CUBIC` y se suma **igual a los tres canales** (`rgb + delta[..., None]`).

Estimación teórica de distorsión: error de cuantización uniforme de varianza `Δ²/12 ≈ 21.3` en
6 de 64 coeficientes → MSE ≈ 2.0 por píxel → PSNR ≈ 45 dB a escala de trabajo. El reescalado,
el redondeo a `uint8` y el JPEG Q95 lo bajan al **43.5 dB medido** (mínimo del corpus).

### 3.3 Codificación del mensaje

| Componente | Detalle |
|---|---|
| Header | longitud (2 bytes, big-endian) + RS con 4 símbolos de paridad → 6 bytes = **48 bits** |
| Cuerpo | `mensaje ‖ tag`, con `tag = HMAC-SHA256(key, "msg" ‖ mensaje)[:4]` (**32 bits**) |
| Corrección | Reed-Solomon sobre el cuerpo, `nsym = min(64, max(8, n/2))`, bloques de 255 |
| Token de 8 bytes | 12 bytes de datos + 8 de paridad = **160 bits** de payload |

### 3.4 Layout periódico (mosaico) y pilotos

- Un **mosaico** de `tile × tile = 24 × 24` bloques (192 px de período a escala de trabajo)
  se repite en toda la imagen. Cada mosaico tiene `24·24·6 = 3456` slots.
- Una permutación pseudoaleatoria (PRNG sembrado con `HMAC-SHA256(key, "layout")[:8]`)
  reparte los slots del mosaico en:

  | Rol | Fracción | Slots por mosaico | Uso |
  |---|---|---|---|
  | Pilotos | 10 % | 345 | bit conocido = 0; referencia de fase para la sync |
  | Header | 10 % | 345 | ~7 copias de cada uno de los 48 bits |
  | Mensaje | 80 % | 2766 | ~17 copias de cada uno de los 160 bits (token) |

- Repetición total: cada bit se repite en todos los mosaicos. En una imagen de 1024×768 a
  escala de trabajo hay ~59 000 slots de mensaje → **~370 votos por bit** del token.
- Por qué periódico: (a) un recorte conserva mosaicos completos o parciales que siguen
  conteniendo todos los bits; (b) la periodicidad produce picos en la autocorrelación que
  permiten **estimar escala y rotación** sin el original.

### 3.5 Extracción directa (`extract`)

1. Misma cadena: luma → escala de trabajo → DCT 8×8 → 6 coeficientes.
2. **Decisión blanda** por slot: `soft = dist(c, retícula bit 1) − dist(c, retícula bit 0)`.
3. Votación ponderada (máscara de bloques válidos si viene de la sync) → header → RS →
   longitud → votación del cuerpo → RS → verificación del MAC.
4. Devuelve `ExtractResult(message, valid, confidence, ecc_used)`:
   - `confidence`: margen medio normalizado de los votos (≈0 = al borde del fallo).
   - `ecc_used`: fracción de la capacidad de corrección RS consumida (≈1 = al borde del fallo).

### 3.6 Extracción ciega (`extract_blind`)

En orden, se detiene en el primer resultado válido:

1. **Candidatos sin geometría**: la imagen y su versión con **bordes uniformes recortados**
   (`_trim_borders`, tolerancia 12 respecto del píxel `[0,0]`, mínimo 64 px; cubre capturas de
   pantalla con barras negras y rotaciones con esquinas negras).
2. Para cada candidato, las **8 transformaciones diédricas** (rot90 × espejo) → `extract`.
3. **Resincronización** (`sync.align`), sobre la luma a ≤ 1024 px:
   1. `highpass`: resta de un blur gaussiano σ=4 y normalización por energía local (σ=8).
   2. `lattice`: espectro de potencia con ventana de Hann, **blanqueado** (división por su
      versión suavizada), ACF; se buscan picos con z-score ≥ `MIN_Z = 8` en radios
      `[0.3·p, 0.7·lado corto]`; se estiman los 2 vectores de la retícula con refinamiento
      subpíxel (parábola) y chequeo de período mitad.
   3. Si hay retícula: `_refine_lattice` exige que la fase del mosaico se "trabe"
      (score ≥ `MIN_LOCK = 6`) y hace una búsqueda fina de ±0.6 % en escala y ±0.3° en ángulo.
   4. Si **no** hay retícula: `_scale_search` sobre un recorte central de 512 px: 60 escalas en
      [0.6, 1.6] sin rotación, más 8 escalas × 8 ángulos (±1…7°), con refinamiento por
      coordenadas.
   5. `_warp`: deshace la afín → imagen canónica + máscara de validez (erosionada 5×5).
   6. `_locate`: para las 8 orientaciones y las 64 fases de bloque, calcula la fase compleja
      `exp(2πi·c/Δ)` de los 6 coeficientes en cada posición, la **pliega módulo el mosaico** y
      la correlaciona por FFT con la referencia de los pilotos `exp(2πi·d/Δ)`. Devuelve el
      desplazamiento con mayor pico/σ.
   7. Se intentan decodificar los `tries = 3` mejores candidatos.

### 3.7 Garantías que se buscan

| Id | Propiedad | Mecanismo | Verificación |
|---|---|---|---|
| G1 | **Nunca acusación falsa** (`message ∈ {None, token}`) | MAC de 32 bits + RS + header con RS | Assert por imagen en cada test de ataque y colusión |
| G2 | Imperceptibilidad PSNR ≥ 42 dB | `step = 16`, 6 coeficientes, solo luma | `test_imperceptibility` |
| G3 | Ceguera (sin original) | layout por clave, sync por ACF + pilotos | Todos los tests usan `extract_blind` |
| G4 | Clave incorrecta → inválido | layout, dither y MAC dependen de la clave | `test_wrong_key_invalid`, `test_no_false_positives` |

Estimación de G1: un decodificado espurio que pase RS se acepta con probabilidad `2⁻³² ≈ 2.3·10⁻¹⁰`
por intento. `extract_blind` hace como mucho ~19 intentos (2 candidatos × 8 orientaciones +
3 de sync) → cota ≈ `4·10⁻⁹` por imagen analizada, antes de contar el filtro adicional de RS.

### 3.8 Hipótesis de diseño (supuestas, no todas verificadas)

| Id | Hipótesis | Estado |
|---|---|---|
| H1 | Frecuencias medias + `step = 16` sobreviven a JPEG ≥ Q50 y WebP ≥ Q75 tras reescalado. | Confirmada en corpus (§7) |
| H2 | La repetición masiva + voto blando compensan recortes y overlays locales. | Confirmada para `overlay_sticker_10`, parcial para crops |
| H3 | El mosaico periódico es detectable por ACF en la mayoría de las fotos. | **Parcial**: falla en fotos muy texturadas (z-score 2–5); se agregó la búsqueda de escala como respaldo |
| H4 | Dither `±Δ/4` elimina el sesgo de los errores correlacionados por el mosaico. | Confirmada (16/16 en `discord_webp`, `denoise_nlm`, `jpeg_30` en el experimento de `HANDOFF.md` §3a) |
| H5 | El promedio de copias con tokens distintos (colusión) no produce un token inocente. | Confirmada en los tests de colusión (0 tokens inocentes); tampoco recupera a ningún colusor |
| H6 | Como layout y dither dependen solo de la clave (no de la imagen), el residuo `c mod Δ` de una copia marcada revela `d + b·Δ/2` sin la clave, y un solo mosaico alcanza para **transplantar** la marca a otra imagen. | **No medida** (nivel H del plan, §9) |
| H7 | Un atacante que conoce `coeffs` puede re-cuantizarlos con paso grueso (`dct_quantize`) y borrar la marca con poco costo visual. | **No medida** sistemáticamente; la función existe pero no está en ningún perfil ni test |

---

## 4. Modelo de ataque

### 4.1 Clases de adversario y lo que asumimos de cada uno

| Clase | Conocimiento | Objetivo | Presupuesto de calidad | Dónde se modela |
|---|---|---|---|---|
| **Plataforma** (accidental) | Ninguno | Ninguno (re-codifica y redimensiona) | Alto: la plataforma no degrada a propósito | `PLATFORM` |
| **Usuario/atacante casual** | Ninguno | Editar o "lavar" la imagen con herramientas comunes | Alto | `ATTACKER` |
| **Adversarial fuerte** | Ninguno o parcial | Destruir la marca aceptando degradación visible | Bajo | `ADVERSARIAL` |
| **Atacante esteganográfico** | Conoce el esquema (Kerckhoffs), no la clave | Borrar la marca | SSIM ≥ 0.90 contra la marcada | `STEGATTACK` (`stegattack.run`) |
| **Colusión** | Tiene k copias de la misma imagen con tokens distintos | Producir una copia sin marca o con marca ajena | — | `test_collusion` |
| **Re-marcado** | Conoce el esquema | Superponer otra marca con otra clave | — | `rewatermark_other_key` |
| **Falsificador por transplante** | Conoce `Config`, tiene una copia de otro comprador | Incriminar a otro comprador | — | **Planificado** (nivel H) |
| **Generativo / IA** | — | Regenerar la imagen (VAE, difusión, denoiser neuronal) | — | **Planificado** (nivel G), fuera de alcance actual |

Supuestos comunes a todos los ataques:

- A1. El atacante parte de la **copia marcada ya entregada** (JPEG Q95 4:4:4); nunca del original.
- A2. El atacante **no tiene la clave** (P1/P2).
- A3. Las plataformas se **simulan** con Pillow/OpenCV con parámetros aproximados (lado
  máximo + calidad). No se verificó contra el pipeline real de cada servicio. El test de
  plataformas reales existe pero **no tiene casos** (falta `testdata/real/manifest.json`).
- A4. Los ataques son **deterministas**: `noise` usa un RNG con semilla 0 creado al construir
  el ataque (secuencia distinta por foto, pero reproducible por corrida); `reupload_chain` usa
  semilla 2; `collage` semilla 1; `stegattack.gauss_noise`/`lsb_random` reinician semilla 0 en
  cada llamada (mismo patrón de ruido en todas las fotos).

### 4.2 Umbrales por tier

`THRESHOLDS` en `resilience/attacks.py` (no se modifican):

| Tier | Tasa mínima de extracción correcta | Significado |
|---|---|---|
| `must` | 95 % | Uso normal que la marca tiene que soportar |
| `should` | 80 % | Edición razonable; objetivo de la etapa |
| `info` | — | Se mide y reporta, no bloquea |

En **todos** los tiers, una sola acusación falsa hace fallar el test.

### 4.3 Catálogo de ataques implementados

#### Plataforma (`PLATFORM`)

| Id | Tier | Transformación |
|---|---|---|
| `whatsapp_standard` | must | lado ≤ 1600 → JPEG Q75 (4:2:0) |
| `whatsapp_hd` | must | lado ≤ 4096 → JPEG Q80 |
| `telegram_photo` | must | lado ≤ 2560 → JPEG Q87 |
| `instagram_feed_4x5` | must | recorte centrado a 4:5 → ancho ≤ 1080 → JPEG Q80 |
| `instagram_story_9x16` | should | recorte centrado a 9:16 → ancho ≤ 1080 → JPEG Q75 |
| `facebook` | must | lado ≤ 2048 → JPEG Q85 |
| `x_twitter` | must | lado ≤ 4096 → JPEG Q85 |
| `reddit_webp` | must | lado ≤ 1920 → WebP Q80 |
| `discord_webp` | must | lado ≤ 1600 → WebP Q75 |
| `phone_screenshot` | must | encaje en lienzo negro 1170×2532 (letterbox, sin agrandar) |
| `screenshot_then_whatsapp` | should | captura → WhatsApp estándar |
| `reupload_chain_5` | should | 5 × (JPEG Q∈[70,90) → escala 0.95) |

#### Atacante casual (`ATTACKER`)

| Grupo | Ids (tier) |
|---|---|
| Compresión | `jpeg_50` (must), `jpeg_30` (should) |
| Recorte | `crop_10` (must), `crop_25` (should), `crop_40` (info) — recorta esa fracción de cada dimensión, desplazado 1/3 |
| Geometría | `mirror` (must), `rotate_2`, `rotate_5` (should, bicúbica, sin expandir: esquinas negras), `rotate_90` (must, expandida), `perspective_3pct` (info) |
| Color/tono | `brightness_1.15`, `contrast_1.15`, `gamma_0.8`, `autocontrast` (should); `saturation_1.3`, `hue_shift_15`, `grayscale` (must); `equalize` (info); `insta_like_filter` (should: gamma, balance R/B, contraste, viñeta) |
| Filtros | `blur_1`, `median_3` (should); `sharpen` (must, unsharp 2/150/3); `noise_s4` (must, σ=4); `denoise_nlm` (info, NLM tras lado ≤ 2048) |
| Composición | `overlay_sticker_10` (should, rectángulo opaco 10 % del área); `collage_2x2` (info, imagen al 50 % sobre ruido + JPEG Q80) |
| Combinado | `crop_mirror_filter_jpeg` (should): crop 10 % → espejo → filtro tipo Instagram → JPEG Q75 |

#### Adversarial (`ADVERSARIAL`, todos `info`)

`jpeg_15`, `noise_s12`, `blur_2.5`, `downscale_640` (lado ≤ 640 → JPEG Q80),
`rewatermark_other_key` (re-inserción con clave y token aleatorios encima de la marca).

#### Pipeline de destrucción esteganográfica (`STEGATTACK`, `info`)

`resilience/stegattack.py`. Fases: 0 métricas, 1 sanitización, 2 espacial, 3 geométrica,
4 frecuencia. `run()` aplica cada paso y, si el SSIM contra la entrada cae por debajo de
`ssim_min`, **reintenta con intensidad × 0.6** (hasta 3 veces) o lo saltea.
En la suite se corre con `ssim_min = 0.90`.

| Perfil | Pasos (intensidad) |
|---|---|
| `steg_quick` | sanitize → ruido gaussiano (0.4, σ≈1.5) → JPEG (0.5, Q≈85) |
| `steg_robust` | sanitize → resample (0.6) → rotate_crop (0.5, ≈0.35°) → **dwt** (0.5) → JPEG (0.6, Q≈83) |
| `steg_extreme` | sanitize → resample (0.8) → rotate_crop (0.7) → elástica (0.6, ≈0.7 px) → **dwt** (0.7) → pasa-bajos FFT (0.5) → JPEG (0.7, Q≈81) |

Funciones disponibles pero fuera de los perfiles: `lsb_zero`, `lsb_random`, `median3`,
`gauss_blur`, `dct_quantize` (caja blanca sobre los coeficientes de la marca).

> **Advertencia (verificada):** `dwt_threshold` lanza `ValueError` (transpose con 4 ejes sobre
> un array de 3). `run()` captura la excepción y saltea el paso, así que **los perfiles
> `robust` y `extreme` hoy no aplican la DWT**. Sus resultados subestiman el ataque.

#### Colusión

`test_collusion`: k ∈ {2, 3, 5} copias de la misma foto con tokens distintos y la misma clave,
promediadas píxel a píxel (3 fotos del corpus).

---

## 5. Metodología de evaluación

### 5.1 Entorno

- Contenedor `locker-poc` (`python:3.12-slim`, `numpy`, `scipy`, `pillow`, `reedsolo`,
  `opencv-python-headless`, `pytest`). El código se monta con `-v`.
- Corpus: **45 fotos reales** en `testdata/photos` (no versionadas). Tamaños variados; las de
  2080×1170 son las más difíciles para la sync.
- Clave de test: `LOCKER_TEST_KEY` o `0x11 × 32` por defecto (la misma que usa `tools/sweep.py`).
- Para cada foto del corpus se genera **un token nuevo** por sesión, se marca y se codifica a
  JPEG Q95 4:4:4 (`conftest.corpus`). Los ataques se aplican sobre esa versión decodificada.

### 5.2 Tests unitarios y de mensaje (`tests/test_message.py`)

Contexto: imagen **sintética** 1600×1200 (senos suaves + ruido σ=6 + blur 1.2), clave `"k"×32`,
round-trip por JPEG Q95, extracción **directa**.

| Test | Qué verifica |
|---|---|
| `test_roundtrip_bytes` | Mensajes vacío, 1 byte, token, UTF-8 con emoji, 64 bytes binarios |
| `test_roundtrip_json` | Payload JSON se recupera idéntico |
| `test_too_large_raises` | `capacity + 1` bytes → `ValueError` |
| `test_capacity_boundary_fits` | Exactamente `capacity` bytes se recuperan |
| `test_repetition_decreases_with_size` | La repetición por bit baja al crecer el mensaje |
| `test_wrong_key_invalid` | Otra clave → `valid = False` |
| `test_entry_points` | CLIs `protect` y `verify` de punta a punta (exit code 0, mensaje correcto) |

### 5.3 Tests de resiliencia (`tests/test_resilience.py`)

Contexto: corpus de 45 fotos, extracción **ciega**, reporte en `reports/resilience.{csv,md}`.

| Test | Contexto | Criterio |
|---|---|---|
| `test_imperceptibility` | PSNR(original, marcada tras JPEG Q95) en todo el corpus | mínimo ≥ 42 dB |
| `test_no_false_positives` | (a) originales sin marcar con `extract_blind`; (b) marcadas con **otra clave**, con `extract` directo | nunca `valid` |
| `test_attack[*]` | 47 ataques de `ATTACKS` × 45 fotos; guarda una muestra por ataque en `reports/samples` | por imagen: `message ∈ {None, token}`; por ataque: tasa ≥ umbral del tier |
| `test_collusion[k]` | k ∈ {2,3,5}, 3 fotos, promedio de copias | nunca un token fuera de los colusores; tasa informativa |
| `test_real_platform[*]` | Archivos realmente descargados de plataformas (`testdata/real/manifest.json`) | token exacto (must). **Hoy sin casos** |

### 5.4 Tests de la herramienta de ataque (`tests/test_stegattack.py`)

Contexto: imagen **sintética** 800×600 con ruido σ=8, clave de test. Perspectiva **opuesta**:
verifica que la herramienta de ataque funciona.

| Test | Qué verifica | Estado |
|---|---|---|
| `test_pipeline_breaks_watermark[quick/robust/extreme]` | Que cada perfil **rompa** la marca | **Falla** (la marca sobrevive) — preexistente |
| `test_pipeline_preserves_quality` | Perfil robust con SSIM ≥ 0.95 y PSNR ≥ 30 dB | Pasa |
| `test_sanitize_is_lossless` | Sanitización no cambia píxeles | Pasa |
| `test_individual_attacks` | Cada función preserva forma y `dtype` | **Falla** por el bug de `dwt_threshold` — preexistente |
| `test_ssim_and_psnr_metrics` | Cordura de las métricas | Pasa |
| `test_pipeline_result_metadata` | Registro de métricas por paso | Pasa |

Corrida verificada: `pytest tests/test_stegattack.py tests/test_message.py` → **15 passed, 4 failed**
(los 4 de arriba). Por regla del proyecto, estos fallos no se corrigen desde el lado de la marca.

### 5.5 Herramientas exploratorias (sin pass/fail)

| Herramienta | Contexto | Salida |
|---|---|---|
| `tools/sweep.py` | N fotos, ataques elegidos, extracción directa o `--blind`, overrides de `Config` | Por foto: `1` ok · `0` retícula detectada pero decodificación fallida · `-` retícula no detectada; PSNR mín/medio y tiempo máximo de extracción |
| `resilience/capacity.py` | Clave y mensaje **aleatorios por prueba**, tamaños 8…1024 bytes, `min_repeat = 1` | `reports/capacity.{csv,md}`: éxito y `ecc_used` por tamaño × ataque, conteo de decodificaciones erróneas (`WRONG`) |
| `stegattack` CLI | Una imagen, un perfil, `--ssim-min` | Imagen atacada + SSIM/PSNR por paso |

---

## 6. Reglas de evaluación (invariantes)

1. **Cero acusaciones falsas**, en cualquier tier. Un solo caso es bug crítico; no se relaja
   `TAG_LEN` ni el chequeo de MAC.
2. **PSNR mínimo ≥ 42 dB.** Cualquier cambio que lo baje se descarta.
3. No se modifican `THRESHOLDS` ni se debilitan tests.
4. Un parámetro por vez; cada experimento se registra en la bitácora de `HANDOFF.md` §9.

---

## 7. Resultados

Última corrida **completa** disponible: `reports/resilience_2026-12-18.md` (45 fotos).
No está garantizado que corresponda exactamente al código actual (hubo cambios posteriores en
`sync.py`); hay que regenerarla antes de citar estos números como definitivos.

### 7.1 Calidad

PSNR mínimo: **43.5 dB** (≥ 42, pasa).

### 7.2 Fallos contra umbral

| Ataque | Tier | Tasa | Umbral | Causa diagnosticada |
|---|---|---|---|---|
| `instagram_feed_4x5` | must | 67 % | 95 % | Recorte + reescalado: sync geométrica |
| `crop_10` | must | 87 % | 95 % | Recorte: sync |
| `rotate_2` | should | 76 % | 80 % | Rotación: sync |
| `rotate_5` | should | 78 % | 80 % | Rotación: sync |
| `crop_mirror_filter_jpeg` | should | 60 % | 80 % | Combina recorte, espejo, filtro y JPEG |

Todo el resto de `must` y `should` pasa, incluidos todos los JPEG/WebP de plataforma,
capturas, color, filtros, ruido, sharpen, overlay y `reupload_chain_5` (98 %).

### 7.3 Informativos destacados

| Ataque | Tasa | Lectura |
|---|---|---|
| `denoise_nlm` | 100 % | Resuelto por el dither `±Δ/4` |
| `noise_s12` / `blur_2.5` / `jpeg_15` | 100 % / 87 % / 58 % | Margen amplio frente a degradación fuerte |
| `equalize` | 87 % | — |
| `crop_40` | 44 % | Límite de la sync con recortes grandes |
| `perspective_3pct` | 18 % | Fuera del modelo afín (P9) |
| `collage_2x2` / `downscale_640` | 0 % | Escala 0.5 / pérdida de resolución por debajo del período útil |
| `rewatermark_other_key` | 0 % | Una segunda marca QIM sobre los mismos coeficientes pisa la primera |
| Colusión k = 2, 3, 5 | 0 % | No se recupera ningún colusor, pero tampoco se acusa a un inocente |
| `steg_quick` / `steg_robust` / `steg_extreme` | 100 % / 100 % / 93 % | Corrida parcial posterior. **Sin DWT** en robust/extreme (§4.3) |

### 7.4 Capacidad vs robustez (`reports/capacity.md`, 1 foto, 3 pruebas por celda)

- Hasta 256 bytes el mensaje sobrevive a todos los ataques medidos salvo `discord_webp`.
- `discord_webp` falla desde 32 bytes. Esa corrida usa `min_repeat = 1` y es **anterior** o
  de fecha desconocida respecto del fix de dither; hay que repetirla.
- Desde 512 bytes (≤ 9 repeticiones por bit) empiezan a fallar WhatsApp, captura y re-subidas.
- El token de producción (8 bytes) tiene un margen de repetición de ~2 órdenes de magnitud.

---

## 8. Limitaciones y amenazas a la validez

1. **Bug en `stegattack.dwt_threshold`**: el paso DWT nunca se aplica en los perfiles (§4.3).
2. **`stegattack.jpeg_recompress`** codifica RGB como si fuera BGR: la luma que cuantiza el
   JPEG no es exactamente la de la marca → ataque algo más débil de lo nominal.
3. **Semillas fijas** en ruido y LSB: subestiman la varianza entre fotos.
4. **`run()` solo baja la intensidad**: no modela a un atacante que la sube hasta agotar el
   presupuesto de calidad.
5. **`test_no_false_positives` con otra clave usa `extract` directo**, no `extract_blind`;
   no cubre falsos positivos a través de la sync con clave equivocada.
6. **Plataformas simuladas**, no reales (A3); `test_real_platform` está vacío.
7. **Corpus de 45 fotos** de un solo origen; la sync depende del contenido (P8).
8. **Capacidad** medida con 1 foto y `min_repeat = 1`.
9. **Resultados posiblemente desfasados** respecto del código actual (§7).
10. **Ataques conocidos sin cubrir**: transplante (H6), re-cuantización de caja blanca (H7),
    regeneración generativa, deformaciones locales (elástica con período corto, perspectiva).
11. **Sin registro de ventas ni verificación de contenido** (P4): hoy un transplante exitoso
    llevaría a una atribución incorrecta si se confiara solo en el token.

---

## 9. Trabajo planificado (no implementado)

Detallado en `ESTRATEGIA_RESISTENCIA.md`. Nada de esto existe todavía en el código.

| Nivel | Pregunta | Contexto previsto |
|---|---|---|
| A | ¿Dónde está el punto de quiebre de cada ataque aislado y cuánto cuesta en calidad? | Barrido en parámetros físicos; zonas verde/amarilla/roja con `BUDGET_STRICT` (SSIM ≥ 0.95, PSNR ≥ 35) y `BUDGET_LOOSE` (0.90 / 30) |
| A.1 | ¿Algo depende de metadatos? | EXIF/ICC/XMP, chunks PNG, bytes tras `FFD9`, orientación EXIF 6 → 100 % esperado |
| B | ¿Sobreviven las cadenas de un sanitizador real? | `chain_prod` (must), `chain_prod_webp` (must), `chain_robust`, `chain_robust_webp`, `chain_deep_classic` (should) |
| C | ¿Hay sinergias destructivas entre dominios? | 5 × 5 × 5 = 125 cadenas espacial × geométrico × frecuencia |
| D | ¿El orden "estructura → geometría → frecuencia" es el peor caso? | Todas las permutaciones de `chain_prod` y `chain_robust` |
| E | ¿Cuántas pasadas aguanta? | `gen_prod` k ≤ 10, `gen_robust` k ≤ 5, `gen_social` k ≤ 3 |
| F | ¿Sobrevive al atacante que agota el presupuesto? | Búsqueda binaria de la intensidad máxima dentro del presupuesto |
| G | ¿Dónde está el límite frente a IA? | DnCNN/Restormer, VAE de SD, difusión img2img; entorno GPU aparte, solo reporte |
| H | ¿Se puede incriminar a otro comprador por transplante? | `forge_transplant*` (info) + `forge_flow` (must: nunca `ATTRIBUTED`) |
| Forense | ¿El contenido filtrado es la imagen de esa venta? | `registry.py` (SQLite token → venta), `forensics.py` (pHash + ORB/homografía), veredictos `NO_MARK` / `ATTRIBUTED` / `FORGERY_SUSPECTED` / `UNKNOWN_TOKEN` |

Próximos pasos técnicos sobre la marca (de `HANDOFF.md` §6): mejorar la detección de retícula
en fotos texturadas, refinamiento de la alineación y, si el PSNR lo permite, `step` 17–18.

---

## Apéndice A. Parámetros efectivos

| Parámetro | Valor | Archivo |
|---|---|---|
| `Config.step` (Δ) | 16 | `locker/image_wm.py` |
| `Config.work_long_side` | 1024 | `locker/image_wm.py` |
| `Config.min_repeat` | 20 | `locker/image_wm.py` |
| `Config.coeffs` | (1,4) (2,3) (3,2) (4,1) (2,2) (3,3) | `locker/image_wm.py` |
| `Config.tile` | 24 (período 192 px) | `locker/image_wm.py` |
| `TOKEN_LEN` / `TAG_LEN` | 8 / 4 bytes | `locker/image_wm.py` |
| `HEADER_FRACTION` / `PILOT_FRACTION` | 0.1 / 0.1 | `locker/image_wm.py` |
| Dither | {Δ/4, 3Δ/4} | `locker/image_wm.py` |
| `ANALYSIS_SIDE` / `SEARCH_SIDE` | 1024 / 512 | `locker/sync.py` |
| `MIN_Z` / `MIN_LOCK` | 8.0 / 6.0 | `locker/sync.py` |
| `MIN_SCALE` / `MAX_CANON` | 0.3 / 3000 | `locker/sync.py` |
| `tries` | 3 | `locker/sync.py` |
| Salida | JPEG Q95, 4:4:4 | `locker/image_wm.py` |

## Apéndice B. Comandos de reproducción

```powershell
# Tests rápidos (esperado: 4 fallos preexistentes en test_stegattack)
docker run --rm -v "${PWD}:/app" -w /app locker-poc pytest tests -q -p no:cacheprovider --ignore=tests/test_resilience.py

# Suite de resiliencia completa (~20 min)
docker run --rm -v "${PWD}:/app" -w /app locker-poc pytest tests/test_resilience.py -q -p no:cacheprovider

# Diagnóstico de sync
docker run --rm -v "${PWD}:/app" -w /app locker-poc python -m tools.sweep --blind --attacks none,crop_10,rotate_5,instagram_feed_4x5 --n 12

# Capacidad vs robustez
docker run --rm -v "${PWD}:/app" -w /app locker-poc python -m resilience.capacity testdata/photos
```
