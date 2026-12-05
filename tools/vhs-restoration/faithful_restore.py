#!/usr/bin/env python3
"""
Faithful (identity-safe) VHS-to-DVD video restoration worker.

No generative models. Three stages only:
  1. Horizontal-streak-only 1-frame VHS dropout repair: replaces a pixel ONLY
     when it jumps strongly vs both temporal neighbours (while neighbours agree),
     spikes vertically against +/-2 scanlines, and forms a horizontal streak
     (>= 6 px in 13 px). Prevents false triggers on moving faces/eyes.
  2. Non-generative 2x neural upscale (`2xVHS2HD-RealPLKSR`) -> exact 4:3
     1440x1080 square pixels (preserving PAL SAR 16:15 geometry).
  3. Light temporal shimmer cleanup (`atadenoise` AFTER dropout repair) +
     gentle midtone/highlight magenta cast correction + subtle CAS sharpening.

Reuses model helpers from `restore_worker.py` in the same folder.
"""

import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from restore_worker import (  # noqa: E402
    MODELS,
    ensure_model,
    full_frame_inference,
    probe_video,
    tiled_inference,
)

CROP_W, CROP_H, CROP_X, CROP_Y = 702, 560, 8, 4
OUT_W, OUT_H = 1440, 1080


def post_filter(color_strength: float, saturation: float, cas_strength: float) -> str:
    """Preserve deep blacks, gently neutralize magenta cast in mids/highs, and apply subtle CAS."""
    parts = []
    if color_strength > 0:
        gm = 0.04 * color_strength
        gh = 0.06 * color_strength
        rm = -0.02 * color_strength
        rh = -0.03 * color_strength
        bm = -0.01 * color_strength
        bh = -0.02 * color_strength
        parts.append(
            f"colorbalance=gm={gm:.3f}:gh={gh:.3f}:rm={rm:.3f}:rh={rh:.3f}:bm={bm:.3f}:bh={bh:.3f}"
        )
    parts.append(f"eq=gamma=1.00:contrast=1.04:saturation={saturation:.3f}")
    if cas_strength > 0:
        parts.append(f"cas=strength={cas_strength:.2f}")
    return ",".join(parts)


def build_comparison(ffmpeg: str, orig_path: str, restored_path: str, out_path: str) -> None:
    """Build a side-by-side comparison MP4: Original (576p) | Faithful Restore (1080p)."""
    font_opt = ""
    if os.name == "nt" and os.path.exists(r"C:\Windows\Fonts\arial.ttf"):
        font_opt = "fontfile='C\\:/Windows/Fonts/arial.ttf':"
    fc = (
        "[0:v]crop=702:560:8:4,zscale=w=1440:h=1080:f=spline36:min=170m:tin=601:pin=170m:m=709:t=709:p=709,"
        "setsar=1,crop=960:1080:240:0,"
        "drawbox=x=0:y=0:w=960:h=52:color=black@0.70:t=fill,"
        f"drawtext={font_opt}text='ORIGINAL (576p PAL)':x=24:y=14:fontsize=28:fontcolor=white[v0];"
        "[1:v]crop=960:1080:240:0,"
        "drawbox=x=0:y=0:w=960:h=52:color=black@0.70:t=fill,"
        f"drawtext={font_opt}text='FAITHFUL RESTORE (1080p, Identity-Safe)':x=24:y=14:fontsize=28:fontcolor=lime[v1];"
        "[v0][v1]hstack=inputs=2[outv]"
    )
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-i", orig_path, "-i", restored_path,
        "-filter_complex", fc,
        "-map", "[outv]", "-map", "1:a?",
        "-c:v", "libx264", "-crf", "16", "-preset", "medium",
        "-pix_fmt", "yuv420p",
        "-color_range", "tv", "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
        "-c:a", "copy", "-movflags", "+faststart",
        out_path,
    ]
    subprocess.run(cmd, check=True, timeout=1800)


