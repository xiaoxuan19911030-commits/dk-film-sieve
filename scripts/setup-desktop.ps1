#Requires -Version 5.1
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()

$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

$EnvFile = Join-Path $ProjectRoot '.env'
$MountsFile = Join-Path $ProjectRoot 'desktop-mounts.json'
$ComposeLocalFile = Join-Path $ProjectRoot 'docker-compose.desktop.local.yml'

Write-Host '============================================================' -ForegroundColor Cyan
Write-Host '  DK 影片快筛 - 桌面 Docker 一键授权与启动向导 (Windows)' -ForegroundColor Cyan
Write-Host '============================================================' -ForegroundColor Cyan
Write-Host ''

# 1. 检查 Docker 与 Docker Engine 状态
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Write-Host '[错误] 未检测到 docker 命令。请先安装 Docker Desktop（Windows）后重试。' -ForegroundColor Red
    exit 1
}

try {
    docker info --format '{{.ServerVersion}}' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'docker info failed' }
} catch {
    Write-Host '[错误] Docker Desktop 尚未启动，或当前用户无权连接 Docker Engine。' -ForegroundColor Red
    Write-Host '       请先打开 Docker Desktop 等待左下角变为绿色 Running 后，再双击本脚本。' -ForegroundColor Yellow
    exit 1
}

function ConvertTo-DockerHostPath {
    param([Parameter(Mandatory = $true)][string]$WinPath)
    $normalized = $WinPath.Trim() -replace '\\', '/'
    if ($normalized.Length -gt 3) {
        $normalized = $normalized.TrimEnd('/')
    }
    return $normalized
}

