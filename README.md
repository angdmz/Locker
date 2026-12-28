# Locker: marca de agua forense ciega para imágenes vendidas

**Técnicas de protección, modelo de amenaza, ataques, estrategia de resistencia y metodología de evaluación**

Estado del código descripto: `HEAD` del repositorio a dic. 2026.
Todo lo que figura como "planificado" **no está implementado**; se marca explícitamente.
El trabajo pendiente está en `HANDOFF.md`.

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
por promedio, sobre un corpus de 45 fotos. En la última corrida completa pasan todos los tests
`must` y `should`; los fallos remanentes son del tier `info` (recortes grandes, perspectiva,
collage, reducción fuerte, colusión). No se observó ninguna acusación falsa.

### Uso rápido

```powershell
docker build -t locker-poc .

# Tests rápidos (esperado: todos pasan)
docker run --rm -v "${PWD}:/app" -w /app locker-poc pytest tests -q -p no:cacheprovider --ignore=tests/test_resilience.py

# Suite de resiliencia completa (~20 min)
docker run --rm -v "${PWD}:/app" -w /app locker-poc pytest tests/test_resilience.py -q -p no:cacheprovider

# Diagnóstico de sync
docker run --rm -v "${PWD}:/app" -w /app locker-poc python -m tools.sweep --blind --attacks none,crop_10,rotate_5,instagram_feed_4x5 --n 12

# Capacidad vs robustez
docker run --rm -v "${PWD}:/app" -w /app locker-poc python -m resilience.capacity testdata/photos --n 6
```

`docker build` solo hace falta si cambia `requirements.txt` (el código se monta con `-v`).

---

## 1. Contexto y modelo de responsabilidad

- Una creadora vende imágenes. **Cada venta genera una copia con un token distinto**
  (`new_token()`, 8 bytes de `secrets`).
- El comprador es **responsable de su copia**: si la copia de B aparece filtrada, B responde,
  la haya publicado B o un tercero. Que un tercero C filtre la copia de B **no** es una
  acusación falsa.
- Lo que hay que evitar son dos cosas:
  1. Atribuirle a B un token que B nunca recibió (marca rota que decodifica a otro token).
     Lo frena el MAC (§3.3).
  2. Atribuirle a B **contenido que B no compró** (imagen Y con el token de B transplantado).
     El MAC **no** lo frena, porque la marca es genuina. Esto se cubre con el nivel H (§7.4) y
     con la verificación forense (§7.5).
- La conclusión forense correcta no es "el token dice B" sino **"esta imagen es la copia de la
  venta *n* (comprador B, imagen X)"**, y eso exige que el contenido filtrado coincida con X.
- **Invariante de granularidad: un token por venta, nunca por comprador.**
  - Con un token por comprador, si B compró X e Y, un transplante de la marca de `X_B` sobre Y
    es **indetectable**: el registro dice "B" y B sí compró Y.
  - Con un token por venta, el token de `X_B` apunta a la venta "B, X". Si aparece sobre Y, la
    coincidencia de contenido falla y el veredicto es `FORGERY_SUSPECTED`.
  - Así, para incriminar a B hace falta la copia de B **de la misma imagen**, y en ese caso B ya
    es responsable por el modelo de negocio.
  - Cuanto más granular, mejor. Si una venta admite varias descargas o formatos, cada entrega
    puede llevar su propio token (tabla `deliveries`: `token` → `sale_id`).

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
| P12 | Un atacante "casual" o una plataforma no pueden degradar la imagen arbitrariamente: existe un presupuesto de calidad aceptable (§4.3). |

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
  hacia 0, el error resultante es aleatorio y no sesgado. Con dither uniforme y mosaico
  periódico, todas las copias de un bit compartían dither y se equivocaban en la misma
  dirección (el BER crudo era igual con `tile=32` y `tile=128`, pero el BER después de votar
  subía de 0 % a 7–12 % con `tile=32`):

  | dither | tile | discord_webp | denoise_nlm | jpeg_30 | PSNR min |
  |---|---|---|---|---|---|
  | aleatorio | 32 | 8/16 | 3/16 | 15/16 | 43.4 |
  | **±Δ/4** | **32** | **16/16** | **16/16** | **16/16** | **43.5** |
  | aleatorio | 128 | 15/16 | 13/16 | 16/16 | 43.4 |

  Efecto colateral: con `d ∈ {4, 12}`, `exp(2πi·d/(Δ/2)) = −1` siempre, y la sync pierde su
  referencia de fase. Por eso existen los **pilotos** (§3.4).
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

