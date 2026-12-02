# dev-backend.ps1 — 启动后端本地开发服务器（FastAPI/uvicorn，热重载）
#
# 用法（在项目根目录打开 PowerShell）：
#   powershell -ExecutionPolicy Bypass -File .\scripts\dev-backend.ps1
#   powershell -ExecutionPolicy Bypass -File .\scripts\dev-backend.ps1 -Port 8080 -NoReload
#
# 前置：
#   python -m venv .venv
#   .\.venv\Scripts\python.exe -m pip install -r backend\requirements-dev.txt
#
# 本地开发使用项目根目录下的 .dev-data / .dev-media，不会读写 fnOS 上的正式数据。
# 本脚本只启动开发服务器，不做任何部署或删除操作。

param(
    [int]$Port = 8080,
    [switch]$NoReload
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"

if (-not (Test-Path $python)) {
    Write-Host "未找到 .venv，请先执行：" -ForegroundColor Yellow
    Write-Host "  python -m venv .venv"
    Write-Host "  .\.venv\Scripts\python.exe -m pip install -r backend\requirements-dev.txt"
    exit 1
}
if (-not (Test-Path (Join-Path $root "backend\app\main.py"))) {
    Write-Host "backend\app\main.py 尚未生成，请等后端开发任务完成后再启动。" -ForegroundColor Yellow
    exit 1
}
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
    Write-Host "警告：PATH 中未找到 ffmpeg，截图与时长探测会失败。Windows 可执行 winget install Gyan.FFmpeg，装好后重开终端。" -ForegroundColor Yellow
}

# 本地开发路径（相对项目根目录），与容器内 /data、/media 无关
$env:DATA_DIR = Join-Path $root ".dev-data"
$env:MEDIA_ROOT = Join-Path $root ".dev-media"
$env:STATIC_DIR = Join-Path $root "frontend\dist"
if (-not $env:APP_PASSWORD) {
    $env:APP_PASSWORD = "dev-only-password"
    Write-Host "未设置 APP_PASSWORD，本次使用开发占位密码 dev-only-password（仅本机开发）。" -ForegroundColor Yellow
}
if (-not (Test-Path $env:MEDIA_ROOT)) {
    New-Item -ItemType Directory -Path $env:MEDIA_ROOT | Out-Null
}

$uvicornArgs = @("-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", $Port)
if (-not $NoReload) { $uvicornArgs += "--reload" }

Write-Host "后端开发服务器：http://127.0.0.1:$Port" -ForegroundColor Cyan
Write-Host "数据目录：$env:DATA_DIR"
Write-Host "媒体目录：$env:MEDIA_ROOT"
Push-Location (Join-Path $root "backend")
try {
    & $python @uvicornArgs
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}