function Get-UniqueContainerName {
    param(
        [Parameter(Mandatory = $true)][string]$HostPath,
        [Parameter(Mandatory = $true)][System.Collections.Generic.HashSet[string]]$UsedNames
    )
    $clean = $HostPath.TrimEnd('/', '\')
    if ($clean -match '^([A-Za-z]):$') {
        $base = "$($Matches[1].ToUpperInvariant())盘"
    } else {
        $base = Split-Path -Leaf $clean
        if (-not $base) { $base = 'videos' }
    }
    $base = ($base -replace '[:*?"<>|\\/\s]+', '_').Trim('_')
    if (-not $base) { $base = 'videos' }
    $candidate = $base
    $idx = 2
    while ($UsedNames.Contains($candidate.ToLowerInvariant())) {
        $candidate = "${base}_${idx}"
        $idx++
    }
    [void]$UsedNames.Add($candidate.ToLowerInvariant())
    return $candidate
}

function Pick-FolderGui {
    param([string]$Description = '请选择包含影片的文件夹（或整个磁盘根目录）')
    $owner = New-Object System.Windows.Forms.Form
    $owner.TopMost = $true
    $owner.StartPosition = [System.Windows.Forms.FormStartPosition]::CenterScreen
    $owner.ShowInTaskbar = $false
    $owner.Size = New-Object System.Drawing.Size(1, 1)
    $owner.Opacity = 0

    $dialog = New-Object System.Windows.Forms.FolderBrowserDialog
    $dialog.Description = $Description
    $dialog.ShowNewFolderButton = $false

    try {
        $result = $dialog.ShowDialog($owner)
        if ($result -eq [System.Windows.Forms.DialogResult]::OK -and $dialog.SelectedPath) {
            return $dialog.SelectedPath
        }
        return $null
    } finally {
        $dialog.Dispose()
        $owner.Dispose()
    }
}

function Test-DockerImageExists {
    param([Parameter(Mandatory = $true)][string]$Ref)
    cmd /c "docker image inspect $Ref >nul 2>&1"
    return ($LASTEXITCODE -eq 0)
}

# 2. 读取历史目录选择或弹窗交互挑选文件夹
$mounts = [System.Collections.Generic.List[object]]::new()
$usedNames = [System.Collections.Generic.HashSet[string]]::new()
$needPick = $true

if (Test-Path $MountsFile) {
    try {
        $savedRaw = Get-Content -Path $MountsFile -Raw -Encoding UTF8 | ConvertFrom-Json
        $savedList = @($savedRaw)
        if ($savedList.Count -gt 0) {
            Write-Host '检测到上次保存的授权目录列表：' -ForegroundColor Green
            foreach ($entry in $savedList) {
                $modeText = if ($entry.readonly) { '只读(:ro)' } else { '读写(可删)' }
                Write-Host ("  - {0} -> /media/{1} [{2}]" -f $entry.host_path, $entry.container_name, $modeText)
            }
            Write-Host ''
            $choice = Read-Host '直接沿用以上目录按 [Enter]；追加目录输入 [A]；清空重选输入 [R]'
            $choiceTrim = $choice.Trim().ToUpperInvariant()
            if ($choiceTrim -ne 'R') {
                foreach ($entry in $savedList) {
                    $mounts.Add([pscustomobject]@{
                        host_path      = [string]$entry.host_path
                        container_name = [string]$entry.container_name
                        readonly       = [bool]$entry.readonly
                    })
                    [void]$usedNames.Add(([string]$entry.container_name).ToLowerInvariant())
                }
                if ($choiceTrim -ne 'A') {
                    $needPick = $false
                }
            }
        }
    } catch {
        Write-Host '[提示] 历史配置文件解析失败，将重新选择目录。' -ForegroundColor Yellow
    }
}

if ($needPick) {
    Write-Host ''
    Write-Host '请在弹出的系统窗口中选择需要授权给 DK 影片快筛 的本地影片文件夹：' -ForegroundColor Cyan
    while ($true) {
        $picked = Pick-FolderGui -Description ("请选择影片文件夹（已选 {0} 个，点击取消结束选择）" -f $mounts.Count)
        if (-not $picked) {
            if ($mounts.Count -eq 0) {
                Write-Host '[取消] 未选择任何影片目录，已退出。' -ForegroundColor Yellow
                exit 1
            }
            break
        }
        $dockerHost = ConvertTo-DockerHostPath -WinPath $picked
        $dup = $mounts | Where-Object { $_.host_path.Equals($dockerHost, [System.StringComparison]::OrdinalIgnoreCase) }
        if ($dup) {
            Write-Host "  [跳过] 该目录已在列表中：$dockerHost" -ForegroundColor Yellow
        } else {
            $cname = Get-UniqueContainerName -HostPath $dockerHost -UsedNames $usedNames
            $rwChoice = Read-Host "  已选「$dockerHost」→ /media/$cname。允许在网页删除原片？[Y]读写(默认) / [N]只读仅浏览"
            $isRo = ($rwChoice.Trim().ToUpperInvariant() -eq 'N')
            $mounts.Add([pscustomobject]@{
                host_path      = $dockerHost
                container_name = $cname
                readonly       = $isRo
            })
            $modeLabel = if ($isRo) { '只读(:ro)' } else { '读写(可删)' }
            Write-Host ("  [+] 已添加：{0} -> /media/{1} [{2}]" -f $dockerHost, $cname, $modeLabel) -ForegroundColor Green
        }
        $more = Read-Host '继续选择下一个影片文件夹？[Y]继续 / [N]选好了(直接回车默认选好了)'
        if ($more.Trim().ToUpperInvariant() -ne 'Y') {
            break
        }
    }
}

# 3. 读写 .env（端口、登录密码、DATA_DIR）
$envMap = [ordered]@{}
if (Test-Path $EnvFile) {
    foreach ($line in Get-Content -Path $EnvFile -Encoding UTF8) {
        if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)=(.*)$') {
            $envMap[$Matches[1]] = $Matches[2].Trim()
        }
    }
}

$defaultPort = if ($envMap.Contains('APP_PORT') -and $envMap['APP_PORT']) { $envMap['APP_PORT'] } else { '8686' }
$portInput = (Read-Host "网页访问端口（直接回车使用 $defaultPort）").Trim()
$appPort = if ($portInput) { $portInput } else { $defaultPort }
$parsedPort = 0
if (-not [int]::TryParse($appPort, [ref]$parsedPort) -or $parsedPort -lt 1 -or $parsedPort -gt 65535) {
    Write-Host "[错误] 端口号不合法：$appPort" -ForegroundColor Red
    exit 1
}