- Un piloto marcado cumple `c' = d + Δ·k`, entonces `exp(2πi·c'/Δ) = exp(2πi·d/Δ) = ±i`
  según el dither: es una referencia conocida para ubicar el mosaico.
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
   4. Si **no** hay retícula (o `_refine_lattice` la rechaza): `_scale_search` sobre un recorte
      central de 512 px: 60 escalas en [0.6, 1.6] sin rotación; si no traba, ángulos de −7.5° a
      7.5° (paso 0.25°) a escala 1; si tampoco, 8 escalas × 8 ángulos (±1…7°). Cada prueba evalúa
      la imagen y su espejo horizontal; los refinamientos usan solo la orientación ganadora.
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
| H1 | Frecuencias medias + `step = 16` sobreviven a JPEG ≥ Q50 y WebP ≥ Q75 tras reescalado. | Confirmada en corpus (§8) |
| H2 | La repetición masiva + voto blando compensan recortes y overlays locales. | Confirmada para `overlay_sticker_10`, parcial para crops |
| H3 | El mosaico periódico es detectable por ACF en la mayoría de las fotos. | **Parcial**: falla en fotos muy texturadas (z-score 2–5); se agregó la búsqueda de escala como respaldo |
| H4 | Dither `±Δ/4` elimina el sesgo de los errores correlacionados por el mosaico. | Confirmada (tabla de §3.2) |
| H5 | El promedio de copias con tokens distintos (colusión) no produce un token inocente. | Confirmada en los tests de colusión (0 tokens inocentes); tampoco recupera a ningún colusor |
| H6 | Como layout y dither dependen solo de la clave (no de la imagen), el residuo `c mod Δ` de una copia marcada revela `d + b·Δ/2` sin la clave, y un solo mosaico alcanza para **transplantar** la marca a otra imagen. | **No medida** (nivel H, §7.4) |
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
| **Atacante con presupuesto** | Conoce el esquema, no la clave | Borrar la marca subiendo la intensidad hasta el límite del presupuesto | `BUDGET_STRICT` / `BUDGET_LOOSE` (§4.3) | **Planificado** (niveles A–F, §7.2) |
| **Colusión** | Tiene k copias de la misma imagen con tokens distintos | Producir una copia sin marca o con marca ajena | — | `test_collusion` |
| **Re-marcado** | Conoce el esquema | Superponer otra marca con otra clave | — | `rewatermark_other_key` |
| **Falsificador por transplante** | Conoce `Config`, tiene una copia de otro comprador | Incriminar a otro comprador | — | **Planificado** (nivel H, §7.4) |
| **Generativo / IA** | — | Regenerar la imagen (VAE, difusión, denoiser neuronal) | — | **Planificado** (nivel G, §7.3), fuera de alcance actual |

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

### 4.3 Presupuesto de calidad del atacante y zonas

Frente a un **adversario motivado**, la pregunta "¿sobrevive la marca?" no alcanza. La
pregunta correcta es:

> **¿Existe un ataque (o cadena) que borre la marca dejando la imagen por encima del
> presupuesto de calidad?**

Si existe, es una **vulnerabilidad**. Si borrar la marca obliga a bajar de ese presupuesto,
el atacante "paga" con calidad visible, y eso es aceptable.

El presupuesto se mide **contra la imagen marcada** (lo único que tiene el atacante), no contra
el original:

| Nombre | Condición | Uso |
|---|---|---|
| `BUDGET_STRICT` | SSIM ≥ 0.95 **y** PSNR ≥ 35 dB | Presupuesto principal |
| `BUDGET_LOOSE` | SSIM ≥ 0.90 **y** PSNR ≥ 30 dB | Atacante tolerante (`ssim_min=0.90` como en `STEGATTACK`) |

- SSIM: `stegattack.ssim` (luma, ventana gaussiana σ=1.5). Equivalente en espíritu a
  `skimage.metrics.structural_similarity` con `gaussian_weights=True`, pero **no idéntico**.
- PSNR: `stegattack.psnr`.
- Si un ataque cambia el tamaño (crop, reescalado final), el resultado se redimensiona al
  tamaño de la marcada con `cv2.INTER_AREA` **solo para medir calidad**. La extracción se hace
  sobre el resultado sin tocar.

Clasificación de cada celda (ataque × parámetro):

| Zona | Marca | Calidad | Interpretación |
|---|---|---|---|
| 🟢 Verde | sobrevive (tasa ≥ umbral del tier) | cualquiera | OK |
| 🟡 Amarilla | destruida | **bajo** el presupuesto | Aceptable: el atacante degradó la imagen |
| 🔴 Roja | destruida | **dentro** del presupuesto | **Vulnerabilidad**: hay que reportarla |

Objetivo: **cero celdas rojas en tier `must`** con `BUDGET_STRICT`. Las rojas en `info` se
documentan como límite conocido.

### 4.4 Catálogo de ataques implementados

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

