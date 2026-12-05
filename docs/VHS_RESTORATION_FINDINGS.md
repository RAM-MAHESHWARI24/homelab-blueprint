# Legacy VHS-to-DVD Restoration Findings & Identity-Safe Pipeline

> Technical field report on restoring compressed PAL VHS-to-DVD transfers (`718×576`, 4:3, 25 fps, H.264) on an 8 GB VRAM GPU without distorting real human faces.

---

## 1. Executive Summary

When restoring irreplaceable family VHS footage that was previously digitized into an MP4/DVD container:

1. **Non-generative upscalers cannot invent missing optical resolution.** Analog VHS holds roughly ~240–300 lines of real horizontal detail. Once stretched into a 576p digital frame, single-frame CNNs (`span_fast`, `2xVHS2HD-RealPLKSR`, `4x_NMKD-Siax_200k`) preserve faces faithfully, yet produce only a subtle difference over clean mathematical scaling (`Spline36` + `Rec.601 → Rec.709`).
2. **Generative video diffusion (`SeedVR2-3B` / `7B-Sharp`) creates visible sharpness at the cost of facial identity.** Even with temporal consistency across 9+ consecutive frames, diffusion reconstructs missing high-frequency detail from learned priors—widening thin faces, shifting eye gaze, and altering facial hair when source detail is scarce.
3. **What actually delivers a clean, trustworthy improvement:**
   - Neutralizing the VHS purple/magenta highlight & midtone cast (`colorbalance` + mild `contrast`/`saturation`) while keeping shadows deep and skin warm.
   - Cropping VHS head-switching bars and ragged overscan borders (`702×560` active area → `1440×1080` square-pixel 4:3).
   - Removing 1-frame horizontal tape dropout streaks using a **streak-and-vertical-spike-constrained** temporal detector (running *before* any temporal denoiser).
   - Gentle temporal chroma shimmer reduction (`atadenoise`) and contrast-adaptive sharpening (`cas`).

---

## 2. Models & Pipelines Evaluated (8 GB VRAM Laptop GPU)

All benchmarks were executed on an NVIDIA RTX 3070 Laptop GPU (8 GB VRAM, 32 GB system RAM) against a 25.8 s (`643`-frame) `718×576` PAL test clip.

| Method / Model | Type | Peak VRAM | Throughput | Visual Sharpness Gain | Face Identity Safety | Verdict |
| :--- | :--- | :---: | :---: | :--- | :---: | :--- |
| **Tier 1 Archival (`FFmpeg`)** | Mathematical (`atadenoise` + `hqdn3d` + `zscale` Spline36 + `Rec.601→709`) | CPU only | Real-time | Removes border noise & color shift; soft edges remain | **100%** | Safe baseline |
| **`2xNomosUni_span_multijpg` @ 45%** | Tiny CNN/SPAN (4.5 MB, JPEG-oriented) | `< 1.5 GB` | Fast | Nearly indistinguishable from Tier 1 (55% original mix-back) | **100%** | Too weak |
| **`2xVHS2HD-RealPLKSR` @ 100%** | CNN/PLKSR trained for VHS→HD | `1.11 GB` | `~1.5–1.7 fps` | Smooths mild analog noise; keeps soft VHS edges | **100%** | Best safe SR base |
| **`4x_NMKD-Siax_200k` @ 85%** | ESRGAN-architecture live-action CNN | `4.60 GB` (`batch=1`) | `~0.74 fps` (`1.34 s/frame`) | Slightly crisper edges on high-contrast areas, minimal overall difference | **~99%** | Slow for small gain |
| **`SeedVR2-3B Q8_0` (`320×240` proxy → `720p`/`1080p`)** | 1-step temporal Video Diffusion (GGUF) | `4.92 GB` (12-block swap, `384 px` VAE decode tiles) | `~0.21–0.46 fps` | Dramatic perceptual sharpness, erases dropouts | **Fails** (altered jaw width, eye gaze, mustache) | **Rejected** |
| **`SeedVR2-7B-Sharp Q4_K_M`** | 7B 4-bit Diffusion (GGUF) | `4.76 GB` (32-block swap) | `~0.18 fps` | Softer micro-detail than `3B Q8_0` due to 4-bit quant | **Fails** (generative drift) | **Rejected** |
| **Faithful Restore (Final)** | Streak-only dropout repair + `2xVHS2HD` + `atadenoise` + `colorbalance` + `cas` | `~1.11 GB` | `~1.50 fps` | Cleanly removes purple/magenta cast, borders, shimmer & 1-frame scratches | **100%** | **Recommended** |

---

## 3. Key Technical Lessons Learned

### 3.1. Why Single-Frame CNNs Look Nearly Identical on 576p VHS Transfers
* Analog VHS stores ~240–300 real lines of luminance and far less chroma resolution. When digitized to `718×576`, every blurred edge spans **6–8 pixels**.
* Single-frame CNNs use small local receptive fields trained to sharpen 1–2 px degradation kernels. Faced with 8 px analog blur, they treat the blur as intentional smooth shading and output `1440×1080` with the same underlying softness.
* **Best source rule:** Whenever original physical tapes or uncompressed captures exist, re-capturing with a Time Base Corrector (TBC) and lossless codecs beats any software restoration applied to a compressed H.264 transfer.