def main() -> None:
    ap = argparse.ArgumentParser(description="Identity-safe VHS restoration (no generative AI)")
    ap.add_argument("--input", required=True)
    ap.add_argument("--output", required=True)
    ap.add_argument("--model-dir", default=str(Path(__file__).resolve().parent / "models"))
    ap.add_argument("--model", default="vhs2hd", choices=list(MODELS.keys()))
    ap.add_argument("--color", type=float, default=1.0, help="Colour-cast correction strength (0=off, 1=default)")
    ap.add_argument("--saturation", type=float, default=0.96)
    ap.add_argument("--cas", type=float, default=0.35, help="Subtle CAS sharpening strength (0=off)")
    ap.add_argument("--dropout-thr", type=float, default=0.16, help="Luma jump vs both neighbours to count as dropout")
    ap.add_argument("--agree-thr", type=float, default=0.06, help="Max neighbour difference (motion guard)")
    ap.add_argument("--no-dropout", action="store_true")
    ap.add_argument("--no-temporal-clean", action="store_true", help="Disable light post-SR atadenoise")
    ap.add_argument("--compare", default="", help="Optional path to save side-by-side comparison MP4")
    ap.add_argument("--crf", type=int, default=16)
    ap.add_argument("--preset", default="slow")
    args = ap.parse_args()

    import numpy as np
    import torch
    import torch.nn.functional as F
    from spandrel import ImageModelDescriptor, ModelLoader
    from tqdm import tqdm

    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        sys.exit("ffmpeg/ffprobe not in PATH")
    if not torch.cuda.is_available():
        sys.exit("CUDA GPU required")

    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    meta = probe_video(ffprobe, args.input)
    print(f"Input: {meta['width']}x{meta['height']} @ {meta['fps']:.2f} fps, {meta['total_frames']} frames")
    dev = torch.device("cuda")
    torch.backends.cudnn.benchmark = True

    desc = ModelLoader(dev).load_from_file(str(ensure_model(args.model, Path(args.model_dir))))
    assert isinstance(desc, ImageModelDescriptor)
    model, scale = desc.model.to(dev).eval(), desc.scale
    pad_mult = MODELS[args.model].get("pad_mult", 8)
    amp = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16

    crop = meta["width"] >= 716 and meta["height"] == 576
    in_w, in_h = (CROP_W, CROP_H) if crop else (meta["width"], meta["height"])
    dec_parts = []
    if crop:
        dec_parts.append(f"crop={CROP_W}:{CROP_H}:{CROP_X}:{CROP_Y}")
    dec_parts.append("zscale=min=170m:tin=601:pin=170m:m=709:t=709:p=709")
    dec_parts.append("scale=in_color_matrix=bt709:out_range=full,format=rgb24")

    dec = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-i", args.input,
        "-vf", ",".join(dec_parts),
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ]
    ata = "" if args.no_temporal_clean else "atadenoise=0a=0.015:0b=0.03:1a=0.03:1b=0.06:2a=0.03:2b=0.06:s=7,"
    enc_vf = (
        f"scale=in_range=full:out_color_matrix=bt709:out_range=tv,format=yuv420p,{ata}"
        f"{post_filter(args.color, args.saturation, args.cas)},setsar=1"
    )
    enc = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{OUT_W}x{OUT_H}", "-r", meta["fps_str"], "-i", "-",
        "-i", args.input, "-map", "0:v:0", "-map", "1:a?", "-vf", enc_vf,
        "-c:v", "libx264", "-crf", str(args.crf), "-preset", args.preset, "-pix_fmt", "yuv420p",
        "-color_range", "tv", "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
        "-c:a", "copy", "-movflags", "+faststart", args.output,
    ]

    fbytes = in_w * in_h * 3
    dp = subprocess.Popen(dec, stdout=subprocess.PIPE, bufsize=fbytes * 4)
    ep = subprocess.Popen(enc, stdin=subprocess.PIPE, bufsize=OUT_W * OUT_H * 3 * 2)

    def read():
        raw = dp.stdout.read(fbytes)
        if len(raw) < fbytes:
            return None
        arr = np.frombuffer(raw, dtype=np.uint8).reshape(in_h, in_w, 3)
        return torch.from_numpy(arr.copy()).to(dev).permute(2, 0, 1).float().div_(255.0)

    luma_w = torch.tensor([0.2126, 0.7152, 0.0722], device=dev).view(3, 1, 1)
    h_kern = torch.ones(1, 1, 1, 13, device=dev)
    dil_kern = torch.ones(1, 1, 1, 5, device=dev)
    fixed_px = 0

    def repair(prev, cur, nxt):
        nonlocal fixed_px
        if args.no_dropout or prev is None or nxt is None:
            return cur
        yp, yc, yn = (t.mul(luma_w).sum(0) for t in (prev, cur, nxt))
        dp_, dn_ = yc - yp, yc - yn
        temp_out = (
            ((dp_ * dn_) > 0)
            & (dp_.abs() > args.dropout_thr)
            & (dn_.abs() > args.dropout_thr)
            & ((yp - yn).abs() < args.agree_thr)
        )
        yc_pad = F.pad(yc[None, None], (0, 0, 2, 2), mode="reflect")[0, 0]
        dv_up, dv_dn = yc - yc_pad[:-4, :], yc - yc_pad[4:, :]
        vert_spike = ((dv_up * dv_dn) > 0) & (dv_up.abs() > 0.10) & (dv_dn.abs() > 0.10)
        raw = (temp_out & vert_spike).float()[None, None]
        streak = (F.conv2d(raw, h_kern, padding=(0, 6)) >= 6).float()
        mask = (F.conv2d(streak, dil_kern, padding=(0, 2)) > 0).float()[0]
        fixed_px += int(mask.sum().item())
        return cur * (1 - mask) + (prev + nxt) * 0.5 * mask

    def upscale(x):
        tile = 0
        while True:
            try:
                with torch.amp.autocast("cuda", dtype=amp):
                    if tile == 0:
                        y = full_frame_inference(model, x[None], scale=scale, pad_mult=pad_mult).float()
                    else:
                        y = tiled_inference(model, x[None], scale=scale, tile=tile, overlap=24)
                break
            except torch.cuda.OutOfMemoryError:
                torch.cuda.empty_cache()
                if tile == 0:
                    tile = 384
                elif tile > 256:
                    tile = 256
                else:
                    raise
        y = F.interpolate(y.clamp(0, 1), size=(OUT_H, OUT_W), mode="area")
        return (y[0].permute(1, 2, 0).clamp_(0, 1) * 255).round().byte().cpu().numpy()

    t0 = time.time()
    n = 0
    try:
        with torch.inference_mode():
            pbar = tqdm(total=meta["total_frames"] or None, unit="frame", desc="Faithful restore")
            prev, cur, nxt = None, read(), read()
            while cur is not None:
                out = upscale(repair(prev, cur, nxt))
                ep.stdin.write(out.tobytes())
                n += 1
                pbar.update(1)
                prev, cur, nxt = cur, nxt, (read() if nxt is not None else None)
            pbar.close()
    finally:
        dp.stdout.close()
        ep.stdin.close()
        rc1, rc2 = dp.wait(), ep.wait()
        if rc1 or rc2:
            raise RuntimeError(f"ffmpeg pipe error decode={rc1} encode={rc2}")
    dt = time.time() - t0
    pct = 100.0 * fixed_px / max(n * in_w * in_h, 1)
    print(f"Done: {n} frames in {dt:.0f}s ({n / dt:.2f} fps). Dropout pixels repaired: {pct:.4f}% of all pixels")
    print(f"Output: {args.output} ({os.path.getsize(args.output) / 1048576:.1f} MB)")

    if args.compare:
        print(f"Building side-by-side comparison -> {args.compare}")
        build_comparison(ffmpeg, args.input, args.output, args.compare)
        print(f"Comparison saved: {args.compare}")


if __name__ == "__main__":
    main()