> **Nota:** hasta dic. 2026 `dwt_threshold` lanzaba `ValueError` y `run()` salteaba el paso DWT.
> Está corregido (Haar de 1 nivel sobre luma, `_haar_dwt_threshold_luma`, admite lados impares)
> y cubierto por `test_dwt_threshold_perfect_reconstruction` y `test_dwt_step_is_applied`.
> Las tasas `steg_*` de §8.3 se midieron **después** del arreglo (DWT activo, 45 fotos).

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
| `test_no_false_positives_blind_other_key` | Marcadas con **otra clave**, con `extract_blind` (pasa por la sync y el respaldo) | nunca `valid`, `message = None` |
| `test_attack[*]` | 47 ataques de `ATTACKS` × 45 fotos; guarda una muestra por ataque en `reports/samples` | por imagen: `message ∈ {None, token}`; por ataque: tasa ≥ umbral del tier |
| `test_collusion[k]` | k ∈ {2,3,5}, 3 fotos, promedio de copias | nunca un token fuera de los colusores; tasa informativa |
| `test_real_platform[*]` | Archivos realmente descargados de plataformas (`testdata/real/manifest.json`) | token exacto (must). **Hoy sin casos** |

### 5.4 Tests de la herramienta de ataque (`tests/test_stegattack.py`)

Contexto: imagen **sintética** 800×600 con ruido σ=8, clave de test. Verifica que la
herramienta de ataque funciona y que la marca sobrevive a sus perfiles. Todos pasan.

| Test | Qué verifica |
|---|---|
| `test_watermark_survives_pipeline[quick/robust/extreme]` | Que la marca **sobreviva** a cada perfil con `ssim_min = 0.90` (token exacto) |
| `test_pipeline_preserves_quality` | Perfil robust con SSIM ≥ 0.95 y PSNR ≥ 30 dB |
| `test_sanitize_is_lossless` | Sanitización no cambia píxeles |
| `test_individual_attacks` | Cada función preserva forma y `dtype` |
| `test_dwt_threshold_perfect_reconstruction[par/impar]` | Bloques 2×2 constantes → salida = entrada (±1) |
| `test_dwt_step_is_applied[robust/extreme]` | El paso DWT se ejecuta en los perfiles |
| `test_ssim_and_psnr_metrics` | Cordura de las métricas |
| `test_pipeline_result_metadata` | Registro de métricas por paso |

Antes, `test_pipeline_breaks_watermark` exigía que cada perfil **rompiera** la marca, lo que
contradice el objetivo del proyecto. Se invirtió a `test_watermark_survives_pipeline`.

### 5.5 Herramientas exploratorias (sin pass/fail)

| Herramienta | Contexto | Salida |
|---|---|---|
| `tools/sweep.py` | N fotos, ataques elegidos, extracción directa o `--blind`, overrides de `Config` | Por foto: `1` ok · `0` retícula detectada pero decodificación fallida · `-` retícula no detectada; PSNR mín/medio y tiempo máximo de extracción |
| `resilience/capacity.py` | Clave y mensaje **aleatorios por prueba**, tamaños 8…1024 bytes, `min_repeat = 1`, `--n` fotos espaciadas en el corpus | `reports/capacity.{csv,md}`: éxito y `ecc_used` por tamaño × ataque, conteo de decodificaciones erróneas (`WRONG`) |
| `stegattack` CLI | Una imagen, un perfil, `--ssim-min` | Imagen atacada + SSIM/PSNR por paso |

### 5.6 Métricas que se registran por celda

| Campo | Fuente | Para qué |
|---|---|---|
| `rate` | `r.message == token` sobre el corpus | Supervivencia |
| `false_acc` | `r.message not in (None, token)` | Invariante 1 (debe ser 0) |
| `confidence` | `ExtractResult.confidence` | Margen de la señal (cerca de 0 = a punto de fallar) |
| `ecc_used` | `ExtractResult.ecc_used` | Fracción de Reed-Solomon consumida (cerca de 1 = a punto de fallar) |
| `ssim`, `psnr` | `stegattack.ssim/psnr` vs marcada | Costo visual del ataque |
| `zone` | §4.3 | Verde / amarilla / roja |
| `t_extract` | `time.time()` | Detectar regresiones de tiempo (`extract max` > 15 s es un problema) |

`confidence` y `ecc_used` son **indicadores tempranos**: si una celda pasa al 100 % pero con
`ecc_used` ≈ 0.9, va a caer con la próxima variación del ataque.

---

## 6. Reglas de evaluación (invariantes)

1. **Cero acusaciones falsas**, en cualquier tier: `extract_blind(...).message in (None, token)`.
   Un solo caso es bug crítico; no se relaja `TAG_LEN` ni el chequeo de MAC.
2. **PSNR mínimo ≥ 42 dB** (`test_imperceptibility`). Cualquier cambio que lo baje se descarta.
3. No se modifican `THRESHOLDS` ni se debilitan tests.
4. `tests/test_stegattack.py` pasa completo; si alguno falla, es una regresión.
5. Un parámetro por vez; cada experimento se registra en la bitácora de `HANDOFF.md`.

