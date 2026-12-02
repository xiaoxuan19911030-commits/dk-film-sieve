#Requires -Version 5.1
param(
    [switch]$SkipAppBuild,
    [switch]$CopyToDesktop
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$Version = (Get-Content (Join-Path $Root 'VERSION') -Raw).Trim()
if (-not $Version) {
    throw 'VERSION 文件为空'
}

if (-not $SkipAppBuild) {
    $buildArgs = @('-ExecutionPolicy', 'Bypass', '-File', (Join-Path $Root 'scripts\build-desktop-win.ps1'))
    if ($CopyToDesktop) {
        $buildArgs += '-CopyToDesktop'
    }
    & powershell @buildArgs
    if ($LASTEXITCODE -ne 0) {
        throw '桌面端应用构建失败'
    }
}

$DistExe = Join-Path $Root 'dist\DK影片快筛\DK影片快筛.exe'
if (-not (Test-Path $DistExe)) {
    throw "未找到桌面端构建产物：$DistExe"
}

$IsccCandidates = @(
    'C:\Program Files (x86)\Inno Setup 6\ISCC.exe',
    'C:\Program Files\Inno Setup 6\ISCC.exe',
    (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe')
)
$Iscc = $IsccCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $Iscc) {
    $cmd = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($cmd) { $Iscc = $cmd.Source }
}
if (-not $Iscc) {
    throw '未找到 Inno Setup 6 (ISCC.exe)，请先运行 winget install JRSoftware.InnoSetup'
}

$IssPath = Join-Path $Root 'desktop\installer.iss'
$FlagPath = Join-Path $Root 'desktop\installed.flag'
$ReleaseDir = Join-Path $Root 'release'
New-Item -ItemType Directory -Force -Path $ReleaseDir | Out-Null

# Inno Setup 脚本包含中文字符，确保以 UTF-8 BOM 保存
$IssContent = Get-Content $IssPath -Raw -Encoding UTF8
[System.IO.File]::WriteAllText($IssPath, $IssContent, (New-Object System.Text.UTF8Encoding($true)))

"installed=true`nversion=$Version`n" | Set-Content -Path $FlagPath -Encoding ASCII
try {
    Write-Host "[Installer] 使用 Inno Setup 6 编译安装包 (v$Version)..." -ForegroundColor Cyan
    & $Iscc "/DAppVersion=$Version" $IssPath
    if ($LASTEXITCODE -ne 0) {
        throw "ISCC 编译安装包失败：$LASTEXITCODE"
    }
} finally {
    Remove-Item $FlagPath -Force -ErrorAction SilentlyContinue
}

$InstallerName = "DK-Film-Sieve-Setup-v$Version-win64.exe"
$InstallerPath = Join-Path $ReleaseDir $InstallerName
if (-not (Test-Path $InstallerPath)) {
    throw "未生成预期安装包：$InstallerPath"
}

$Hash = (Get-FileHash $InstallerPath -Algorithm SHA256).Hash.ToLowerInvariant()
[System.IO.File]::WriteAllText(
    "$InstallerPath.sha256",
    "$Hash  $InstallerName`n",
    [System.Text.UTF8Encoding]::new($false)
)

$SizeMB = [math]::Round((Get-Item $InstallerPath).Length / 1MB, 1)
Write-Host "BUILD_INSTALLER_OK: $InstallerPath ($SizeMB MB, SHA256=$Hash)" -ForegroundColor Green
