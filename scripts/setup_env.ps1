param(
    [string]$EnvName = "novel-translator",
    [string]$PythonVersion = "3.12",
    [switch]$CheckOnly
)

# Create or update the minimal conda environment used by the app.
# The local OCR engine (NDLOCR-Lite detector + 48px recognizer) is installed
# separately by scripts/install_ndlocr48.py into .cache/ndlocr48-venv; this
# script never installs PaddleOCR/PaddlePaddle/CUDA packages.
#
# Keep this file ASCII-only: Windows PowerShell 5.1 misreads UTF-8 scripts
# without a BOM, and native tools may write warnings to stderr, so explicit
# $LASTEXITCODE checks are used instead of ErrorActionPreference=Stop.
$ErrorActionPreference = "Continue"
$Root = Split-Path -Parent $PSScriptRoot
$UstcPypi = "https://pypi.mirrors.ustc.edu.cn/simple"
$UstcHost = "pypi.mirrors.ustc.edu.cn"

$condaCandidates = @(
    (Get-Command conda -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Source)
    "C:\ProgramData\Anaconda3\Scripts\conda.exe"
    "C:\ProgramData\Miniconda3\Scripts\conda.exe"
    (Join-Path $env:USERPROFILE "anaconda3\Scripts\conda.exe")
    (Join-Path $env:USERPROFILE "miniconda3\Scripts\conda.exe")
) | Where-Object { $_ -and (Test-Path -LiteralPath $_) }

if (-not $condaCandidates) {
    throw "Conda was not found. Install Anaconda/Miniconda or add conda to PATH."
}
$Conda = @($condaCandidates)[0]
Write-Host "Conda: $Conda"

function Get-EnvPath {
    param([string]$Name)
    $jsonText = & $Conda env list --json
    if ($LASTEXITCODE -ne 0) { throw "conda env list failed." }
    $json = $jsonText | ConvertFrom-Json
    return @($json.envs | Where-Object { (Split-Path -Leaf $_) -eq $Name } | Select-Object -First 1)[0]
}

$EnvPath = Get-EnvPath -Name $EnvName
if (-not $EnvPath -and $CheckOnly) {
    throw "Conda environment '$EnvName' does not exist."
}
if (-not $EnvPath) {
    Write-Host "[1/4] Creating conda environment '$EnvName' (Python $PythonVersion) from USTC..."
    & $Conda create -n $EnvName "python=$PythonVersion" pip -y --override-channels `
        -c "https://mirrors.ustc.edu.cn/anaconda/pkgs/main" `
        -c "https://mirrors.ustc.edu.cn/anaconda/pkgs/r"
    if ($LASTEXITCODE -ne 0) { throw "conda create failed." }
    $EnvPath = Get-EnvPath -Name $EnvName
}
if (-not $EnvPath) { throw "Environment '$EnvName' was not found after creation." }

$Python = Join-Path $EnvPath "python.exe"
if (-not (Test-Path -LiteralPath $Python)) { throw "Python was not found in $EnvPath" }
Write-Host "Environment: $EnvPath"

$versionTag = & $Python -c "import sys; print('%d%d' % (sys.version_info.major, sys.version_info.minor))"
if ($LASTEXITCODE -ne 0) { throw "Could not query the Python version." }
if ($versionTag.Trim() -ne "312") {
    throw "This project requires Python 3.12; found cp$($versionTag.Trim())."
}

if (-not $CheckOnly) {
    Write-Host "[2/4] Installing minimal runtime dependencies from USTC..."
    & $Python -m pip install --upgrade pip setuptools wheel -i $UstcPypi --trusted-host $UstcHost
    if ($LASTEXITCODE -ne 0) { throw "pip upgrade failed." }
    & $Python -m pip install -r (Join-Path $Root "requirements.txt") -i $UstcPypi --trusted-host $UstcHost --timeout 180 --retries 10
    if ($LASTEXITCODE -ne 0) { throw "requirements.txt installation failed." }

    Write-Host "[3/4] Installing developer tooling (ruff, uv) from USTC..."
    & $Python -m pip install -r (Join-Path $Root "requirements-dev.txt") -i $UstcPypi --trusted-host $UstcHost --timeout 180 --retries 10
    if ($LASTEXITCODE -ne 0) { throw "requirements-dev.txt installation failed." }
}

Write-Host "[4/4] Verifying conda environment..."
& $Python -c "import sys, httpx, numpy, PIL, websockets, dotenv; print(sys.executable); print('httpx', httpx.__version__, 'numpy', numpy.__version__, 'Pillow', PIL.__version__, 'websockets', websockets.__version__)"
if ($LASTEXITCODE -ne 0) { throw "Environment verification failed." }

Write-Host ""
Write-Host "Done."
Write-Host "Activate:  conda activate $EnvName"
Write-Host "CLI:       run_cli.bat -i <image_folder> -o <output_folder>"
Write-Host "GUI:       run_gui.bat (Godot 4.7 frontend + Python backend)"
Write-Host "OCR env:   python scripts\install_ndlocr48.py --device auto"
Write-Host "           (creates .cache\ndlocr48-venv with NDLOCR-Lite detector + 48px PyTorch CUDA/CPU)"
Write-Host "Reproducible install: python -m uv sync --locked"
