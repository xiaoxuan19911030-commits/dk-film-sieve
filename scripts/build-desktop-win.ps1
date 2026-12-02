#Requires -Version 5.1
param(
    [string]$PythonExe = '',
    [switch]$CopyToDesktop
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

function Resolve-BuildPython {
    param([string]$Requested)
    if ($Requested) {
        if (-not (Test-Path $Requested)) {
            throw "指定的 Python 不存在：$Requested"
        }
        return (Resolve-Path $Requested).Path
    }
    $uvCmd = Get-Command uv -ErrorAction SilentlyContinue
    if ($uvCmd) {
        try {
            $uvPy = (& uv python find 3.12 2>$null | Select-Object -First 1)
            if ($uvPy -and (Test-Path $uvPy.Trim())) {
                return $uvPy.Trim()
            }
        } catch {
            # 忽略，继续尝试其他来源
        }
    }
    foreach ($candidate in @('python', 'python3')) {
        $cmd = Get-Command $candidate -ErrorAction SilentlyContinue
        if ($cmd) {
            return $cmd.Source
        }
    }
    $pyLauncher = Get-Command py -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        try {
            $py312 = (& py -3.12 -c "import sys; print(sys.executable)" 2>$null | Select-Object -First 1)
            if ($py312 -and (Test-Path $py312.Trim())) {
                return $py312.Trim()
            }
        } catch {
            # 忽略
        }
    }
    throw '未找到 Python 3.12+，请通过 -PythonExe 指定 Python 路径或先安装 Python 3.12'
}

$ResolvedPython = Resolve-BuildPython -Requested $PythonExe
$VenvDir = Join-Path $Root '.venv-desktop'
$VenvPy = Join-Path $VenvDir 'Scripts\python.exe'

Write-Host "[1/6] 检查并准备桌面打包环境 (.venv-desktop) [$ResolvedPython]..." -ForegroundColor Cyan
if (-not (Test-Path $VenvPy)) {
    $uvCmd = Get-Command uv -ErrorAction SilentlyContinue
    if ($uvCmd) {
        & uv venv $VenvDir --python $ResolvedPython
    } else {
        & $ResolvedPython -m venv $VenvDir
    }
    if ($LASTEXITCODE -ne 0) { throw '创建 .venv-desktop 虚拟环境失败' }
}

$uvInstaller = Get-Command uv -ErrorAction SilentlyContinue
if ($uvInstaller) {
    & uv pip install --python $VenvPy -r (Join-Path $Root 'backend\requirements.txt') pywebview pyinstaller pillow pystray
} else {
    & $VenvPy -m pip install -r (Join-Path $Root 'backend\requirements.txt') pywebview pyinstaller pillow pystray
}
if ($LASTEXITCODE -ne 0) { throw '安装桌面端依赖失败' }

Write-Host '[2/6] 构建前端静态资源 (frontend/dist)...' -ForegroundColor Cyan
Push-Location (Join-Path $Root 'frontend')
try {
    & npm.cmd run build
    if ($LASTEXITCODE -ne 0) { throw '前端构建失败' }
} finally {
    Pop-Location
}

Write-Host '[3/6] 生成应用图标 (desktop/icon.ico)...' -ForegroundColor Cyan
& $VenvPy (Join-Path $Root 'desktop\make_icon.py')
if ($LASTEXITCODE -ne 0) { throw '生成图标失败' }

Write-Host '[4/6] 使用 PyInstaller 打包桌面版 DK影片快筛.exe ...' -ForegroundColor Cyan
$DistApp = Join-Path $Root 'dist\DK影片快筛'
if (Test-Path $DistApp) {
    Remove-Item $DistApp -Recurse -Force
}