### 3.2. Why Generative Diffusion (`SeedVR2`) Is Unsafe for Family Archives
* Feeding a downscaled `320×240` proxy into `SeedVR2-3B Q8_0` with `384 px` VAE decode tiles and BlockSwap (`12/32` blocks) fits comfortably inside 8 GB VRAM without Windows WDDM shared-memory spill (whereas `1024 px` decode tiles overflowed by `0.50 GB` and slowed Phase 3 by >6×).
* However, because ~240p VHS lacks true sub-pixel facial geometry, the diffusion transformer reconstructs missing features using its training prior—widening thin faces and subtly changing expressions and eyes.
* **Rule for archival family media:** Never use generative restoration (`SeedVR2`, `CodeFormer`, `GFPGAN`, `Remini`, or cloud "face enhancers") when preserving exact likeness is non-negotiable.

### 3.3. Fixing False Positives in 1-Frame Tape Dropout Repair
A naive 3-frame temporal outlier detector (`|Yc - Yp| > 0.12` and `|Yc - Yn| > 0.12` with `|Yp - Yn| < 0.05` dilated by a `3×5` kernel) triggered on **`11.29%` of all pixels** during quick head turns, creating ghostly double-edges across moving eyes and mouths.

Restricting the detector strictly to the physical signature of VHS head-switching/tape dropouts reduced touched pixels to **`0.0127%`–`0.0132%`** with zero face artifacts:
1. **Higher luma spike threshold:** `|Yc - Yp| > 0.16` and `|Yc - Yn| > 0.16` in the same sign while `|Yp - Yn| < 0.06`.
2. **Vertical scanline spike check:** Pixel must also differ in the same direction from scanlines `±2` rows above and below in the *same* frame (`|Yc - Y±2| > 0.10`), excluding smooth moving cheeks/edges.
3. **Horizontal streak morphology:** Keep pixels only where `>= 6` flagged pixels appear inside a `13 px` horizontal window, followed by horizontal-only (`1×5`) dilation.
4. **Filter ordering matters:** Run dropout repair **before** temporal denoising (`atadenoise`); running `atadenoise` first attenuates single-frame spikes and lets faint dark streaks slip past the detector.

### 3.4. Color Cast & Aspect Ratio Handling (PAL 4:3)
* **Aspect ratio:** Coded `718×576` PAL transfers carry `SAR 16:15` (`DAR ~4:3`). Cropping `702×560` (`x=8, y=4`) trims the ragged borders and bottom head-switching noise while preserving `4:3` (`748.8×560` display → `1440×1080` square pixels).
* **Color matrix:** Legacy SD rips use `Rec.601` (`smpte170m` / `bt470bg`). Explicitly converting `bt601 → bt709` during decode and tagging output metadata as `bt709` prevents subtle red/green shifts in modern HD players.
* **Purple/magenta cast cleanup:** Rather than shifting shadow black levels (which turns dark indoor backgrounds muddy gray), neutralizing midtone/highlight magenta via `colorbalance` (`gm=0.04, gh=0.06, rm=-0.02, rh=-0.03, bm=-0.01, bh=-0.02`) paired with `eq=gamma=1.00:contrast=1.04:saturation=0.96` preserves deep blacks and warm skin tones while cleaning blown-out highlights.

---

## 4. Recommended Reference FFmpeg / Python Chain

For archival safety without generative distortion:

1. **Decode (`FFmpeg`):** Crop `702×560` → `zscale` (`bt601` → `bt709`) → full-range RGB24 pipe.
2. **Repair (`PyTorch`):** Horizontal-streak + vertical-spike 1-frame dropout replacement using the average of `prev` and `next` frames.
3. **Upscale (`PyTorch` + `spandrel`):** `2xVHS2HD-RealPLKSR` in FP16/BF16 autocast → area downscale to `1440×1080`.
4. **Polish & Encode (`FFmpeg`):** `atadenoise` (light temporal shimmer/chroma cleanup) → `colorbalance` + `eq` → `cas=strength=0.35` → `libx264` (`-crf 16 -preset slow -pix_fmt yuv420p`, `bt709` flags) + `-c:a copy`.

---

## 5. Reference Scripts & Related Documentation

* **[VHS Restoration Workstation Toolkit](../tools/vhs-restoration/README.md)** — Sanitized Python and PowerShell scripts (`faithful_restore.py`, `restore_worker.py`, `run_faithful.ps1`, `run_cnn.ps1`, and the experimental `run_seedvr2.ps1`).
* **[Documentation Hub](README.md)** — Full Diátaxis index for the Homelab Blueprint repository.
* **[Noodle Gallery & Immich Architecture Guide](NOODLE_GALLERY_AND_IMMICH_GUIDE.md)** — Self-hosted photo and video library archiving.
* **[Hardware Acceleration (VAAPI & Intel QuickSync)](HARDWARE_ACCELERATION_VAAPI_QSV.md)** — Server-side transcoding and direct-play configuration.