$existingPass = if ($envMap.Contains('APP_PASSWORD')) { $envMap['APP_PASSWORD'].Trim('"') } else { '' }
if ($existingPass -and $existingPass -notmatch 'CHANGE_ME') {
    $passPrompt = Read-Host '登录密码（已配置过，直接回车保持原密码，或输入新密码）'
    $appPassword = if ($passPrompt.Trim()) { $passPrompt.Trim() } else { $existingPass }
} else {
    $passPrompt = Read-Host '请设置网页登录密码（直接回车默认 123456）'
    $appPassword = if ($passPrompt.Trim()) { $passPrompt.Trim() } else { '123456' }
}

$defaultDataDir = ConvertTo-DockerHostPath -WinPath (Join-Path $ProjectRoot 'data')
$dataDir = if ($envMap.Contains('DATA_DIR') -and $envMap['DATA_DIR']) {
    ConvertTo-DockerHostPath -WinPath $envMap['DATA_DIR']
} else {
    $defaultDataDir
}

if (-not (Test-Path $dataDir)) {
    New-Item -ItemType Directory -Force -Path $dataDir | Out-Null
}

$sessionSecret = if ($envMap.Contains('SESSION_SECRET') -and $envMap['SESSION_SECRET'] -and ($envMap['SESSION_SECRET'] -notmatch 'CHANGE_ME')) {
    $envMap['SESSION_SECRET']
} else {
    [guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')
}

$quotedPass = if ($appPassword -match '[\s#]') { "`"$appPassword`"" } else { $appPassword }
$envContent = @(
    "# 由 桌面一键配置启动.bat 自动生成"
    "APP_PORT=$appPort"
    "APP_PASSWORD=$quotedPass"
    "SESSION_SECRET=$sessionSecret"
    "DATA_DIR=$dataDir"
    "TZ=Asia/Shanghai"
    "COOKIE_SECURE=false"
) -join "`r`n"
[System.IO.File]::WriteAllText($EnvFile, "$envContent`r`n", (New-Object System.Text.UTF8Encoding($false)))

$mountsJson = ConvertTo-Json -InputObject @($mounts) -Depth 4
[System.IO.File]::WriteAllText($MountsFile, $mountsJson, (New-Object System.Text.UTF8Encoding($false)))

# 4. 检查本地镜像；无镜像时自动导入当前目录或 release/ 下的离线包，再决定直启或构建
$imageRef = 'dk-film-sieve:latest'
$hasLatest = Test-DockerImageExists 'dk-film-sieve:latest'
$hasV1 = Test-DockerImageExists 'dk-film-sieve:1.0.0'

if (-not $hasLatest -and -not $hasV1) {
    $tarCandidates = @(
        (Join-Path $ProjectRoot 'dk-film-sieve-latest.tar'),
        (Join-Path $ProjectRoot 'dk-film-sieve-latest.tar.gz'),
        (Join-Path $ProjectRoot 'release\dk-film-sieve-latest.tar'),
        (Join-Path $ProjectRoot 'release\dk-film-sieve-latest.tar.gz'),
        (Join-Path $ProjectRoot 'dk-film-sieve-1.0.0.tar'),
        (Join-Path $ProjectRoot 'dk-film-sieve-1.0.0.tar.gz')
    )
    $foundTar = $tarCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
    if ($foundTar) {
        Write-Host "[导入] 检测到离线镜像包 $foundTar，正在自动导入 Docker（约需 10-30 秒）..." -ForegroundColor Cyan
        docker load -i $foundTar
        if ($LASTEXITCODE -ne 0) {
            Write-Host "[错误] 导入离线镜像包失败：$foundTar" -ForegroundColor Red
            exit 1
        }
        $hasLatest = Test-DockerImageExists 'dk-film-sieve:latest'
        $hasV1 = Test-DockerImageExists 'dk-film-sieve:1.0.0'
    }
}

$hasDockerfile = Test-Path (Join-Path $ProjectRoot 'Dockerfile')
$needBuild = $true
if ($hasLatest) {
    $needBuild = $false
} elseif ($hasV1) {
    $imageRef = 'dk-film-sieve:1.0.0'
    $needBuild = $false
} elseif (-not $hasDockerfile) {
    Write-Host '[错误] 未检测到本地镜像、离线镜像包 (.tar/.tar.gz) 或源码 Dockerfile，请确认分发包文件完整。' -ForegroundColor Red
    exit 1
}

$volumeLines = [System.Collections.Generic.List[string]]::new()
$volumeLines.Add('      - "${DATA_DIR:-./data}:/data"')
foreach ($m in $mounts) {
    $suffix = if ($m.readonly) { ':ro' } else { '' }
    $volumeLines.Add(('      - "{0}:/media/{1}{2}"' -f $m.host_path, $m.container_name, $suffix))
}

$serviceHeader = [System.Collections.Generic.List[string]]::new()
$serviceHeader.Add('# 由 scripts/setup-desktop.ps1 自动生成，可通过重新运行 桌面一键配置启动.bat 更新')
$serviceHeader.Add('services:')
$serviceHeader.Add('  dk-film-sieve:')
if ($hasDockerfile) {
    $serviceHeader.Add('    build:')
    $serviceHeader.Add('      context: .')
    $serviceHeader.Add('      dockerfile: Dockerfile')
} else {
    $serviceHeader.Add('    pull_policy: never')
}
$serviceHeader.Add("    image: $imageRef")

$composeLines = @($serviceHeader) + @(
    '    container_name: dk-film-sieve'
    '    restart: unless-stopped'
    '    ports:'
    '      - "${APP_PORT:-8686}:8080"'
    '    environment:'
    '      APP_PASSWORD: "${APP_PASSWORD}"'
    '      SESSION_SECRET: "${SESSION_SECRET:-}"'
    '      TZ: "${TZ:-Asia/Shanghai}"'
    '      DATA_DIR: /data'
    '      MEDIA_ROOT: /media'
    '      COOKIE_SECURE: "false"'
    '    volumes:'
) + $volumeLines + @(
    '    healthcheck:'
    '      test: ["CMD", "curl", "-fsS", "http://127.0.0.1:8080/api/health"]'
    '      interval: 30s'
    '      timeout: 5s'
    '      retries: 3'
    '      start_period: 40s'
    '    stop_grace_period: 30s'
)

[System.IO.File]::WriteAllText(
    $ComposeLocalFile,
    ($composeLines -join "`r`n") + "`r`n",
    (New-Object System.Text.UTF8Encoding($false))
)

Write-Host ''
Write-Host '[提示] 若在 Docker Desktop 设置中限制了 File Sharing，请确保上面选中的盘符已在 File Sharing 中勾选。' -ForegroundColor Cyan
if ($needBuild) {
    Write-Host '[启动] 本地暂无镜像，正在构建并启动容器（首次约需几分钟）...' -ForegroundColor Yellow
    docker compose -f $ComposeLocalFile up -d --build
} else {
    Write-Host "[启动] 使用本地镜像 $imageRef 启动/更新容器..." -ForegroundColor Green
    docker compose -f $ComposeLocalFile up -d --no-build
}
if ($LASTEXITCODE -ne 0) {
    Write-Host '[错误] Docker Compose 启动失败。常见原因：所选盘符未在 Docker Desktop -> Settings -> Resources -> File Sharing 中授权，或端口被占用。' -ForegroundColor Red
    exit 1
}

# 5. 等待 /api/health 就绪后打开浏览器
$url = "http://127.0.0.1:$appPort"
Write-Host "[等待] 正在检查服务健康状态 ($url/api/health)..." -ForegroundColor Cyan
$ready = $false
for ($i = 0; $i -lt 45; $i++) {
    try {
        $resp = Invoke-WebRequest -Uri "$url/api/health" -UseBasicParsing -TimeoutSec 2
        if ($resp.StatusCode -eq 200) {
            $ready = $true
            break
        }
    } catch {
        Start-Sleep -Seconds 1
    }
}

Write-Host ''
if ($ready) {
    Write-Host "启动成功！访问地址：$url" -ForegroundColor Green
    Write-Host '打开网页登录后，在筛选页或「设置 -> 浏览并批量添加媒体目录」直接勾选已挂载目录即可开始筛选。' -ForegroundColor Green
    Start-Process $url
} else {
    Write-Host "容器已启动，但健康检查尚未就绪。请稍后手动打开 $url 或运行 docker logs dk-film-sieve 排查。" -ForegroundColor Yellow
}
exit 0