---

## 7. Estrategia de resistencia

La suite actual (§5.3) mide ataques accidentales y puntuales con umbrales fijos. La estrategia
de resistencia agrega al **adversario motivado** con presupuesto de calidad (§4.3) y organiza
la evaluación en niveles. **Nada de esta sección está implementado todavía**, salvo lo marcado
con ✅; los pasos de implementación están en `HANDOFF.md`.

### 7.1 Inventario del pipeline de destrucción

Funciones de `resilience/stegattack.py` (firma `fn(img: np.ndarray, intensity: float)`):

| Fase | Operación del pipeline | Implementación actual | Estado |
|---|---|---|---|
| 0 | Línea base PSNR/SSIM | `psnr`, `ssim` | ✅ |
| 1 | Reconstruir desde píxeles | `sanitize` (round-trip PNG en memoria) | ⚠️ solo píxeles |
| 1 | Borrar EXIF/ICC/XMP, chunks PNG, datos al final del archivo | — | ❌ falta (a nivel archivo) |
| 2 | LSB zeroing / random 1–2 bits | `lsb_zero`, `lsb_random` | ✅ |
| 2 | Ruido gaussiano σ∈[1,3] | `gauss_noise` (σ = 0.5–3.0) | ⚠️ semilla fija `0` |
| 2 | Ruido uniforme | — | ❌ falta |
| 2 | Mediana k=3 / blur σ=0.5 | `median3`, `gauss_blur` (σ = 0.5–2.0) | ✅ |
| 3 | Reescalado 98 % → original | `resample` (solo reducción 0.5–3 %) | ⚠️ falta 102 % y Lanczos |
| 3 | Rotación 0.3–0.5° + recorte + reescalado | `rotate_crop` (0.1–0.6°) | ✅ |
| 3 | Deformación elástica < 1 px | `elastic` (0.3–1.0 px, período fijo w/3) | ✅ |
| 4 | JPEG Q∈[75,85] | `jpeg_recompress` (Q = 75–95) | ⚠️ codifica RGB como BGR (§9) |
| 4 | Wavelet soft-threshold LH/HL/HH | `dwt_threshold` (Haar 1 nivel, luma) | ✅ (sin `pywt`) |
| 4 | Pasa-bajos FFT | `fft_lowpass` | ✅ |
| 4 | WebP | `attacks.webp(q)` | ✅ (en `attacks.py`) |
| 4* | Re-cuantización de los coeficientes exactos de la marca | `dct_quantize` | ✅ (no está en ningún perfil) |
| 5 | CLAHE suave / jitter CIELAB | — | ❌ falta (clásico, solo `cv2`) |
| 5 | Denoiser neuronal (DnCNN / Restormer) | — | ❌ falta (requiere `torch`) |
| 5 | Purificación por difusión | — | ❌ falta (requiere `torch` + `diffusers`) |
| 5 | Regeneración por VAE | — | ❌ falta (requiere `diffusers`) |

### 7.2 Niveles A–F (ataques clásicos)

Cada nivel responde una pregunta distinta y van **en orden**: no tiene sentido analizar cadenas
sin conocer la respuesta a cada ataque aislado.

#### Nivel A: ataques aislados con barrido de intensidad

*¿A partir de qué intensidad cada ataque borra la marca, y cuánto cuesta en calidad?*
Barrido en **parámetros físicos**. Los valores en **negrita** son los del pipeline sugerido.

| Fase | Ataque | Barrido |
|---|---|---|
| 2 | `lsb_zero` / `lsb_random` | bits ∈ {**1**, **2**, 3} |
| 2 | `noise_gauss` | σ ∈ {**1**, **2**, **3**, 5, 8} |
| 2 | `noise_uniform` | amplitud ∈ {**2**, **4**, 6, 10} (±a) |
| 2 | `median` | k ∈ {**3**, 5} |
| 2 | `blur` | σ ∈ {**0.5**, 0.8, 1.2, 2.0} |
| 3 | `rescale_roundtrip` | f ∈ {**0.98**, 0.99, 1.01, **1.02**, 0.95, 1.05} × interp ∈ {cúbica, Lanczos} |
| 3 | `rotate_crop` | θ ∈ {0.1, **0.3**, **0.5**, 1.0}° |
| 3 | `elastic` | amplitud ∈ {0.3, 0.6, **0.9**, 1.5} px × período ∈ {w/3, w/8, 64 px} |
| 4 | `jpeg` | Q ∈ {95, 90, **85**, **80**, **75**, 60, 50} |
| 4 | `webp` | Q ∈ {90, **80**, 75, 60} |
| 4 | `dwt_threshold` | t ∈ {2, 4, **6**, 10, 16} |
| 4 | `fft_lowpass` | σ ∈ {0.15, 0.10, 0.06, 0.03} |
| 4* | `dct_quantize` (caja blanca) | qstep ∈ {20, 24, 32, 48, 64, 96} |
| 5 | `clahe` | clipLimit ∈ {1.0, 1.5, 2.0}, grilla 8×8, sobre L de CIELAB |
| 5 | `lab_jitter` | ΔL ∈ {±1, ±2}, Δa/Δb ∈ {±1, ±2} (campo suave, σ espacial 32 px) |

