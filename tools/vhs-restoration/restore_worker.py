#!/usr/bin/env python3
"""
Non-Distorting VHS Video Restoration Worker (Tier 1 & Tier 2)
-----------------------------------------------------------------
Tier 1: 100% Zero-AI Archival Restoration (crop VHS noise + adaptive temporal
        denoising + Spline36 1440x1080 4:3 HD + exact Rec.601 -> Rec.709 color).
Tier 2: Non-Generative Pixel-Fidelity Neural SR (RealPLKSR / NMKD / SPAN /
        SwinIR PSNR -- NO GAN face swapping, NO diffusion hallucination) on
        NVIDIA CUDA GPU using full-frame FP16/BF16 batched inference
        (auto-tiling fallback on OOM) + Identity-Lock blend.

Streams frames directly through FFmpeg pipes (no giant temp PNG folders).
"""

import argparse
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

MODELS = {
    "vhs2hd": {
        "filename": "2xVHS2HD-RealPLKSR.pth",
        "url": "https://github.com/starinspace/StarinspaceUpscale/releases/download/Models/2xVHS2HD-RealPLKSR.pth",
        "desc": "2x VHS2HD RealPLKSR (Trained specifically for VHS->HD, ~20x faster than SwinIR)",
        "default_batch": 2,
        "pad_mult": 4,
    },
    "nmkd_siax": {
        "filename": "4x_NMKD-Siax_200k.pth",
        "url": "https://huggingface.co/uwg/upscaler/resolve/main/ESRGAN/4x_NMKD-Siax_200k.pth",
        "desc": "4x NMKD-Siax 200k (OpenModelDB live-action/portrait de-blurrer)",
        "default_batch": 1,
        "pad_mult": 4,
    },
    "span_fast": {
        "filename": "2xNomosUni_span_multijpg.pth",
        "url": "https://github.com/Phhofm/models/releases/download/2xNomosUni_span_multijpg/2xNomosUni_span_multijpg.pth",
        "desc": "2x NomosUni SPAN (Ultra-fast CNN/SPAN ~50-100x faster than SwinIR, 4.5 MB)",
        "default_batch": 4,
        "pad_mult": 4,
    },
    "swinir_light": {
        "filename": "002_lightweightSR_DIV2K_s64w8_SwinIR-S_x2.pth",
        "url": "https://github.com/JingyunLiang/SwinIR/releases/download/v0.0/002_lightweightSR_DIV2K_s64w8_SwinIR-S_x2.pth",
        "desc": "SwinIR-S Lightweight x2 PSNR (Non-GAN Transformer, batch=1 to prevent WDDM VRAM spill)",
        "default_batch": 1,
        "pad_mult": 8,
    },
    "swinir_real_psnr": {
        "filename": "003_realSR_BSRGAN_DFO_s64w8_SwinIR-M_x4_PSNR.pth",
        "url": "https://github.com/JingyunLiang/SwinIR/releases/download/v0.0/003_realSR_BSRGAN_DFO_s64w8_SwinIR-M_x4_PSNR.pth",
        "desc": "SwinIR-M Real-SR x4 PSNR (Heavy Non-GAN Transformer, slow)",
        "default_batch": 1,
        "pad_mult": 8,
    },
    "swinir_classical": {
        "filename": "001_classicalSR_DF2K_s64w8_SwinIR-M_x2.pth",
        "url": "https://github.com/JingyunLiang/SwinIR/releases/download/v0.0/001_classicalSR_DF2K_s64w8_SwinIR-M_x2.pth",
        "desc": "SwinIR-M Classical SR x2 (Pure L1/PSNR Transformer)",
        "default_batch": 1,
        "pad_mult": 8,
    },
}

# Exact clean active area for 718x576 PAL VHS-to-DVD transfer:
# Removes bottom ~12px VHS head-switching bar & ~8px left/right overscan borders.
# 702x560 with PAL SAR 16:15 = 748.8x560 display -> 1.337:1 (~4:3 -> 1440x1080).
CROP_W, CROP_H, CROP_X, CROP_Y = 702, 560, 8, 4
OUT_W, OUT_H = 1440, 1080


