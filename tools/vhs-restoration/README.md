# Legacy VHS-to-DVD Restoration Toolkit

Workstation scripts (Windows/Linux + NVIDIA CUDA GPU + FFmpeg) for restoring compressed PAL VHS-to-DVD transfers (`718×576` 4:3, 25 fps, `Rec.601`).

> [!NOTE]
> Read **[VHS Restoration Findings](../../docs/VHS_RESTORATION_FINDINGS.md)** before running these scripts. Non-generative pipelines keep faces 100% authentic and clean up color casts, borders, shimmer, and 1-frame dropouts; generative diffusion (`SeedVR2`) is included only as a documented experiment and alters facial geometry when source detail is scarce.

---

## Script Inventory

| File | Role | Status |
| :--- | :--- | :--- |
| **[`faithful_restore.py`](faithful_restore.py)** | Identity-safe worker: horizontal-streak + vertical-spike 1-frame VHS dropout repair → `2xVHS2HD-RealPLKSR` → light `atadenoise` → magenta-cast `colorbalance` + `cas` → `1440×1080` 4:3 HD | **Recommended** |
| **[`run_faithful.ps1`](run_faithful.ps1)** | Windows PowerShell wrapper for `faithful_restore.py` with optional SSH/mounted-share fetch & upload | **Recommended** |
| **[`restore_worker.py`](restore_worker.py)** | Tier 1 (`FFmpeg` archival) and Tier 2 (`spandrel` CNN/Transformer: `vhs2hd`, `nmkd_siax`, `span_fast`, `swinir_*`) + 3-way comparison generator | **Benchmark / Helpers** |
| **[`run_cnn.ps1`](run_cnn.ps1)** | PowerShell bootstrapper that sets up portable FFmpeg + isolated CUDA `.venv` and invokes `restore_worker.py` | **Benchmark** |
| **[`run_seedvr2.ps1`](run_seedvr2.ps1)** | 8 GB VRAM streaming profile (`320×240` pre-clean + `BlockSwap` + `384 px` VAE decode tiles) for `ComfyUI-SeedVR2_VideoUpscaler` | **Experimental (Alters Faces)** |

---

## Quick Usage (Recommended Identity-Safe Pipeline)

### Direct Python (Windows or Linux with CUDA GPU + `ffmpeg` on `PATH`)
```bash
python faithful_restore.py \
  --input input.mp4 \
  --output restored_1080p.mp4 \
  --compare compare_orig_vs_faithful.mp4
```

### Windows PowerShell Wrapper (Auto-sets up `.venv` via `run_cnn.ps1` first if needed)
```powershell
# Local file
powershell -ExecutionPolicy Bypass -File ".\run_faithful.ps1" -InputFile "C:\path\to\clip.mp4"

# Optional: fetch from & upload to a homelab server over SSH
powershell -ExecutionPolicy Bypass -File ".\run_faithful.ps1" -InputFile "clip.mp4" -ServerAlias "homelab" -RemoteDir "media/restoration"
```

---

## References
* **[Legacy VHS-to-DVD Restoration Findings](../../docs/VHS_RESTORATION_FINDINGS.md)**
* **[Documentation Hub](../../docs/README.md)**
* **[Root Overview](../../README.md)**