Salida: por ataque, `parámetro → rate, ssim, psnr, zone` y el **punto de quiebre** (parámetro
más suave con `rate < 0.5`). **Margen de seguridad** = SSIM en el punto de quiebre − 0.95:
negativo → la marca solo cae con la imagen ya degradada (bien); positivo → celda roja.

**A.1 Sanitización de metadatos** (tier `must`, debe dar 100 % porque la marca vive en
píxeles; detecta regresiones si `protect()` llega a agregar metadatos):
1. Salida de `wm.protect` + EXIF (orientación = 6) + ICC + XMP → re-construir desde píxeles → extraer.
2. Ídem como PNG con chunks `tEXt`, `zTXt`, `iTXt`.
3. JPEG con **bytes extra después de `FFD9`**.
4. Original con EXIF orientación = 6 → `protect` → atacante borra EXIF → extraer (verifica
   que `exif_transpose` deja la marca alineada con lo que ve el atacante).

#### Nivel B: cadenas recomendadas ("regla de oro": estructura → geometría → frecuencia)

*¿Sobrevive la marca a las cadenas que usaría un sanitizador real?*

| Id | Objetivo | Cadena | Tier |
|---|---|---|---|
| `chain_prod` | Uso general | `sanitize_file` → `rescale(0.99)` → `jpeg(85)` | **must** |
| `chain_prod_webp` | Variante WebP | `sanitize_file` → `rescale(0.99)` → `webp(80)` | **must** |
| `chain_robust` | Anti-esteganografía | `sanitize_file` → `rotate_crop(0.3°)` → `dwt(t=6)` → `jpeg(80)` | **should** |
| `chain_robust_webp` | Ídem con WebP | `sanitize_file` → `rotate_crop(0.3°)` → `dwt(t=6)` → `webp(80)` | **should** |
| `chain_deep_classic` | Anti-deep sin IA | `sanitize_file` → `elastic(0.9 px)` → `clahe(1.0)` → `jpeg(85)` | **should** |
| `chain_deep_ai` | Anti-deep con IA | `sanitize_file` → `elastic(0.9 px)` → `denoise_ai` | **info** (nivel G) |
| `steg_*` | Perfiles existentes | `stegattack.profiles()` | **info** ✅ |

Tiers: `chain_prod` equivale a una re-subida a una red social (si `whatsapp_standard` es `must`,
esta también). `chain_robust` depende de la sync de rotación: mientras `rotate_2` sea `should`,
no puede ser `must`. Todo lo generativo es `info`.

#### Nivel C: combinatoria entre dominios

*¿Hay alguna combinación de 3 dominios mucho peor que sus partes?*
Cadena `sanitize_file → S → G → F` con:

| Espacial (S) | Geométrico (G) | Frecuencia (F) |
|---|---|---|
| `none` | `none` | `none` |
| `lsb_random(2)` | `rescale(0.98, lanczos)` | `jpeg(80)` |
| `noise_gauss(2)` | `rescale(1.02, cúbica)` | `webp(80)` |
| `median(3)` | `rotate_crop(0.4°)` | `dwt(6)` |
| `blur(0.5)` | `elastic(0.9 px)` | `fft_lowpass(0.10)` |

5 × 5 × 5 = **125 cadenas** (incluye identidad, 12 singles y 48 pares). **Sinergia
destructiva**: `rate(cadena) < min(rate(S), rate(G), rate(F)) − 0.25`; esas pasan al nivel B.

#### Nivel D: sensibilidad al orden

*¿La regla de oro es el peor caso para esta marca?* Todas las permutaciones de los pasos de
`chain_prod` (2) y `chain_robust` (6). Hipótesis: con la geometría **al final**, la
interpolación difumina la grilla 8×8 de la JPEG y desplaza la marca, lo que puede ser peor.
El orden más destructivo se agrega al nivel B.

#### Nivel E: pérdida generacional

*¿Cuántas pasadas de una cadena suave aguanta la marca?*

| Id | Pasada | Repeticiones |
|---|---|---|
| `gen_prod` | `rescale(0.99)` → `jpeg(85)` | k ∈ {1, 2, 3, 5, 8, 10} |
| `gen_robust` | `rotate_crop(0.3°)` → `dwt(6)` → `jpeg(80)` | k ∈ {1, 2, 3, 5} |
| `gen_social` | `chain_prod` + `whatsapp_standard` | k ∈ {1, 2, 3} |