def has_ffmpeg_filter(ffmpeg_bin: str, filter_name: str) -> bool:
    """Return True if the FFmpeg binary supports the requested filter."""
    try:
        res = subprocess.run(
            [ffmpeg_bin, "-hide_banner", "-filters"],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        return f" {filter_name} " in res.stdout
    except Exception:
        return False


def probe_video(ffprobe_bin: str, input_path: str) -> dict:
    """Inspect video dimensions, frame rate, and frame count using ffprobe."""
    cmd = [
        ffprobe_bin,
        "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=width,height,r_frame_rate,nb_frames,duration",
        "-of", "default=noprint_wrappers=1",
        input_path,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=30)
    info = {}
    for line in res.stdout.strip().splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            info[k.strip()] = v.strip()

    fps_str = info.get("r_frame_rate", "25/1")
    num, den = fps_str.split("/")
    fps = float(num) / float(den)

    nb_frames = info.get("nb_frames", "N/A")
    if nb_frames.isdigit():
        total_frames = int(nb_frames)
    else:
        dur = float(info.get("duration", "0") or "0")
        total_frames = int(round(dur * fps))

    return {
        "width": int(info["width"]),
        "height": int(info["height"]),
        "fps_str": fps_str,
        "fps": fps,
        "total_frames": total_frames,
    }


def build_preclean_filter(src_w: int, src_h: int) -> str:
    """Build FFmpeg crop + adaptive temporal/spatial denoise pre-filter string."""
    parts = []
    if src_w >= 716 and src_h == 576:
        parts.append(f"crop={CROP_W}:{CROP_H}:{CROP_X}:{CROP_Y}")
    parts.append("atadenoise=0a=0.02:0b=0.04:1a=0.03:1b=0.06:2a=0.03:2b=0.06:s=9")
    parts.append("hqdn3d=1.2:2.0:2.5:3.5")
    return ",".join(parts)


def run_tier1(
    ffmpeg_bin: str,
    input_path: str,
    output_path: str,
    meta: dict,
    crf: int = 17,
    preset: str = "slow",
) -> None:
    """Run zero-AI FFmpeg archival upscale with Rec.601 -> Rec.709 color conversion."""
    print(f"\n[Tier 1] 100% Zero-AI Archival Restoration -> {output_path}")
    t0 = time.time()
    pre = build_preclean_filter(meta["width"], meta["height"])
    use_zscale = has_ffmpeg_filter(ffmpeg_bin, "zscale")

    if use_zscale:
        scale_chain = (
            f"zscale=w={OUT_W}:h={OUT_H}:f=spline36:"
            "min=170m:tin=601:pin=170m:m=709:t=709:p=709"
        )
    else:
        scale_chain = (
            f"scale=w={OUT_W}:h={OUT_H}:flags=spline+accurate_rnd+full_chroma_int:"
            "in_color_matrix=bt601:out_color_matrix=bt709"
        )

    vf = f"{pre},{scale_chain},unsharp=3:3:0.35:3:3:0.0,setsar=1,format=yuv420p"

    cmd = [
        ffmpeg_bin, "-hide_banner", "-y",
        "-i", input_path,
        "-vf", vf,
        "-c:v", "libx264", "-crf", str(crf), "-preset", preset,
        "-pix_fmt", "yuv420p",
        "-color_range", "tv",
        "-color_primaries", "bt709",
        "-color_trc", "bt709",
        "-colorspace", "bt709",
        "-c:a", "copy",
        "-movflags", "+faststart",
        output_path,
    ]
    subprocess.run(cmd, check=True, timeout=7200)
    dt = time.time() - t0
    size_mb = os.path.getsize(output_path) / (1024 * 1024)
    print(f"[Tier 1] Done in {dt:.1f}s ({size_mb:.1f} MB)")


def ensure_model(model_key: str, model_dir: Path) -> Path:
    """Download model checkpoint into `model_dir` if not already cached."""
    info = MODELS[model_key]
    model_dir.mkdir(parents=True, exist_ok=True)
    dest = model_dir / info["filename"]
    if dest.exists() and dest.stat().st_size > 1_000_000:
        return dest
    print(f"[Model] Downloading {info['desc']}...")
    print(f"        {info['url']}")
    tmp = dest.with_suffix(".part")
    urllib.request.urlretrieve(info["url"], tmp)
    tmp.replace(dest)
    print(f"[Model] Saved to {dest} ({dest.stat().st_size / (1024 * 1024):.1f} MB)")
    return dest


def full_frame_inference(model, batch_tensor, scale: int, pad_mult: int = 8):
    """Fast single-pass batched FP16/BF16 inference (no tile overhead)."""
    import torch.nn.functional as F

    _, _, h, w = batch_tensor.shape
    pad_h = (pad_mult - h % pad_mult) % pad_mult
    pad_w = (pad_mult - w % pad_mult) % pad_mult
    if pad_h or pad_w:
        x_in = F.pad(batch_tensor, (0, pad_w, 0, pad_h), mode="reflect")
    else:
        x_in = batch_tensor
    pred = model(x_in)
    return pred[:, :, : h * scale, : w * scale]


def tiled_inference(model, batch_tensor, scale: int, tile: int = 384, overlap: int = 24):
    """Feathered overlapping tiled fallback if VRAM is insufficient for full-frame."""
    import torch
    import torch.nn.functional as F

    b, c, h, w = batch_tensor.shape
    out_h, out_w = h * scale, w * scale
    output = torch.zeros((b, c, out_h, out_w), dtype=torch.float32, device=batch_tensor.device)
    weight = torch.zeros((1, 1, out_h, out_w), dtype=torch.float32, device=batch_tensor.device)

    stride = max(tile - overlap, 64)
    ys = list(range(0, max(h - tile, 0) + 1, stride))
    xs = list(range(0, max(w - tile, 0) + 1, stride))
    if ys[-1] + tile < h:
        ys.append(max(h - tile, 0))
    if xs[-1] + tile < w:
        xs.append(max(w - tile, 0))

    pad_mult = 8
    for y in ys:
        for x in xs:
            y2 = min(y + tile, h)
            x2 = min(x + tile, w)
            patch = batch_tensor[:, :, y:y2, x:x2]
            ph, pw = patch.shape[2], patch.shape[3]
            pad_h = (pad_mult - ph % pad_mult) % pad_mult
            pad_w = (pad_mult - pw % pad_mult) % pad_mult
            patch_in = F.pad(patch, (0, pad_w, 0, pad_h), mode="reflect") if (pad_h or pad_w) else patch
            pred = model(patch_in)[:, :, : ph * scale, : pw * scale].float()

            oh, ow = ph * scale, pw * scale
            ov_s = overlap * scale
            wy = torch.ones(oh, dtype=torch.float32, device=batch_tensor.device)
            wx = torch.ones(ow, dtype=torch.float32, device=batch_tensor.device)
            if y > 0 and ov_s > 0:
                ramp = torch.linspace(0.05, 1.0, min(ov_s, oh), device=batch_tensor.device)
                wy[: len(ramp)] = ramp
            if y2 < h and ov_s > 0:
                ramp = torch.linspace(1.0, 0.05, min(ov_s, oh), device=batch_tensor.device)
                wy[-len(ramp) :] = torch.minimum(wy[-len(ramp) :], ramp)
            if x > 0 and ov_s > 0:
                ramp = torch.linspace(0.05, 1.0, min(ov_s, ow), device=batch_tensor.device)
                wx[: len(ramp)] = ramp
            if x2 < w and ov_s > 0:
                ramp = torch.linspace(1.0, 0.05, min(ov_s, ow), device=batch_tensor.device)
                wx[-len(ramp) :] = torch.minimum(wx[-len(ramp) :], ramp)

            w2d = (wy[:, None] * wx[None, :]).unsqueeze(0).unsqueeze(0)
            output[:, :, y * scale : y2 * scale, x * scale : x2 * scale] += pred * w2d
            weight[:, :, y * scale : y2 * scale, x * scale : x2 * scale] += w2d

    return (output / weight.clamp_min(1e-6)).clamp_(0.0, 1.0)


def run_tier2(
    ffmpeg_bin: str,
    input_path: str,
    output_path: str,
    meta: dict,
    model_key: str,
    model_dir: Path,
    blend: float = 0.45,
    tile: int = 0,
    batch_size: int = 0,
    crf: int = 17,
    preset: str = "slow",
) -> None:
    """Run Tier 2 non-generative GPU SR with identity-lock blending."""
    import numpy as np
    import torch
    import torch.nn.functional as F
    from spandrel import ImageModelDescriptor, ModelLoader
    from tqdm import tqdm

    if not torch.cuda.is_available():
        raise RuntimeError(
            "CUDA GPU not detected! Tier 2 requires an NVIDIA CUDA GPU.\n"
            "Check `nvidia-smi` and ensure a PyTorch CUDA wheel is installed."
        )

    torch.backends.cudnn.benchmark = True
    torch.backends.cuda.matmul.allow_tf32 = True

    device = torch.device("cuda")
    gpu_name = torch.cuda.get_device_name(0)
    vram_gb = torch.cuda.get_device_properties(0).total_memory / (1024 ** 3)
    if batch_size <= 0:
        batch_size = MODELS[model_key]["default_batch"]

    mode_label = "Full-Frame FP16 (auto-tile fallback)" if tile == 0 else f"Tiled {tile}px FP16"
    print(f"\n[Tier 2] {MODELS[model_key]['desc']}")
    print(f"         Identity-Lock Blend: {int(blend * 100)}% SR / {int((1 - blend) * 100)}% Base")
    print(f"         GPU: {gpu_name} ({vram_gb:.1f} GB VRAM) | Mode: {mode_label} | Batch: {batch_size}")
    print(f"         Output: {output_path}")

    model_path = ensure_model(model_key, model_dir)
    loader = ModelLoader(device)
    loaded = loader.load_from_file(str(model_path))
    assert isinstance(loaded, ImageModelDescriptor), "Loaded model is not an image SR model"
    scale = loaded.scale

    model = loaded.model.to(device).eval()
    amp_dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16

    in_w = CROP_W if (meta["width"] >= 716 and meta["height"] == 576) else meta["width"]
    in_h = CROP_H if (meta["width"] >= 716 and meta["height"] == 576) else meta["height"]
    pre = build_preclean_filter(meta["width"], meta["height"])
    use_zscale = has_ffmpeg_filter(ffmpeg_bin, "zscale")

    if use_zscale:
        dec_vf = (
            f"{pre},zscale=min=170m:tin=601:pin=170m:m=709:t=709:p=709,"
            "scale=in_color_matrix=bt709:out_range=full,format=rgb24"
        )
    else:
        dec_vf = f"{pre},scale=in_color_matrix=bt601:out_color_matrix=bt709:out_range=full,format=rgb24"

    dec_cmd = [
        ffmpeg_bin, "-hide_banner", "-loglevel", "error",
        "-i", input_path,
        "-vf", dec_vf,
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ]

    enc_cmd = [
        ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{OUT_W}x{OUT_H}",
        "-r", meta["fps_str"],
        "-i", "-",
        "-i", input_path,
        "-map", "0:v:0", "-map", "1:a?",
        "-vf", "scale=in_range=full:out_color_matrix=bt709:out_range=tv,format=yuv420p,setsar=1",
        "-c:v", "libx264", "-crf", str(crf), "-preset", preset,
        "-pix_fmt", "yuv420p",
        "-color_range", "tv",
        "-color_primaries", "bt709",
        "-color_trc", "bt709",
        "-colorspace", "bt709",
        "-c:a", "copy",
        "-movflags", "+faststart",
        output_path,
    ]

    frame_bytes = in_w * in_h * 3
    dec_proc = subprocess.Popen(dec_cmd, stdout=subprocess.PIPE, bufsize=frame_bytes * max(batch_size * 2, 4))
    enc_proc = subprocess.Popen(enc_cmd, stdin=subprocess.PIPE, bufsize=OUT_W * OUT_H * 3 * 2)

    active_tile = tile
    active_batch = batch_size
    pad_mult = MODELS[model_key].get("pad_mult", 8)
    vram_logged = False
    t0 = time.time()
    count = 0

    def process_batch(frames_list):
        nonlocal active_tile, active_batch, vram_logged
        arr = np.stack(frames_list, axis=0)
        src_f32 = torch.from_numpy(arr).to(device, non_blocking=True).permute(0, 3, 1, 2).float().div_(255.0)
        base_1080 = F.interpolate(
            src_f32, size=(OUT_H, OUT_W), mode="bicubic", align_corners=False, antialias=True
        ).clamp_(0.0, 1.0)

        while True:
            try:
                with torch.amp.autocast("cuda", dtype=amp_dtype):
                    if active_tile == 0:
                        sr_hi = full_frame_inference(model, src_f32, scale=scale, pad_mult=pad_mult).float()
                    else:
                        sr_hi = tiled_inference(model, src_f32, scale=scale, tile=active_tile, overlap=24)
                break
            except torch.cuda.OutOfMemoryError:
                torch.cuda.empty_cache()
                if len(frames_list) > 1:
                    print("\n[VRAM] Splitting batch to 1 frame to stay within GPU memory...")
                    active_batch = 1
                    outs = []
                    for single in frames_list:
                        outs.append(process_batch([single]))
                    return np.concatenate(outs, axis=0)
                if active_tile == 0:
                    print("\n[VRAM] Switching from full-frame to 384px tiles to stay within GPU memory...")
                    active_tile = 384
                elif active_tile > 256:
                    active_tile = 256
                else:
                    raise

        if sr_hi.shape[2] != OUT_H or sr_hi.shape[3] != OUT_W:
            sr_1080 = F.interpolate(sr_hi, size=(OUT_H, OUT_W), mode="area").clamp_(0.0, 1.0)
        else:
            sr_1080 = sr_hi.clamp_(0.0, 1.0)

        blended = (1.0 - blend) * base_1080 + blend * sr_1080
        if not vram_logged:
            peak_gb = torch.cuda.max_memory_allocated(device) / (1024 ** 3)
            print(
                f"\n[VRAM] Peak GPU allocation: {peak_gb:.2f} GB / {vram_gb:.1f} GB "
                f"(zero spill if < {vram_gb - 1.2:.1f} GB)"
            )
            vram_logged = True
        return (blended.permute(0, 2, 3, 1).clamp_(0.0, 1.0) * 255.0).round().byte().cpu().numpy()

    try:
        with torch.inference_mode():
            pbar = tqdm(total=meta["total_frames"] or None, unit="frame", desc="Tier 2 GPU")
            eof = False
            while not eof:
                batch_frames = []
                for _ in range(active_batch):
                    raw = dec_proc.stdout.read(frame_bytes)
                    if len(raw) < frame_bytes:
                        eof = True
                        break
                    batch_frames.append(np.frombuffer(raw, dtype=np.uint8).reshape(in_h, in_w, 3).copy())
                if not batch_frames:
                    break

                out_batch = process_batch(batch_frames)
                enc_proc.stdin.write(out_batch.tobytes())
                n = len(batch_frames)
                count += n
                pbar.update(n)
            pbar.close()
    finally:
        if dec_proc.stdout:
            dec_proc.stdout.close()
        if enc_proc.stdin:
            enc_proc.stdin.close()
        dec_rc = dec_proc.wait()
        enc_rc = enc_proc.wait()
        if dec_rc != 0 or enc_rc != 0:
            raise RuntimeError(f"FFmpeg pipe error (decode={dec_rc}, encode={enc_rc})")

    dt = time.time() - t0
    size_mb = os.path.getsize(output_path) / (1024 * 1024)
    print(f"[Tier 2] Done: {count} frames in {dt:.1f}s ({count / max(dt, 0.1):.2f} fps, {size_mb:.1f} MB)")


def build_comparison(ffmpeg_bin: str, orig_path: str, t1_path: str, t2_path: str, out_path: str) -> None:
    """Create a 3-panel side-by-side comparison video: Original | Tier 1 | Tier 2."""
    print(f"\n[Compare] Creating 3-way side-by-side video -> {out_path}")
    font_opt = ""
    if os.name == "nt" and os.path.exists(r"C:\Windows\Fonts\arial.ttf"):
        font_opt = "fontfile='C\\:/Windows/Fonts/arial.ttf':"

    fc = (
        "[0:v]scale=1440:1080:flags=bicubic,setsar=1,crop=640:1080:400:0,"
        "drawbox=x=0:y=0:w=640:h=52:color=black@0.65:t=fill,"
        f"drawtext={font_opt}text='ORIGINAL (576p)':x=20:y=14:fontsize=28:fontcolor=white[v0];"
        "[1:v]crop=640:1080:400:0,"
        "drawbox=x=0:y=0:w=640:h=52:color=black@0.65:t=fill,"
        f"drawtext={font_opt}text='TIER 1 (Zero-AI Archival)':x=20:y=14:fontsize=28:fontcolor=lime[v1];"
        "[2:v]crop=640:1080:400:0,"
        "drawbox=x=0:y=0:w=640:h=52:color=black@0.65:t=fill,"
        f"drawtext={font_opt}text='TIER 2 (GPU SR Blend)':x=20:y=14:fontsize=28:fontcolor=cyan[v2];"
        "[v0][v1][v2]hstack=inputs=3[outv]"
    )
    cmd = [
        ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
        "-i", orig_path, "-i", t1_path, "-i", t2_path,
        "-filter_complex", fc,
        "-map", "[outv]", "-map", "0:a?",
        "-c:v", "libx264", "-crf", "17", "-preset", "medium",
        "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart",
        out_path,
    ]
    subprocess.run(cmd, check=True, timeout=1800)
    print(f"[Compare] Saved {out_path}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Non-distorting VHS video restoration (Tier 1 & Tier 2)")
    parser.add_argument("--input", required=True, help="Input MP4 file path")
    parser.add_argument("--out-dir", required=True, help="Output directory")
    parser.add_argument("--model-dir", default="./models", help="Directory to cache model weights")
    parser.add_argument("--tier", choices=["both", "tier1", "tier2"], default="both")
    parser.add_argument("--model", choices=list(MODELS.keys()), default="span_fast")
    parser.add_argument(
        "--blend",
        type=float,
        default=0.45,
        help="Tier 2 Identity-Lock weight (0.0=base, 1.0=full SR, default=0.45)",
    )
    parser.add_argument(
        "--tile",
        type=int,
        default=0,
        help="GPU tile size (0=full-frame FP16 with auto OOM fallback, default=0)",
    )
    parser.add_argument("--batch", type=int, default=0, help="Frames per GPU batch (0=auto per model)")
    parser.add_argument("--crf", type=int, default=17, help="H.264 CRF quality (lower=higher quality, default=17)")
    parser.add_argument("--preset", default="slow", help="x264 preset (default=slow)")
    parser.add_argument("--compare", action="store_true", help="Also generate 3-way side-by-side comparison MP4")
    args = parser.parse_args()

    ffmpeg_bin = shutil.which("ffmpeg")
    ffprobe_bin = shutil.which("ffprobe")
    if not ffmpeg_bin or not ffprobe_bin:
        sys.exit("ERROR: ffmpeg / ffprobe not found in PATH.")

    in_path = Path(args.input)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = in_path.stem

    meta = probe_video(ffprobe_bin, str(in_path))
    print(f"Input: {in_path.name} ({meta['width']}x{meta['height']} @ {meta['fps']:.2f} fps, {meta['total_frames']} frames)")

    t1_out = str(out_dir / f"{stem}_Tier1_Archival1080p.mp4")
    t2_out = str(out_dir / f"{stem}_Tier2_{args.model}_1080p.mp4")

    if args.tier in ("both", "tier1"):
        run_tier1(ffmpeg_bin, str(in_path), t1_out, meta, crf=args.crf, preset=args.preset)

    if args.tier in ("both", "tier2"):
        run_tier2(
            ffmpeg_bin,
            str(in_path),
            t2_out,
            meta,
            model_key=args.model,
            model_dir=Path(args.model_dir),
            blend=args.blend,
            tile=args.tile,
            batch_size=args.batch,
            crf=args.crf,
            preset=args.preset,
        )

    if args.compare and os.path.exists(t1_out) and os.path.exists(t2_out):
        cmp_out = str(out_dir / f"{stem}_Compare_Orig_T1_T2.mp4")
        build_comparison(ffmpeg_bin, str(in_path), t1_out, t2_out, cmp_out)

    print("\nAll requested tasks completed cleanly!")


if __name__ == "__main__":
    main()
