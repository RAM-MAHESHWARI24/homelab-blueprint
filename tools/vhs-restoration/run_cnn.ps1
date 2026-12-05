<#
.SYNOPSIS
    Bootstraps portable FFmpeg + isolated PyTorch CUDA venv inside C:\dev\tools\vhs-restore
    and runs Tier 1 (Zero-AI Archival) and/or Tier 2 (Non-Generative CNN/Transformer SR)
    on a Windows NVIDIA GPU workstation.

.EXAMPLE
    # Bootstrap environment and run 3-way test on a local clip
    powershell -ExecutionPolicy Bypass -File ".\run_cnn.ps1" -InputFile "C:\path\to\clip.mp4" -Compare

.EXAMPLE
    # Fetch from an SSH homelab host, run vhs2hd @ 100%, and upload back
    powershell -ExecutionPolicy Bypass -File ".\run_cnn.ps1" -InputFile "video.mp4" -ServerAlias "homelab" -RemoteDir "media/restoration" -Tier tier2 -Model vhs2hd -Blend 1.0
#>

param(
    [Parameter(Mandatory = $true)]
    [string]$InputFile,

    [string]$ServerAlias = "",

    [string]$RemoteDir = "",

    [string]$ToolsRoot = "C:\dev\tools",

    [double]$Blend = 0.45,

    [int]$Tile = 0,

    [int]$Batch = 0,

    [ValidateSet("span_fast", "vhs2hd", "nmkd_siax", "swinir_light", "swinir_real_psnr", "swinir_classical")]
    [string]$Model = "vhs2hd",

    [ValidateSet("both", "tier1", "tier2")]
    [string]$Tier = "both",

    [switch]$Compare
)

$ErrorActionPreference = "Stop"

$ScriptDir    = Split-Path -Parent $MyInvocation.MyCommand.Path
$WorkDir      = Join-Path $ToolsRoot "vhs-restore"
$VenvDir      = Join-Path $WorkDir ".venv"
$InDir        = Join-Path $WorkDir "input"
$OutDir       = Join-Path $WorkDir "output"
$ModelDir     = Join-Path $WorkDir "models"
$WorkerScript = Join-Path $ScriptDir "restore_worker.py"
$LocalFfmpeg  = Join-Path $ToolsRoot "ffmpeg"
$LocalPy311   = Join-Path $ToolsRoot "python311"

New-Item -ItemType Directory -Force -Path $ToolsRoot, $WorkDir, $InDir, $OutDir, $ModelDir | Out-Null

Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host "  GPU VHS Restoration Runner ($Tier | $Model)" -ForegroundColor Cyan
Write-Host "  Tools Root: $ToolsRoot" -ForegroundColor Cyan
Write-Host "==========================================================" -ForegroundColor Cyan

# 1. Verify NVIDIA GPU
Write-Host "`n[1/6] Checking NVIDIA GPU..." -ForegroundColor Yellow
if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
    nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader
} else {
    Write-Warning "nvidia-smi not found! Tier 2 requires NVIDIA drivers."
}

# 2. Check / Install Portable FFmpeg inside $ToolsRoot
Write-Host "`n[2/6] Checking FFmpeg (checking $ToolsRoot and PATH)..." -ForegroundColor Yellow
$ToolFfmpeg = Get-ChildItem -Path $ToolsRoot -Filter "ffmpeg.exe" -Recurse -Depth 3 -ErrorAction SilentlyContinue | Select-Object -First 1
if ($ToolFfmpeg) {
    $FoundFfmpegBin = $ToolFfmpeg.DirectoryName
    $env:Path = "$FoundFfmpegBin;$env:Path"
    Write-Host "Found FFmpeg in tools folder: $FoundFfmpegBin" -ForegroundColor Green
} elseif (Get-Command ffmpeg -ErrorAction SilentlyContinue) {
    Write-Host "Using existing FFmpeg on PATH: $((Get-Command ffmpeg).Source)" -ForegroundColor Green
} else {
    Write-Host "FFmpeg not found. Downloading portable FFmpeg into $LocalFfmpeg ..." -ForegroundColor Yellow
    $ZipPath = Join-Path $WorkDir "ffmpeg-essentials.zip"
    $ExtractTmp = Join-Path $WorkDir "_ffmpeg_tmp"
    Invoke-WebRequest -Uri "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip" -OutFile $ZipPath
    if (Test-Path $ExtractTmp) { Remove-Item -Recurse -Force $ExtractTmp }
    Expand-Archive -Path $ZipPath -DestinationPath $ExtractTmp -Force
    $InnerDir = Get-ChildItem -Path $ExtractTmp -Directory | Select-Object -First 1
    if (Test-Path $LocalFfmpeg) { Remove-Item -Recurse -Force $LocalFfmpeg }
    Move-Item -Path $InnerDir.FullName -Destination $LocalFfmpeg
    Remove-Item -Force $ZipPath
    Remove-Item -Recurse -Force $ExtractTmp
    $FoundFfmpegBin = Join-Path $LocalFfmpeg "bin"
    $env:Path = "$FoundFfmpegBin;$env:Path"
    Write-Host "Installed portable FFmpeg to $LocalFfmpeg" -ForegroundColor Green
}
ffmpeg -version | Select-Object -First 1

# 3. Check / Install Python 3.10 - 3.12 (required for PyTorch CUDA wheels)
Write-Host "`n[3/6] Checking Python 3.10-3.12..." -ForegroundColor Yellow
$PyExe = $null
$PyArgs = @()