`rotate_crop` repetido acumula k·θ (k = 5 → 1.5°). Se registra SSIM/PSNR por pasada: interesa
el k donde la imagen sale del presupuesto vs el k donde muere la marca.

#### Nivel F: atacante con presupuesto (el test más importante)

*Si el atacante sube la intensidad lo máximo posible sin salir del presupuesto, ¿sobrevive?*
Búsqueda binaria (8 iteraciones) de la intensidad máxima `i*` que cumple `BUDGET_STRICT`,
extracción en `i*`, y lo mismo con `BUDGET_LOOSE`. `rate(i*) < umbral` = celda roja.
`stegattack.run(..., ssim_min=0.95)` es una aproximación, pero solo **baja** la intensidad.

### 7.3 Nivel G: ataques generativos / IA

*¿Cuál es el límite frente a purificación neuronal?* Entorno GPU separado, todo `info`.

| Ataque | Parámetros | Implementación sugerida |
|---|---|---|
| `denoise_ai` | DnCNN / Restormer, σ de entrada ∈ {5, 15, 25} | `torch` + pesos preentrenados |
| `vae_regen` | VAE de SD (`stabilityai/sd-vae-ft-mse`), encode → decode | `diffusers.AutoencoderKL` |
| `diffusion_purify` | img2img `strength` ∈ {0.05, 0.10, 0.15} | `diffusers.StableDiffusionImg2ImgPipeline`, prompt vacío |
| `kornia_aug` | jitter de color + afín < 1 px | `kornia.augmentation` |

- El reescalado a la resolución del modelo (p. ej. 512 px) es en sí un ataque: documentarlo.
- La difusión no es determinista: semilla fija y ≥ 3 semillas por imagen.
- Según la literatura, una marca QIM de baja amplitud (PSNR ≈ 43 dB) probablemente no
  sobreviva a `vae_regen` ni a `diffusion_purify`. El objetivo es **medir el límite**, no pasarlo.
- No tiene sentido encadenar ruido o LSB antes de un modelo generativo.

### 7.4 Nivel H: falsificación por transplante de marca

*¿Puede un comprador hacer que la filtración de una imagen que compró parezca hecha por otro?*

Escenario: B compró X (su copia `X_B` circula). A compró Y y quiere filtrarla sin que lo
atribuyan. A conoce `Config` pero **no** la clave. Ataque (QIM residual, H6):
1. Luma de `X_B` e `Y_A` a escala de trabajo; DCT 8×8; coeficientes `cfg.coeffs`.
2. El residuo `r = c mod step` de `X_B` contiene `dither + bit·step/2`, sin necesidad de clave.
3. Como el layout es periódico, un solo mosaico de `X_B` cubre toda Y: el bloque `(i, j)` de Y
   toma el residuo del bloque `(i mod tile, j mod tile)`.
4. Re-cuantizar `c_Y' = step·round((c_Y − r)/step) + r` (pisa además la marca de A) y subir el
   delta a resolución completa como `embed`.

| Id | Caso | Tier |
|---|---|---|
| `forge_transplant` | `X_B` → `Y_A`, sin ataque posterior | **info** (mide el ataque) |
| `forge_transplant_jpeg` | Ídem + `jpeg(85)` | **info** |
| `forge_transplant_crop` | `X_B` recortado al 50 % antes de leer residuos | **info** |
| `forge_flow` | Los tres anteriores por la verificación forense (§7.5) | **must**: **nunca** `ATTRIBUTED` a B |

El extractor puede ser engañado; el flujo forense completo, no. Transplantar sobre la **misma**
imagen no se prueba: requeriría la copia de B de X, y entonces B ya es responsable.

### 7.5 Verificación forense (registro + coincidencia de contenido)

- **Registro** (`sqlite3`): tablas `images` (`image_id`, `path_original`, `phash`,
  `created_at`) y `sales` (`token`, `buyer_id`, `image_id`, `sold_at`). No se mete un hash del
  contenido en el mensaje ni en el MAC: cualquier plataforma lo rompería y un transplante lo
  copiaría junto con el token.
- **Coincidencia de contenido** contra el original registrado: (1) pHash 64 bits en las 8
  orientaciones (robusto a JPEG, escala, color); (2) si no coincide, ORB + homografía RANSAC
  (cubre recortes, rotaciones y capturas). Umbrales iniciales a calibrar: pHash ≤ 10,
  ORB ≥ 25 inliers.
