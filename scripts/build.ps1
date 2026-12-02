# build.ps1 — 构建 DK 影片快筛 Docker 镜像（只构建，不启动、不部署、不接触数据）
#
# 用法（在项目根目录打开 PowerShell）：
#   powershell -ExecutionPolicy Bypass -File .\scripts\build.ps1
#   powershell -ExecutionPolicy Bypass -File .\scripts\build.ps1 -Tag dk-film-sieve:1.0.0
#   powershell -ExecutionPolicy Bypass -File .\scripts\build.ps1 -NoCache
#
# 构建完成后由你自己执行 docker compose up -d（本脚本不会启动容器）。

param(
    [string]$Tag = "dk-film-sieve:latest",
    [switch]$NoCache
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw "未找到 docker 命令：请先安装并启动 Docker（fnOS 可在应用中心安装 Docker）。"
}

# 只读检查构建必需文件是否就绪（缺少时给出明确提示，而不是让 docker build 深处报错）
$required = @(
    "Dockerfile",
    "VERSION",
    "backend\requirements.txt",
    "backend\app\main.py",
    "frontend\package.json"
)
$missing = @($required | Where-Object { -not (Test-Path (Join-Path $root $_)) })
if ($missing.Count -gt 0) {
    Write-Host "构建前置文件缺失：" -ForegroundColor Yellow
    $missing | ForEach-Object { Write-Host "  - $_" }
    Write-Host "说明：backend/app/main.py 与 frontend/package.json 由开发任务产出，请等对应代码完成后再构建。" -ForegroundColor Yellow
    exit 1
}
if (-not (Test-Path (Join-Path $root "frontend\package-lock.json"))) {
    Write-Host "提示：未发现 frontend/package-lock.json，将退化为 npm install（建议前端补提交锁文件后重建）。" -ForegroundColor Yellow
}

$dockerArgs = @("build", "-t", $Tag)
if ($NoCache) { $dockerArgs += "--no-cache" }
$dockerArgs += "."

Write-Host "开始构建镜像 $Tag ..." -ForegroundColor Cyan
Write-Host "docker $($dockerArgs -join ' ')"
& docker @dockerArgs
if ($LASTEXITCODE -ne 0) {
    throw "docker build 失败（退出码 $LASTEXITCODE），请查看上方输出。"
}

$imageId = & docker image inspect $Tag --format "{{.Id}}"
Write-Host "构建完成：$Tag" -ForegroundColor Green
Write-Host "镜像 ID：$imageId"
Write-Host "下一步：确认 .env 已配置 APP_PASSWORD 等，再执行 docker compose up -d"