$ToolPy = Join-Path $LocalPy311 "python.exe"
if (Test-Path $ToolPy) {
    $PyExe = $ToolPy
    Write-Host "Using tools Python: $ToolPy" -ForegroundColor Green
} else {
    $prevEAP = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    foreach ($candidate in @(@("py", "-3.12"), @("py", "-3.11"), @("py", "-3.10"), @("python"))) {
        try {
            $exe = $candidate[0]
            $extra = if ($candidate.Length -gt 1) { $candidate[1..($candidate.Length - 1)] } else { @() }
            $ver = & $exe @extra --version 2>&1 | Out-String
            if ($ver -match "Python 3\.(10|11|12)\.") {
                $PyExe = $exe
                $PyArgs = $extra
                Write-Host "Using $($ver.Trim()) ($($candidate -join ' '))" -ForegroundColor Green
                break
            }
        } catch {}
    }
    $ErrorActionPreference = $prevEAP
}

if (-not $PyExe) {
    Write-Host "Installing Python 3.11 cleanly into $LocalPy311 ..." -ForegroundColor Yellow
    winget install -e --id Python.Python.3.11 --accept-package-agreements --accept-source-agreements `
        --override "/quiet InstallAllUsers=0 TargetDir=$LocalPy311 Include_launcher=0 PrependPath=0"
    if (-not (Test-Path $ToolPy)) {
        throw "Python installation into $LocalPy311 did not complete."
    }
    $PyExe = $ToolPy
}

# 4. Create / Update isolated Python venv inside $VenvDir
Write-Host "`n[4/6] Preparing isolated GPU Python venv in $VenvDir ..." -ForegroundColor Yellow
$VenvPy = Join-Path $VenvDir "Scripts\python.exe"
if (-not (Test-Path $VenvPy)) {
    & $PyExe @PyArgs -m venv $VenvDir
}

$prevEAP = $ErrorActionPreference
$ErrorActionPreference = "Continue"
$HasCudaTorch = (& $VenvPy -c "import torch, spandrel; print('OK' if torch.cuda.is_available() else 'NOCUDA')" 2>$null)
$ErrorActionPreference = $prevEAP
if ($HasCudaTorch -ne "OK") {
    Write-Host "Installing PyTorch (CUDA 12.6) + spandrel + numpy + tqdm into $VenvDir ..." -ForegroundColor Yellow
    & $VenvPy -m pip install --upgrade pip
    if ($LASTEXITCODE -ne 0) { throw "pip upgrade failed" }
    & $VenvPy -m pip install torch torchvision --index-url https://download.pytorch.org/whl/cu126
    if ($LASTEXITCODE -ne 0) { throw "PyTorch CUDA install failed" }
    & $VenvPy -m pip install spandrel numpy tqdm
    if ($LASTEXITCODE -ne 0) { throw "spandrel/numpy/tqdm install failed" }
} else {
    Write-Host "GPU Python environment already ready!" -ForegroundColor Green
}

# 5. Resolve source video (local path or optional SSH fetch)
Write-Host "`n[5/6] Resolving input video..." -ForegroundColor Yellow
if (Test-Path $InputFile) {
    $LocalVideo = (Resolve-Path $InputFile).Path
} elseif ($ServerAlias -ne "" -and $RemoteDir -ne "") {
    $FileName = Split-Path -Leaf $InputFile
    $LocalVideo = Join-Path $InDir $FileName
    if (-not (Test-Path $LocalVideo)) {
        $RemoteQuoted = "$RemoteDir/$FileName".Replace("'", "'\''")
        cmd /c "ssh $ServerAlias ""cat '$RemoteQuoted'"" > ""$LocalVideo"""
        if ($LASTEXITCODE -ne 0 -or (Get-Item $LocalVideo).Length -lt 100000) {
            Remove-Item -ErrorAction SilentlyContinue $LocalVideo
            throw "Failed to download $RemoteDir/$FileName from $ServerAlias"
        }
    }
} else {
    throw "InputFile '$InputFile' not found locally. Pass a valid path or specify -ServerAlias and -RemoteDir."
}

# 6. Run Tier 1 & Tier 2 locally on NVIDIA GPU
Write-Host "`n[6/6] Running Restoration ($Tier)..." -ForegroundColor Yellow
$WorkerArgs = @(
    $WorkerScript,
    "--input", $LocalVideo,
    "--out-dir", $OutDir,
    "--model-dir", $ModelDir,
    "--tier", $Tier,
    "--model", $Model,
    "--blend", $Blend.ToString([System.Globalization.CultureInfo]::InvariantCulture),
    "--tile", $Tile.ToString(),
    "--batch", $Batch.ToString()
)
if ($Compare) { $WorkerArgs += "--compare" }

& $VenvPy @WorkerArgs
if ($LASTEXITCODE -ne 0) { throw "restore_worker.py failed with exit code $LASTEXITCODE" }

# 7. Optional upload back to server
if ($ServerAlias -ne "" -and $RemoteDir -ne "") {
    Write-Host "`n[Upload] Sending finished outputs back to '${ServerAlias}:${RemoteDir}/outputs/'..." -ForegroundColor Cyan
    $Stem = [System.IO.Path]::GetFileNameWithoutExtension($LocalVideo)
    $OutFiles = Get-ChildItem -Path $OutDir -Filter "${Stem}_*.mp4"
    foreach ($f in $OutFiles) {
        Write-Host "  Uploading $($f.Name) ($([math]::Round($f.Length/1MB, 1)) MB)..."
        $RemoteDest = "$RemoteDir/outputs/$($f.Name)".Replace("'", "'\''")
        cmd /c "ssh $ServerAlias ""cat > '$RemoteDest'"" < ""$($f.FullName)"""
        if ($LASTEXITCODE -ne 0) { Write-Warning "Upload failed for $($f.Name) - saved locally in $OutDir" }
    }
}

Write-Host "`nDONE! Outputs saved locally in: $OutDir" -ForegroundColor Green
