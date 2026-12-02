DK 影片快筛 — Docker 部署说明（桌面端 + NAS 通用）
================================================

一、最省心的启动方式（推荐优先看这里）
--------------------------------------
1. 桌面电脑（Windows / macOS，已安装 Docker Desktop）：
   - Windows：直接双击根目录「桌面一键配置启动.bat」
     自动弹出系统「选择文件夹」图形窗口，连续选择任意盘符或电影目录、
     选「可读可删(rw)」或「只读仅浏览(:ro)」，自动生成配置并打开浏览器。
   - macOS / Linux：终端执行 chmod +x scripts/setup-desktop.sh && ./scripts/setup-desktop.sh
     （macOS 会弹出 Finder 选择文件夹；外接移动硬盘需在系统隐私设置授予 Docker「完全磁盘访问权限」）。

2. NAS 部署（飞牛 fnOS / 群晖 / 绿联 / 极空间 / Unraid / Linux）：
   - 推荐只把总影片父目录挂载一次到容器 `/media`（例如 `/vol1/1000/影视:/media`）。
   - 多块硬盘或不同共享文件夹可挂到 `/media/<真实目录名>`，只想浏览不删除请在末尾加 `:ro`。
   - 需要非 root 权限或匹配 NAS ACL 时，在环境变量填入 `PUID=1000`、`PGID=1000`、`UMASK=022`。
   - 参考模板：`docker-compose.yml` 与 `release/fnos-compose.yml`。

二、离线镜像导入与手动启动（无外网构建环境，linux/amd64）
----------------------------------------------------------
新版离线包（已内置通用目录授权、WebP 原尺寸截图、动态并发与 PUID/PGID 支持，标签为 dk-film-sieve:latest）：
- dk-film-sieve-latest.tar       （223,542,272 B，约 213 MB；NAS 网页「本地镜像 → 导入」推荐用这个）
  SHA-256: d43e5d3d92d2b05427770e158f5ebfcdb00f95996932f4a0e0fd0b6cd8468d7f
- dk-film-sieve-latest.tar.gz    （220,869,125 B，约 211 MB；命令行 docker load 支持直接导入）
  SHA-256: f421ecf76022771866eac5960737de6c8ea2a1b40d8f39d42305ee3dca3603e6
- 对应校验文件：dk-film-sieve-latest.tar.sha256 / dk-film-sieve-latest.tar.gz.sha256

导入命令 / 步骤：
- 图形界面：NAS Docker → 本地镜像 → 导入 → 选择 dk-film-sieve-latest.tar
- 命令行：  docker load -i dk-film-sieve-latest.tar
            # 或 docker load -i dk-film-sieve-latest.tar.gz
- 启动服务：
  1) 桌面端可直接双击根目录「桌面一键配置启动.bat」（或运行 ./scripts/setup-desktop.sh），会自动识别已导入的 dk-film-sieve:latest 并跳过重新构建；
  2) 手动 Compose 启动：复制 `.env.example` 为 `.env`，修改 `APP_PASSWORD`、`DATA_DIR`、`MOVIES_ROOT`，然后执行：
     `docker compose up -d --no-build`（不要加 `--build`）
  3) 打开浏览器访问 `http://IP:8686`

三、登录后的「一键目录授权」
----------------------------
- 登录网页后，空库首页直接点「一键添加媒体目录」，或前往「设置 → 浏览并批量添加媒体目录」：
  - 支持直接导入 `/media` 根目录，或勾选多个子文件夹点「一键添加全部目录 / 一键添加已选目录」并立即扫描；
  - 列表会明确标注每个目录的当前 Docker 授权状态：`可读可删` / `仅浏览(只读)` / `无权限`；
  - 支持单目录排除子文件夹（如 `手机相册`）与全局排除目录名；
  - 截图采用原片分辨率 WebP 缓存（兼容保留已有旧 `.jpg` 缓存免重截），并发上限按设备 CPU 与内存自适应。

四、备份与安全提示
------------------
- 定期备份 `DATA_DIR`（内含 `app.db` 数据库、截图缓存、`logs/`、`.session_secret`）。
- 删除源影片不可恢复，只有在「不保留」页二次确认后才会真正删除本地/NAS 文件。
- 请仅在局域网内使用，勿将服务端口直接映射到公网。

完整说明见项目根目录 README.md。
