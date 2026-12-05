<#
.SYNOPSIS
    EXPERIMENTAL: SeedVR2 Temporal Diffusion VHS Upscaler (8 GB VRAM Streaming Profile).
    WARNING: Generative diffusion alters human facial structure when source VHS detail is
    scarce (e.g., widening thin faces and shifting eyes/facial hair). Do NOT use on
    irreplaceable archival family videos where exact likeness matters; use run_faithful.ps1.

    Requires ComfyUI-SeedVR2_VideoUpscaler cloned into C:\dev\tools\seedvr2 with its Python
    dependencies installed into the CUDA venv.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File ".\run_seedvr2.ps1" -InputFile "C:\path\to\clip.mp4" -Model 3b_q8 -DiffRes 720
#>

param(
    [Parameter(Mandatory = $true)]
    [string]$InputFile,

    [ValidateSet("3b_q8", "3b_q4", "7b_sharp")]
    [string]$Model = "3b_q8",

    [ValidateSet(720, 1080)]
    [int]$DiffRes = 720,

    [double]$Blend = 1.0,

    [string]$ServerAlias = "",

    [string]$RemoteDir = "",

    [string]$ToolsRoot = "C:\dev\tools",

    [switch]$YouTube1440p,

    [switch]$Compare
)

$ErrorActionPreference = "Stop"

$WorkDir   = Join-Path $ToolsRoot "vhs-restore"
$SeedDir   = Join-Path $ToolsRoot "seedvr2"
$ModelDir  = Join-Path $SeedDir "models\SEEDVR2"
$InDir     = Join-Path $WorkDir "input"
$OutDir    = Join-Path $WorkDir "output"
$TmpDir    = Join-Path $WorkDir "tmp_seedvr2"
$VenvPy    = Join-Path $WorkDir ".venv\Scripts\python.exe"
$CliScript = Join-Path $SeedDir "inference_cli.py"
$FfmpegDir = Join-Path $ToolsRoot "ffmpeg\bin"
$FfmpegExe = Join-Path $FfmpegDir "ffmpeg.exe"

if (Test-Path $FfmpegDir) { $env:Path = "$FfmpegDir;$env:Path" }
New-Item -ItemType Directory -Force -Path $InDir, $OutDir, $TmpDir, $ModelDir | Out-Null

if (-not (Test-Path $CliScript)) {
    throw "SeedVR2 CLI not found at $CliScript. Clone numz/ComfyUI-SeedVR2_VideoUpscaler there first."
}

$ModelMap = @{
    "3b_q8"    = @{ File = "seedvr2_ema_3b-Q8_0.gguf";         Swap = 12; Label = "SeedVR2-3B-Q8" }
    "3b_q4"    = @{ File = "seedvr2_ema_3b-Q4_K_M.gguf";       Swap = 6;  Label = "SeedVR2-3B-Q4" }
    "7b_sharp" = @{ File = "seedvr2_ema_7b_sharp-Q4_K_M.gguf"; Swap = 32; Label = "SeedVR2-7B-Sharp" }
}
$Selected = $ModelMap[$Model]

Write-Host "==================================================================" -ForegroundColor Yellow
Write-Host "  EXPERIMENTAL SeedVR2 Diffusion Runner ($($Selected.Label))" -ForegroundColor Yellow
Write-Host "  WARNING: May alter facial geometry on low-detail VHS sources." -ForegroundColor Red
Write-Host "==================================================================" -ForegroundColor Yellow

# 1. Resolve input video
if (Test-Path $InputFile) {
    $LocalInput = (Resolve-Path $InputFile).Path
} elseif ($ServerAlias -ne "" -and $RemoteDir -ne "") {
    $FileName = Split-Path -Leaf $InputFile
    $LocalInput = Join-Path $InDir $FileName
    if (-not (Test-Path $LocalInput)) {
        $RemoteQuoted = "$RemoteDir/$FileName".Replace("'", "'\''")
        cmd /c "ssh $ServerAlias ""cat '$RemoteQuoted'"" > ""$LocalInput"""
        if ($LASTEXITCODE -ne 0) { throw "Failed to fetch $RemoteDir/$FileName from $ServerAlias" }
    }
} else {
    throw "InputFile '$InputFile' not found locally."
}

$Stem       = [System.IO.Path]::GetFileNameWithoutExtension($LocalInput)
$Proxy240   = Join-Path $TmpDir "${Stem}_vhs_clean_240p.mp4"
$RawSeedOut = Join-Path $TmpDir "${Stem}_seedvr2_raw.mp4"
$OutW       = if ($YouTube1440p) { 1920 } else { 1440 }
$OutH       = if ($YouTube1440p) { 1440 } else { 1080 }
$ResTag     = "${OutH}p"
$FinalOut   = Join-Path $OutDir "${Stem}_${($Selected.Label)}_${ResTag}.mp4"