- **Veredicto**:

  | Extracción | `lookup(token)` | Contenido vs original | Veredicto |
  |---|---|---|---|
  | `None` | — | — | `NO_MARK` |
  | token válido | existe | **coincide** | `ATTRIBUTED` (comprador de esa venta) |
  | token válido | existe | **no coincide** | `FORGERY_SUSPECTED`: **no acusar**; sospechosos = compradores de la imagen filtrada |
  | token válido | **no existe** | — | `UNKNOWN_TOKEN`: posible clave filtrada o registro perdido |

  Dirección segura del error: si la coincidencia falla por un ataque fuerte, el veredicto cae
  a `FORGERY_SUSPECTED`, nunca a una acusación.

### 7.6 Matriz de aceptación

| Nivel | Qué | Dónde corre | Criterio |
|---|---|---|---|
| A.1 | Metadatos | pytest | 100 % (must) |
| A | Aislados, barrido | herramienta | Ninguna celda roja en los valores **en negrita** |
| B | Cadenas recomendadas | pytest | Tiers de la tabla (`must` 95 %, `should` 80 %) |
| C | Combinatoria 125 cadenas | herramienta | Sinergias destructivas → se promueven a B |
| D | Permutaciones de orden | herramienta | El peor orden queda en B |
| E | Pérdida generacional | herramienta | `gen_prod` k ≤ 3 → ≥ 95 %; reportar k de muerte |
| F | Atacante con presupuesto | herramienta | `rate(i*)` ≥ umbral para todos los ataques de fase 1–4 con `BUDGET_STRICT` |
| G | IA | entorno GPU | Solo reporte |
| H | Transplante | pytest | `forge_flow`: 0 `ATTRIBUTED` sobre contenido ajeno (must) |
| Forense | Coincidencia de contenido | pytest | Positivos ≥ tasa de extracción; 0 falsos positivos entre imágenes distintas |
| Todos | Invariantes §6 | ambos | 0 acusaciones falsas, siempre |

### 7.7 Cómo interpretar los resultados

| Observación | Lectura | Acción |
|---|---|---|
| Celda roja en `dct_quantize` | Esperable por Kerckhoffs: la clave protege el mensaje, no los coeficientes | Documentar; mitigación futura: coeficientes elegidos por clave |
| Rojas en `jpeg`/`webp` Q ≥ 75 | Regresión de robustez de frecuencia | Revisar dither (§3.2) y `step` |
| Rojas en `rotate_crop` / `rescale(1.02)` | La sync no detecta la transformación | `sweep.py --blind` + árbol de decisión de `HANDOFF.md` |
| `elastic` rojo con período corto, verde con w/3 | Rompe la asunción afín (P9) | Límite de diseño; documentar el período mínimo tolerado |
| `chain_x` mucho peor que sus pasos | Sinergia destructiva | Promover a nivel B; aislar el par con nivel C |
| Orden no-regla-de-oro peor | El atacante gana con otro orden | Agregar ese orden a nivel B |
| `conf` baja / `ecc` alta con 100 % | A punto de fallar | Amarillo preventivo |
| Cualquier acusación falsa | Bug crítico | Detener todo; revisar MAC/`TAG_LEN` (no relajar) |
| `forge_transplant` devuelve el token de B | Esperable (H6) | Documentar; lo que bloquea es `forge_flow` |
| `forge_flow` da `ATTRIBUTED` | La coincidencia aceptó una imagen ajena | Ajustar umbrales pHash/ORB; revisar fotos casi iguales |
| Positivos forenses < tasa de extracción | La coincidencia es más frágil que la marca | Revisar ORB antes de relajar umbrales |

---

## 8. Resultados

Última corrida **completa**: `reports/resilience_2026-12-28_1310.md` (45 fotos, código actual,
incluye `steg_*`; 2 h 1 min; log en `reports/suite_2026-12-28_1310.log`). Resultado: 52 passed,
1 skipped (`test_real_platform`, sin casos), sin acusaciones falsas.

### 8.1 Calidad

PSNR mínimo: **43.5 dB** (≥ 42, pasa).

### 8.2 Fallos contra umbral

Ninguno: pasan todos los `must` y `should`. Los más ajustados son `screenshot_then_whatsapp`
(93 %), `crop_10` y `crop_25` (96 %), `instagram_feed_4x5`, `rotate_2` y `rotate_5` (98 %).

`crop_mirror_filter_jpeg` pasó de 56 a **96 %** (umbral 80 %). La causa era que el respaldo de
sync (`_scale_search`) no probaba la imagen espejada. Respecto de la corrida del 2026-12-18:
`instagram_feed_4x5` 67 → 98 %, `crop_10` 87 → 96 %, `rotate_2` 76 → 98 %, `rotate_5` 78 → 98 %.
Los tokens son aleatorios por corrida: diferencias de 1–3 fotos (2–7 %) entre corridas son ruido.

### 8.3 Informativos destacados

