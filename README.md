# DK 影片快筛（DK Film Sieve）

> 一款专注**本地快速筛选大量影片**的轻量工具：自动扫描目录、用 FFmpeg 后台提取原片分辨率 WebP 截图，支持键盘极速分类、同文件夹批量筛选、原片在线预览与多重校验安全删除。
> 完全本地运行，不联网、不上传隐私数据，也提供 Docker / NAS 部署方案。

- 当前版本：**v2.0.0**（以根目录 [`VERSION`](VERSION) 为准）
- Windows 安装包下载：[**GitHub Releases 最新版下载**](https://github.com/xiaoxuan19911030-commits/dk-film-sieve/releases/latest)
- 接口与组件文档：[`docs/API_CONTRACT.md`](docs/API_CONTRACT.md) · [`docs/COMPONENT_CONTRACTS.md`](docs/COMPONENT_CONTRACTS.md) · [`docs/ACCEPTANCE_REPORT.md`](docs/ACCEPTANCE_REPORT.md)

---

## 目录

1. [下载与安装（Windows 桌面版，最推荐）](#1-下载与安装windows-桌面版最推荐)
2. [核心功能与 v2.0.0 亮点](#2-核心功能与-v200-亮点)
3. [快捷键与操作指南](#3-快捷键与操作指南)
4. [数据目录、自定义缓存与升级说明](#4-数据目录自定义缓存与升级说明)
5. [三个分类与删除安全机制](#5-三个分类与删除安全机制)
6. [NAS / Docker 部署指南（网页服务端）](#6-nas--docker-部署指南网页服务端)
7. [从源码开发、测试与自建安装包](#7-从源码开发测试与自建安装包)
8. [常见问题（FAQ）与安全建议](#8-常见问题faq与安全建议)
9. [使用协议与免责声明](#9-使用协议与免责声明)

---

## 1. 下载与安装（Windows 桌面版，最推荐）

Windows 10 / 11（64 位）用户无需安装 Python、Docker 或 FFmpeg：

1. 前往 [**Releases 页面**](https://github.com/xiaoxuan19911030-commits/dk-film-sieve/releases/latest) 下载 **`DK-Film-Sieve-Setup-v2.0.0-win64.exe`**（可选同时下载 `.sha256` 校验完整性）；
2. 双击运行安装向导，按提示完成安装（默认支持免管理员权限当前用户安装，升级覆盖安装不会清除已有分类数据）；
3. 启动软件后（自动打开原生桌面窗口，无需输入登录密码）：
   - 点击 **「选择本地文件夹」**，直接弹出系统文件夹选择框，勾选一个或多个本机硬盘 / 移动硬盘目录；
   - 软件后台自动扫描视频并生成预览截图；
   - 若想把截图缓存放到其他大容量硬盘（避免占用系统盘），前往 **「设置 → 缓存与存储 → 截图保存目录」** 一键修改并迁移已有截图。

> **系统托盘常驻**：点击窗口右上角关闭（`×`）会最小化到 Windows 右下角系统状态栏托盘，后台扫描和截图生成会继续运行；双击托盘图标恢复窗口，右键托盘图标选择 **「退出程序」** 才会完全关闭后台服务。

---

## 2. 核心功能与 v2.0.0 亮点

- **开箱即用的桌面客户端 + 跨平台 Docker 服务端**
  - 桌面端内嵌 Edge WebView2 独立窗口、FFmpeg / FFprobe 与本地 Web 服务；免密码免折腾路径映射；
  - 服务端镜像兼容飞牛 fnOS、群晖 Synology、绿联、极空间、Unraid、Linux 及 Windows / macOS Docker Desktop（支持 `PUID` / `PGID` / `UMASK`）。
- **原片分辨率 WebP 高效截图**
  - 取消旧版固定宽度限制，按视频真实分辨率以 WebP 压缩出图（兼容复用历史 `.jpg` 缓存免重建）；
  - 支持每部 `3–50` 张截图、画质 `1–10` 档，后台并发上限依据本机 CPU 核心数与内存自动计算。
- **高效率筛选工作台**
  - 顶部单行清晰展示文件名与完整路径（支持一键复制）；
  - 工具栏支持按**媒体库、截图状态、7 种排序方式（最慢/最大/最小/最长/最短/按文件夹/最新）、片名路径搜索**筛选，支持实时调节缩略图展示尺寸；
  - 支持 `P` / `空格` 弹窗在线预览原片（Range 断点拖动 + 非原生封装自动 FFmpeg 转码）。
- **同文件夹批量筛选**
  - 工具栏一键切换 **`同文件夹批量筛选`**（快捷键 `F`），在瀑布流中浏览同一文件夹下的全部直属影片；
  - 右侧高对比度 **`勾选保留 / 已选保留`** 按钮即时保存；底部专用悬浮栏提供 **`全部保留 (N)`**、**`其余标为不保留 (M)`**、**`撤回`** 与 **`退出批量`**。
- **左侧导航分类设置页**
  - 设置页划分为 **「媒体目录」「显示与截图」「扫描设置」「缓存与存储」「系统与概况」** 五大独立分类，直观不杂乱。

---

## 3. 快捷键与操作指南

| 快捷键 | 单部筛选模式 | 同文件夹批量筛选模式 |
| --- | --- | --- |
| `1` / `小键盘 1` | 标记为**保留**并切到下一部 | 当前文件夹**全部保留** |
| `2` / `小键盘 2` | 标记为**不保留**并切到下一部 | **其余标为不保留**（弹窗二次确认） |
| `3` / `小键盘 3` | 设为**未分类 / 跳过**并切到下一部 | — |
| `Z` / `Ctrl+Z` | **撤回**上一步分类操作 | **撤回**上一步批量操作 |
| `←` / `→` | 切换上一部 / 下一部 | 切换上一个 / 下一个文件夹 |
| `P` / `空格` | 弹窗在线**预览原片** | 预览当前影片原片 |
| `F` | 进入**同文件夹批量筛选** | 退出**同文件夹批量筛选** |
| `[` / `-` 与 `]` / `=` | 缩小 / 放大展示图列宽 | 缩小 / 放大瀑布流列宽 |
| `?` | 打开快捷键一览 | 打开快捷键一览 |
| `Esc` | 关闭大图灯箱 / 视频预览 / 弹窗 | 关闭大图灯箱 / 视频预览 / 弹窗 |

---

## 4. 数据目录、自定义缓存与升级说明

| 运行形态 | 数据库与配置目录 | 截图缓存保存目录 |
| --- | --- | --- |
| **Windows 安装版**（`Setup.exe`） | `%LOCALAPPDATA%\DKFilmSieve\data\` | 默认在 `%LOCALAPPDATA%\DKFilmSieve\data\screenshots\`，可在 **设置 → 缓存与存储** 改为任意磁盘并一键迁移 |
| **Windows 便携绿色版**（自带同级 `data/`） | 程序同级目录 `data\` | 默认在 `data\screenshots\`，同样支持在设置页修改与迁移 |
| **NAS / Docker 部署** | 容器 `/data`（对应宿主机 `DATA_DIR`） | 默认在 `/data/screenshots/`（支持在 `/data` 内指定子目录） |

- **升级保留数据**：安装新版本 `Setup.exe` 或重建 Docker 容器时，原有数据库 `app.db`（所有分类、目录配置、排除规则）与截图缓存均保留不丢失。
- **容量自动控制**：默认缓存上限 `20 GB`（`0` 为不限制），超出后后台优先清理最久未查看影片的截图缓存，绝不删除源影片。

---

## 5. 三个分类与删除安全机制

1. **三分类完全无损**：筛选时的「未分类 / 保留 / 不保留」仅写入本地数据库 `app.db`，**绝不会**移动、重命名或删除源影片。
2. **物理删除需二次确认**：只有进入顶部 **「不保留」** 页面手动勾选影片（支持全选当前筛选条件与按大小排序查看可释放空间）、点击删除并二次确认后，才会在后台逐个清理源文件。
3. **多重删除前安全校验**（任一条件不满足均拒绝删除并在任务面板写明原因）：
   - 影片当前分类必须为「不保留」且未标记缺失；
   - 源路径必须为真实常规文件（拒绝符号链接/目录/系统保护目录）；
   - 源路径必须仍位于用户当前授权的媒体目录范围内，且不得落入截图缓存或数据库目录；
   - 磁盘文件的大小与修改时间必须与扫描入库记录一致（防止扫描后文件被替换）。

---

## 6. NAS / Docker 部署指南（网页服务端）

适合 7×24 运行在飞牛 fnOS、群晖、绿联、极空间、Linux 服务器或 Docker Desktop。

### 方式一：桌面 Docker Desktop 一键向导

- **Windows**：双击根目录 [`桌面一键配置启动.bat`](桌面一键配置启动.bat)，通过系统窗口选择本地影片目录及读写（`rw`）/只读（`:ro`）权限，自动生成配置并拉起容器；
- **macOS / Linux**：
  ```bash
  chmod +x scripts/setup-desktop.sh && ./scripts/setup-desktop.sh
  ```

### 方式二：NAS / Docker Compose 部署（推荐挂载总目录到 `/media`）

1. 复制 `.env.example` 为 `.env`，设置强密码 `APP_PASSWORD`、`DATA_DIR` 与 `MOVIES_ROOT`：
   ```bash
   cp .env.example .env
   ```
2. 根据需要参考 [`docker-compose.yml`](docker-compose.yml)（或飞牛模板 [`release/fnos-compose.yml`](release/fnos-compose.yml)）：
   - 推荐只把影片总父目录映射到容器 `/media`（多磁盘可额外挂载到 `/media/<目录名>`）；
   - 如只需安全浏览不想允许网页删除，可在挂载末尾加 `:ro`；
   - 如需匹配 NAS 用户权限，可取消注释 `PUID=1000`、`PGID=1000`、`UMASK=022`。
3. 构建并启动：
   ```bash
   docker compose up -d --build
   docker compose ps
   ```
4. 浏览器打开 `http://NAS-IP:8686`，输入 `.env` 中的密码登录后，点击 **「浏览并批量添加媒体目录」** 直接勾选真实目录名即可开始扫描。

---

## 7. 从源码开发、测试与自建安装包

环境要求：Python 3.12+、Node.js 22+、`ffmpeg` / `ffprobe`；打包安装包还需 Windows + [Inno Setup 6](https://jrsoftware.org/isinfo.php)。

### 7.1 开发联调与测试

```powershell
# 后端依赖与全量测试（当前 72 项用例）
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest backend\tests -q

# 启动后端热重载开发服务
powershell -ExecutionPolicy Bypass -File .\scripts\dev-backend.ps1

# 前端安装依赖、构建与代码检查
cd frontend
npm install
npm run build
npm run lint
```

### 7.2 自建 Windows 客户端与安装程序

```powershell
# 仅构建桌面端单目录可执行文件（输出 dist\DK影片快筛\DK影片快筛.exe）
powershell -ExecutionPolicy Bypass -File .\scripts\build-desktop-win.ps1

# 构建桌面端 + 编译 Inno Setup 安装包（输出 release\DK-Film-Sieve-Setup-v<VERSION>-win64.exe 与 .sha256）
powershell -ExecutionPolicy Bypass -File .\scripts\build-installer-win.ps1

# 打包端冒烟自检（自动起停内置 uvicorn、检测 WebP 截图、Range 206 视频流与托盘资源）
.\dist\DK影片快筛\DK影片快筛.exe --smoke-check
```

---

## 8. 常见问题（FAQ）与安全建议

- **Q：Windows 打开提示「已最小化到状态栏托盘」如何彻底退出？**
  右键屏幕右下角任务栏托盘区的软件图标 → 点击 **「退出程序」**。
- **Q：我想把 C 盘默认缓存移到 D 盘怎么办？**
  前往 **「设置 → 缓存与存储 → 截图保存目录 → 修改保存目录」**，选择 D 盘新文件夹并保持勾选 **「迁移已有截图到新目录」** 即可无损搬迁。
- **Q：网页端提示「只读挂载，无法删除源文件」怎么办？**
  检查 Docker Compose 中媒体卷是否带有 `:ro`，以及宿主机共享文件夹 ACL 是否允许容器使用的 UID/GID 写入。
- **Q：安全性注意事项**
  Docker 服务端建议仅在**局域网或家庭 VPN 内访问**，切勿直接将端口暴露在公网裸奔；务必为 `.env` 中的 `APP_PASSWORD` 设置高强度随机密码，并定期备份数据库 `data/app.db`。

---

## 9. 使用协议与免责声明

- 本软件**免费提供个人下载与本地自用**，不附带商业开源许可证；未经作者明确书面许可，请勿用于商业售卖或闭源打包再分发。
- 本工具仅用于在自有设备上管理合法个人媒体文件。
- 物理删除操作不可逆，虽已内置多重校验与二次确认，首次使用前仍建议先用小目录测试并做好重要数据备份；因误操作或硬件故障导致的数据损失由使用者自行承担。
