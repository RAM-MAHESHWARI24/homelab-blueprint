<#
.SYNOPSIS
    Identity-Safe VHS-to-DVD Video Restoration Runner (Zero Generative AI).
    1. Horizontal-streak 1-frame VHS dropout repair + light temporal shimmer cleanup
    2. Color & contrast polish (reduces VHS magenta highlight cast while preserving warm skin & deep blacks)
    3. Careful 2x neural SR via 2xVHS2HD-RealPLKSR + subtle CAS -> 1440x1080 4:3 HD + original stereo audio

.EXAMPLE
    # Run on a local video file + side-by-side comparison
    powershell -ExecutionPolicy Bypass -File ".\run_faithful.ps1" -InputFile "C:\path\to\clip.mp4" -Compare

.EXAMPLE
    # Fetch input from and upload output to an SSH-accessible homelab server
    powershell -ExecutionPolicy Bypass -File ".\run_faithful.ps1" -InputFile "video.mp4" -ServerAlias "homelab" -RemoteDir "media/restoration"
#>

param(
    [Parameter(Mandatory = $true)]
    [string]$InputFile,

    [string]$ServerAlias = "",

    [string]$RemoteDir = "",

    [string]$ToolsRoot = "C:\dev\tools",

    [double]$Color = 1.0,

    [double]$Cas = 0.35,

    [switch]$Compare
)

$ErrorActionPreference = "Stop"

$ScriptDir  = Split-Path -Parent $MyInvocation.MyCommand.Path
$WorkDir    = Join-Path $ToolsRoot "vhs-restore"
$VenvPy     = Join-Path $WorkDir ".venv\Scripts\python.exe"
$ScriptPath = Join-Path $ScriptDir "faithful_restore.py"
$InDir      = Join-Path $WorkDir "input"
$OutDir     = Join-Path $WorkDir "output"
$ModelDir   = Join-Path $WorkDir "models"
$FfmpegDir  = Join-Path $ToolsRoot "ffmpeg\bin"

if (Test-Path $FfmpegDir) { $env:Path = "$FfmpegDir;$env:Path" }
New-Item -ItemType Directory -Force -Path $InDir, $OutDir, $ModelDir | Out-Null

if (-not (Test-Path $VenvPy)) {
    throw "Python CUDA venv not found at $VenvPy. Run .\run_cnn.ps1 first to bootstrap FFmpeg and the PyTorch CUDA venv."
}

if (Test-Path $InputFile) {
    $LocalInput = (Resolve-Path $InputFile).Path
    Write-Host "[1/3] Using local input: $LocalInput" -ForegroundColor Green
} elseif ($ServerAlias -ne "" -and $RemoteDir -ne "") {
    $FileName = Split-Path -Leaf $InputFile
    $LocalInput = Join-Path $InDir $FileName
    $RemotePath = "$RemoteDir/$FileName".Replace("'", "'\''")
    if (-not (Test-Path $LocalInput)) {
        Write-Host "[1/3] Downloading '$RemoteDir/$FileName' via SSH from '$ServerAlias'..." -ForegroundColor Yellow
        cmd /c "ssh $ServerAlias ""cat '$RemotePath'"" > ""$LocalInput"""
        if ($LASTEXITCODE -ne 0) { throw "Failed to fetch $RemotePath from $ServerAlias" }
    }
} else {
    throw "InputFile '$InputFile' not found locally. Pass a valid path or specify -ServerAlias and -RemoteDir."
}

$Stem    = [System.IO.Path]::GetFileNameWithoutExtension($LocalInput)
$OutPath = Join-Path $OutDir "${Stem}_Faithful_1080p.mp4"
$CmpPath = Join-Path $OutDir "${Stem}_Compare_Orig_Faithful.mp4"

$PyArgs = @(
    $ScriptPath,
    "--input", $LocalInput,
    "--output", $OutPath,
    "--model-dir", $ModelDir,
    "--color", $Color.ToString([System.Globalization.CultureInfo]::InvariantCulture),
    "--cas", $Cas.ToString([System.Globalization.CultureInfo]::InvariantCulture)
)
if ($Compare) {
    $PyArgs += @("--compare", $CmpPath)
}

Write-Host "`n[2/3] Running Faithful Identity-Safe Restoration..." -ForegroundColor Yellow
& $VenvPy @PyArgs
if ($LASTEXITCODE -ne 0) { throw "faithful_restore.py failed with exit code $LASTEXITCODE" }

if ($ServerAlias -ne "" -and $RemoteDir -ne "") {
    Write-Host "`n[3/3] Uploading output(s) to '${ServerAlias}:${RemoteDir}/outputs/'..." -ForegroundColor Cyan
    $ToUpload = @($OutPath)
    if ($Compare -and (Test-Path $CmpPath)) { $ToUpload += $CmpPath }
    foreach ($u in $ToUpload) {
        $f = Get-Item $u
        Write-Host "  Uploading $($f.Name) ($([math]::Round($f.Length/1MB, 1)) MB)..."
        $RemoteDest = "$RemoteDir/outputs/$($f.Name)".Replace("'", "'\''")
        cmd /c "ssh $ServerAlias ""cat > '$RemoteDest'"" < ""$($f.FullName)"""
        if ($LASTEXITCODE -ne 0) { Write-Warning "Upload failed for $($f.Name) - saved locally at $u" }
    }
}

Write-Host "`nDONE! Restored video: $OutPath" -ForegroundColor Green
if ($Compare -and (Test-Path $CmpPath)) {
    Write-Host "Side-by-side compare: $CmpPath" -ForegroundColor Green
}