| Ataque | Tasa | Lectura |
|---|---|---|
| `denoise_nlm` | 100 % | Resuelto por el dither `±Δ/4` |
| `noise_s12` / `blur_2.5` / `jpeg_15` | 98 % / 84 % / 69 % | Margen amplio frente a degradación fuerte |
| `equalize` | 87 % | — |
| `crop_40` | 47 % | Límite de la sync con recortes grandes |
| `perspective_3pct` | 22 % | Fuera del modelo afín (P9) |
| `collage_2x2` / `downscale_640` | 0 % | Escala 0.5 / pérdida de resolución por debajo del período útil |
| `rewatermark_other_key` | 0 % | Una segunda marca QIM sobre los mismos coeficientes pisa la primera |
| Colusión k = 2, 3, 5 | 0 % | No se recupera ningún colusor, pero tampoco se acusa a un inocente |
| `steg_quick` / `steg_robust` / `steg_extreme` | 100 % / 100 % / 93 % | Con DWT activo, 45 fotos, misma corrida que el resto. Confianza media 0.75 / 0.54 / 0.26 |

### 8.4 Capacidad vs robustez (`reports/capacity.md`, 2026-12-28, 6 fotos, 2 pruebas por celda)

Código actual (mosaico + dither), `min_repeat = 1`, `--n 6`. La corrida anterior (1 foto,
hasta 1024 bytes) era previa al mosaico y quedó en `reports/capacity_old_1photo.md`.

| bytes | reps/bit | none | whatsapp | instagram | discord_webp | screenshot | reupload_5 | jpeg_50 | crop_10 | mirror |
|---|---|---|---|---|---|---|---|---|---|---|
| 8 | 276 | 100 % | 100 % | 92 % | 100 % | 100 % | 100 % | 100 % | 83 % | 100 % |
| 32 | 102 | 100 % | 100 % | 83 % | 100 % | 92 % | 100 % | 100 % | 83 % | 100 % |
| 64 | 54 | 100 % | 100 % | 92 % | 83 % | 92 % | 100 % | 100 % | 83 % | 100 % |
| 128 | 28 | 100 % | 100 % | 92 % | **50 %** (ecc 0.93) | **67 %** | 100 % (ecc 0.45) | 100 % | 75 % | 100 % |

- **Tope duro de 213 bytes** (187 con `min_repeat = 20`), igual para todas las fotos: el payload
  tiene que entrar en un mosaico (2766 slots de mensaje). 256 bytes o más no entran.
- `discord_webp` ahora aguanta hasta 32 bytes al 100 % (antes del dither fallaba desde 32);
  cae desde 64 y es el ataque que limita la capacidad, junto con `screenshot_then_whatsapp`.
- El 83 % de `crop_10` es **una sola foto** (`707561360…`, 1206×2144) que falla con cualquier
  tamaño y también con `min_repeat = 20`: es sync, no capacidad (coincide con el 96 % de la
  suite). Lo de `instagram` (1 de 12 pruebas) no se reprodujo con clave fija: ruido de clave/token.
- El token de producción (8 bytes) tiene ~276 repeticiones por bit; hasta 32 bytes no hay
  pérdida atribuible al tamaño.

---

## 9. Limitaciones y amenazas a la validez

1. **Tokens aleatorios por corrida** en la suite: ±1–3 fotos de ruido entre corridas idénticas.
2. **`stegattack.jpeg_recompress`** pasa RGB a `cv2.imencode` (que espera BGR): la luma que
   cuantiza el JPEG no es exactamente la de la marca → ataque algo más débil de lo nominal.
3. **Semillas fijas** en ruido y LSB: subestiman la varianza entre fotos.
4. **`run()` solo baja la intensidad**: no modela a un atacante que la sube hasta agotar el
   presupuesto de calidad (nivel F).
5. ~~**`test_no_false_positives` con otra clave usa `extract` directo**~~. Cubierto por
   `test_no_false_positives_blind_other_key` (45 fotos, 0 falsos positivos). Sigue sin cubrirse
   otra clave sobre imágenes **atacadas**.
6. **Plataformas simuladas**, no reales (A3); `test_real_platform` está vacío.
7. **Corpus de 45 fotos** de un solo origen; la sync depende del contenido (P8).
8. **Capacidad** medida con 6 fotos y 2 pruebas por celda (`min_repeat = 1`): baja resolución
   estadística (cada prueba vale 8 %).
9. **Tiempo de `extract_blind`**: hasta ~13.5 s por imagen cuando se usa el respaldo de sync.
10. **Ataques conocidos sin cubrir**: transplante (H6), re-cuantización de caja blanca (H7),
    regeneración generativa, deformaciones locales (elástica con período corto, perspectiva).
11. **Sin registro de ventas ni verificación de contenido** (P4): hoy un transplante exitoso
    llevaría a una atribución incorrecta si se confiara solo en el token.

---

## Apéndice: parámetros efectivos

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