& $VenvPy -m PyInstaller `
    --noconfirm `
    --clean `
    --onedir `
    --windowed `
    --name 'DK影片快筛' `
    --icon (Join-Path $Root 'desktop\icon.ico') `
    --paths (Join-Path $Root 'backend') `
    --add-data "$(Join-Path $Root 'frontend\dist');static" `
    --add-data "$(Join-Path $Root 'VERSION');." `
    --add-data "$(Join-Path $Root 'desktop\icon.ico');." `
    --collect-all webview `
    --collect-all pythonnet `
    --collect-all clr_loader `
    --collect-all pystray `
    --hidden-import pystray._win32 `
    --hidden-import uvicorn.logging `
    --hidden-import uvicorn.loops.auto `
    --hidden-import uvicorn.protocols.http.auto `
    --hidden-import uvicorn.protocols.http.h11_impl `
    --hidden-import uvicorn.lifespan.on `
    --hidden-import multipart `
    (Join-Path $Root 'desktop\launcher.py')
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller 打包失败' }

Write-Host '[5/6] 打包内置 FFmpeg / FFprobe 并生成使用说明...' -ForegroundColor Cyan
$BinDir = Join-Path $DistApp 'bin'
New-Item -ItemType Directory -Force -Path $BinDir | Out-Null

function Resolve-RealBinary {
    param([string]$CmdName)
    $cmd = Get-Command $CmdName -ErrorAction Stop
    $item = Get-Item $cmd.Source
    if ($item.LinkType -and $item.Target) {
        $target = if ($item.Target -is [array]) { $item.Target[0] } else { $item.Target }
        if (Test-Path $target) { return $target }
    }
    if ($item.Length -gt 0) { return $item.FullName }
    throw "无法找到真实的 $CmdName 可执行文件"
}

$FfmpegReal = Resolve-RealBinary 'ffmpeg'
$FfprobeReal = Resolve-RealBinary 'ffprobe'
Copy-Item $FfmpegReal (Join-Path $BinDir 'ffmpeg.exe') -Force
Copy-Item $FfprobeReal (Join-Path $BinDir 'ffprobe.exe') -Force

$UsageText = @'
DK 影片快筛（Windows 桌面版）
===========================

1. 使用方法
   - 直接运行「DK影片快筛.exe」即可打开独立软件窗口；
   - 无需安装 Docker、Python 或 FFmpeg，也无需输入登录密码；
   - 首次打开后直接点击「选择本地影片文件夹」，可一次勾选电脑任意磁盘或移动硬盘目录。

2. 数据、缓存与后台托盘
   - 安装版默认将数据库保存在 `%LOCALAPPDATA%\DKFilmSieve\data`，升级安装不会覆盖数据；
   - 绿色便携版可将数据库保存在同级目录 `data\` 中；截图保存目录可在软件「设置 -> 缓存与存储」中自定义到其他磁盘并一键迁移；
   - 点击窗口右上角关闭（×）时程序会最小化到右下角系统状态栏托盘，继续后台扫描与生成截图；
   - 双击托盘图标可重新显示主窗口，右键托盘图标选择「退出程序」才会完全退出服务。

3. 删除安全提示
   - 筛选时的「保留 / 不保留 / 未分类」只记录在本地数据库，不会移动或重命名原片；
   - 只有进入「不保留」页面点击删除并二次确认后，才会真正删除磁盘上的源视频文件。
'@
[System.IO.File]::WriteAllText((Join-Path $DistApp '使用说明.txt'), $UsageText, (New-Object System.Text.UTF8Encoding($true)))

if ($CopyToDesktop) {
    $DesktopTarget = Join-Path ([Environment]::GetFolderPath('Desktop')) 'DK影片快筛'
    Write-Host "[6/6] 同步到桌面 ($DesktopTarget)（保留已有 data/）..." -ForegroundColor Cyan
    New-Item -ItemType Directory -Force -Path $DesktopTarget | Out-Null
    robocopy $DistApp $DesktopTarget /MIR /XD data /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "复制到桌面失败：$LASTEXITCODE" }
    Write-Host "BUILD_DESKTOP_OK: $DesktopTarget\DK影片快筛.exe" -ForegroundColor Green
} else {
    Write-Host "[6/6] 构建完成（未复制到桌面；如需同步请追加 -CopyToDesktop）。" -ForegroundColor Cyan
    Write-Host "BUILD_DESKTOP_OK: $(Join-Path $DistApp 'DK影片快筛.exe')" -ForegroundColor Green
}