# 2. Stage 1: True-VHS 240p pre-conditioner
Write-Host "`n[1/3] Stage 1: Analog VHS Pre-Clean (320x240)..." -ForegroundColor Yellow
$VfPre = "crop=702:560:8:4," +
         "atadenoise=0a=0.04:0b=0.08:1a=0.05:1b=0.10:2a=0.05:2b=0.10:s=9," +
         "hqdn3d=1.4:2.0:4.5:5.5," +
         "zscale=min=170m:tin=601:pin=170m:m=709:t=709:p=709," +
         "scale=320:240:flags=area," +
         "unsharp=3:3:0.55:3:3:0.0," +
         "setsar=1,format=yuv420p"

& $FfmpegExe -hide_banner -loglevel error -y `
    -i $LocalInput `
    -vf $VfPre `
    -fps_mode passthrough `
    -c:v libx264 -crf 10 -preset fast `
    -color_primaries bt709 -color_trc bt709 -colorspace bt709 `
    -an $Proxy240
if ($LASTEXITCODE -ne 0) { throw "Stage 1 FFmpeg pre-conditioning failed." }

# 3. Stage 2: SeedVR2 Temporal Diffusion (Zero-Spill 8GB VRAM Streaming Profile)
Write-Host "`n[2/3] Stage 2: Running $($Selected.Label) Temporal Video Diffusion (${DiffRes}p)..." -ForegroundColor Yellow
& $VenvPy $CliScript `
    $Proxy240 `
    --output $RawSeedOut `
    --model_dir $ModelDir `
    --dit_model $Selected.File `
    --resolution $DiffRes `
    --batch_size 9 `
    --uniform_batch_size `
    --temporal_overlap 2 `
    --chunk_size 90 `
    --cache_dit `
    --cache_vae `
    --color_correction lab `
    --input_noise_scale 0.05 `
    --dit_offload_device cpu `
    --vae_offload_device cpu `
    --blocks_to_swap $Selected.Swap `
    --swap_io_components `
    --vae_encode_tiled --vae_encode_tile_size 512 --vae_encode_tile_overlap 64 `
    --vae_decode_tiled --vae_decode_tile_size 384 --vae_decode_tile_overlap 48 `
    --video_backend ffmpeg
if ($LASTEXITCODE -ne 0) { throw "SeedVR2 inference_cli.py failed with exit code $LASTEXITCODE" }

# 4. Stage 3: Master to exact 4:3 HD + Optional Blend + Original Audio Mux
Write-Host "`n[3/3] Stage 3: Mastering ${OutW}x${OutH} 4:3 HD + Original Audio..." -ForegroundColor Yellow
if ($Blend -ge 0.999) {
    $MasterVf = "zscale=w=${OutW}:h=${OutH}:f=spline36,unsharp=3:3:0.25:3:3:0.0,setsar=1,format=yuv420p"
    & $FfmpegExe -hide_banner -loglevel error -y `
        -i $RawSeedOut -i $LocalInput `
        -map "0:v:0" -map "1:a?" `
        -vf $MasterVf `
        -c:v libx264 -crf 16 -preset slow -pix_fmt yuv420p `
        -color_range tv -color_primaries bt709 -color_trc bt709 -colorspace bt709 `
        -c:a copy -movflags +faststart `
        $FinalOut
} else {
    $InvBlend = [math]::Round(1.0 - $Blend, 3).ToString([System.Globalization.CultureInfo]::InvariantCulture)
    $StrBlend = [math]::Round($Blend, 3).ToString([System.Globalization.CultureInfo]::InvariantCulture)
    $FcBlend = "[0:v]zscale=w=${OutW}:h=${OutH}:f=spline36,unsharp=3:3:0.25:3:3:0.0,setsar=1,format=gbrp[sr];" +
               "[1:v]crop=702:560:8:4,atadenoise=0a=0.02:0b=0.04:1a=0.03:1b=0.06:2a=0.03:2b=0.06:s=9," +
               "zscale=w=${OutW}:h=${OutH}:f=spline36:min=170m:tin=601:pin=170m:m=709:t=709:p=709,setsar=1,format=gbrp[base];" +
               "[base][sr]blend=all_expr='A*${InvBlend}+B*${StrBlend}',format=yuv420p[outv]"
    & $FfmpegExe -hide_banner -loglevel error -y `
        -i $RawSeedOut -i $LocalInput `
        -filter_complex $FcBlend `
        -map "[outv]" -map "1:a?" `
        -c:v libx264 -crf 16 -preset slow -pix_fmt yuv420p `
        -color_range tv -color_primaries bt709 -color_trc bt709 -colorspace bt709 `
        -c:a copy -movflags +faststart `
        $FinalOut
}
if ($LASTEXITCODE -ne 0) { throw "Stage 3 FFmpeg mastering failed." }

Write-Host "`nDONE! Output saved: $FinalOut" -ForegroundColor Green
