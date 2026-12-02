# dev-frontend.ps1 — 启动前端 Vite 开发服务器
#
# 用法（在项目根目录打开 PowerShell）：
#   powershell -ExecutionPolicy Bypass -File .\scripts\dev-frontend.ps1
#   powershell -ExecutionPolicy Bypass -File .\scripts\dev-frontend.ps1 -Port 5173
#
# 说明：
#   - 需要 Node.js 20+（推荐 22 LTS）。
#   - 前端开发服务器的 /api 代理应指向 http://127.0.0.1:8080（见前端 Vite 配置），
#     联调前先运行 scripts\dev-backend.ps1。
#   - 首次运行缺少 node_modules 时会在 frontend 目录内执行 npm ci/install，
#     只安装依赖，不接触影片、数据目录或 NAS。

param(
    [int]$Port = 5173
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$frontend = Join-Path $root "frontend"

if (-not (Test-Path (Join-Path $frontend "package.json"))) {
    Write-Host "frontend\package.json 尚未生成，请等前端开发任务完成后再启动。" -ForegroundColor Yellow
    exit 1
}
if (-not (Get-Command node.exe -ErrorAction SilentlyContinue)) {
    throw "未找到 Node.js，请安装 Node.js 22 LTS 后重开终端。"
}
# 使用 npm.cmd，避免 Windows 执行策略拦截 npm.ps1
$npm = Get-Command npm.cmd -ErrorAction SilentlyContinue
if (-not $npm) {
    throw "未找到 npm.cmd，请检查 Node.js 安装是否完整。"
}

if (-not (Test-Path (Join-Path $frontend "node_modules"))) {
    Write-Host "首次运行：安装前端依赖 ..." -ForegroundColor Cyan
    Push-Location $frontend
    try {
        if (Test-Path (Join-Path $frontend "package-lock.json")) {
            & $npm.Source ci --no-audit --no-fund
        }
        else {
            & $npm.Source install --no-audit --no-fund
        }
        if ($LASTEXITCODE -ne 0) { throw "前端依赖安装失败（退出码 $LASTEXITCODE）。" }
    }
    finally {
        Pop-Location
    }
}

Write-Host "前端开发服务器：http://127.0.0.1:$Port（/api 代理到 127.0.0.1:8080）" -ForegroundColor Cyan
Push-Location $frontend
try {
    & $npm.Source run dev -- --port $Port
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}
