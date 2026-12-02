# 内部组件契约（并行开发使用）

所有模块共用 `backend/requirements.txt`（FastAPI 0.115.6 / uvicorn 0.34.0），只用 Python 标准库 + FastAPI/Pydantic，不新增第三方依赖。测试用 `.venv` 与 pytest/httpx。

## 公共事实

- 数据库操作：`from . import db`；`db.get_conn()` 返回 `sqlite3.Connection`（`row_factory=sqlite3.Row`）；写操作用 `with db.transaction() as conn:`，事务内禁止调用 FFmpeg/网络/大文件 IO。
- 时间：`from .utils import now_iso, now_ts, realpath, is_within, is_within_or_equal`。
- 路径安全：`utils.validate_movie_for_delete()`；FFmpeg 读取路径前也需确认位于 `config.MEDIA_ROOT` 内、是常规文件。
- 设置：`settings_service.load_settings()`；截图签名 `settings_service.screenshot_signature(settings)`。
- 日志：Python `logging`；写容器 stdout，不使用 print 作为业务日志。
- 所有后台协程必须在 `stop()` 中可取消，不吞掉 `asyncio.CancelledError`。

## `backend/app/scanner.py`

```python
class ScanManager:
    def __init__(self) -> None: ...
    async def start(self) -> None:
        """恢复上次运行状态；启动自动扫描循环（settings: scan_on_startup / auto_scan_enabled / scan_interval_minutes）。"""
    async def stop(self) -> None: ...
    async def start_scan(self, mode: str = "incremental") -> dict:
        """立即开始扫描或返回 {"job_id": N, "status": "already_running"}。不能阻塞事件循环。"""
    def status(self) -> dict:
        """返回 ScanStatus（字段见 API_CONTRACT.md），不得抛异常。"""
```

要求：
- 用 `os.scandir/os.walk(followlinks=False)` 递归扫描，跳过 `config.SKIP_DIR_NAMES` 和符号链接；按 `config.VIDEO_EXTENSIONS` 识别。
- 目录来自 `directories` 表；只扫描存在且位于 `MEDIA_ROOT` 的目录。
- 路径唯一：`movies.path` UNIQUE；同一目录重复添加/目录包含由 API 拦截，扫描仍去重。
- 新片插入 `unclassified`；已有片绝不能重置分类。保留文件名/大小/mtime/目录绑定。
- 文件被修改（size/mtime 变化）时保留分类，标记截图待重新生成并清空截图数据库记录/旧截图文件（截图目录内安全删除），创建 screenshot_jobs。
- 未出现于本次扫描的本目录影片标记 `missing=1`；重新出现时 `missing=0`，分类保留。
- 新片和待生成截图的影片写入 `screenshot_jobs`（`ON CONFLICT DO NOTHING`），后台截图使用。
- 扫描进度写 `scan_runs`（每 100 个文件/至少每 1 秒更新），进度显示当前路径、已扫描、新增、更新、缺失。
- 手动扫描和自动扫描不能并发，同一时刻只有一个 job。
- 启动时把中断的 `scan_runs.status='running'` 改为 `interrupted`；Docker 重启后自动扫描可继续。
- 扫描完成不阻塞 API；`start_scan` 只创建 asyncio task 并立即返回。

## `backend/app/screenshotter.py`

```python
class ScreenshotManager:
    def __init__(self) -> None: ...
    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    def wake(self) -> None: ...
    def enqueue(self, movie_ids: list[int], priority: int = 50) -> int: ...
    def retry(self, movie_id: int) -> bool: ...
    def clear_movie(self, movie_id: int, queue_again: bool = False) -> dict: ...
    def bump_priorities(self, movie_ids: list[int], priority: int = 0) -> None: ...
    def status(self) -> dict: ...
```

要求：
- 并发数来自设置 `screenshot_concurrency`（1–6），修改设置后无需重启即时生效。每部影片同时只允许一个任务。
- 队列持久化在 `screenshot_jobs`；启动时把 `running` 重置为 `queued`，恢复未完成任务，并为 `screenshot_status IN ('pending','partial') AND missing=0` 且无 job 的影片补建任务。
- 优先级：数值越小越优先；queue 路由可把当前片设为 0、后 3 部为 1；默认 100。
- 截图数量/宽度/质量来自设置。等距时间点从视频时长 5% 到 95%（至少 3 张），不要集中在开头。用 `ffprobe` 获取 duration 与视频宽高；`-ss` 放在 `-i` 前做快速定位；按目标宽度等比缩放；JPEG（例如 `-q:v` 由 quality 1..10 映射，quality 10 最清晰）；`-an -sn -threads 1`。
- 快：同一影片的截图合并为少量 FFmpeg 进程（例如每条命令 3 个 `-ss` 输入，一次输出 3 张），不要对整片解码，不重复截图；已有有效截图要复用（检查文件和大小），只补缺失项。
- 渐进：每生成一批立即写 `screenshots` 表并更新 `movies.screenshot_count`，让前端轮询看到逐步出现；影片状态 `running → partial → ready`。
- 缓存路径 `config.SCREENSHOT_DIR/{movie_id}/{idx}.jpg`，绝不写影片源目录。图片尺寸可从 JPEG SOF 头解析，不引入 Pillow。
- 设置中的截图参数变化后：如果 `movies.screenshot_sig != screenshot_signature(settings)`，在任务已排到该片时重建（清理该片旧截图，重新生成）；不要求一次性全库重生成。`display_size` 只影响前端，绝不重建。
- 失败：解码失败/超时/输出为空时保留已有部分截图；有界重试（最多 `config.SCREENSHOT_MAX_ATTEMPTS`，指数退避），最终 `failed` 并写 `screenshot_error`，不得卡住队列。用户可通过 `retry` 再次排队。
- `stop()` 时取消任务，把 `running` 任务改回 `queued`。
- 缓存容量：设置 `cache_limit_gb > 0` 时，每完成若超限，按 `movies.last_viewed_at` 最旧优先删除截图（不删除数据库影片/分类），到上限的 90% 以下；不得删当前优先任务影片。`clear_movie` 删除截图目录内文件和 DB 记录，把状态重置为 pending；`queue_again=true` 时重新入队。
- 所有文件删除只能作用于 `config.SCREENSHOT_DIR` 内，禁止 `rmtree` 任意路径。

## `backend/app/deleter.py`

```python
class DeleteManager:
    def __init__(self) -> None: ...
    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    def wake(self) -> None: ...
    def create_job(self, movie_ids: list[int]) -> dict: ...
    def get_job(self, job_id: int) -> dict | None: ...
    def get_items(self, job_id: int, status: str | None, page: int, page_size: int) -> dict: ...
    def list_jobs(self, limit: int = 10) -> list[dict]: ...
    def retry_failed(self, job_id: int) -> dict: ...
    def status(self) -> dict: ...
```

要求：
- `create_job` 只接受去重后的、当前 `category='trash' AND missing=0` 的影片；否则抛 `ValueError`，并带 `invalid_ids` 属性供路由返回 400。写入 `delete_jobs`/`delete_items` 后立即返回，不同步删除。
- 后台一次只处理一个 job。启动时恢复 `running/queued` 任务，不丢失败记录。
- 删除前对每一项执行 `utils.validate_movie_for_delete(path, size, mtime, configured_dirs)`；不通过则失败并写中文原因，保留影片记录和分类。
- 通过后 `os.unlink` 源文件，再删除 `SCREENSHOT_DIR/{movie_id}` 内缓存，再删除 movies 行；完成后从“不保留”列表消失。
- 每项更新处理进度；成功后正常计入，失败保留记录可重试。任务最终状态：全部成功 `completed`，部分失败 `partial`，全部失败 `failed`。
- 每个删除尝试写 `deletion_audit` 表与 `LOG_DIR/delete.log`（包含时间、movie_id、路径、结果、原因；换行需转义，不记录密码/令牌）。
- 不删除目录本身，不跟随符号链接，不拼接未校验路径，不因为一个失败中止整个任务。
- `retry_failed(job_id)` 用失败且仍存在的 movie_id 创建新任务；若已无符合项抛 ValueError。
- `status()` 给统计/路由使用：至少含 `active_job_id`。

## 前端（`frontend/`）

- React 19 + TypeScript + Vite，导出静态文件到 `frontend/dist`；Docker 多阶段构建时复制。不要引入 UI 框架或图标库，用内联 SVG。
- 所有接口按 `docs/API_CONTRACT.md`。开发时 Vite proxy `/api` 到 `http://127.0.0.1:8080`。
- 不得在 React 中访问文件系统/SQLite。
- 全屏筛选、键盘、乐观更新、失败回滚、预加载、设置、不保留批量删除、登录页必须完整实现。
