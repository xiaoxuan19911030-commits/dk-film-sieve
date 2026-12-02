# DK 影片快筛 — 前后端接口契约 v1

> 本文件是前后端、测试与部署的共同接口基线。除非同步修改本文件和三端代码，否则不要更改字段名和路径。

## 通用

- 所有接口前缀 `/api`，JSON UTF-8。
- 除 `/api/health`、`/api/auth/login` 外，所有接口要求登录 Cookie `dk_session`。
- 未登录返回 `401 {"detail":"未登录或会话已过期"}`。
- 业务错误统一 `{"detail":"中文错误信息"}`；校验错误为 FastAPI 的 422。
- 时间均为 UTC ISO-8601 字符串（带 `+00:00`）。
- 分类枚举：`unclassified`（未分类）、`keep`（保留）、`trash`（不保留）。

### 通用对象

`Counts`
```json
{"total": 123, "unclassified": 100, "keep": 20, "trash": 3, "missing": 0}
```

`MovieSummary`
```json
{
  "id": 12,
  "filename": "示例影片.2024.2160p.mkv",
  "path": "/media/library/电影/示例影片.2024.2160p.mkv",
  "size": 123456789,
  "duration": 5420.5,
  "category": "unclassified",
  "missing": false,
  "screenshot_status": "ready",
  "screenshot_count": 9,
  "screenshot_expected": 9,
  "screenshot_error": null,
  "thumb_url": "/api/media/screenshots/12/0.jpg?v=1730000000",
  "created_at": "2026-01-01T00:00:00+00:00",
  "classified_at": null
}
```
`screenshot_status` 枚举：`pending`、`running`、`partial`、`ready`、`failed`。

`MovieDetail` = `MovieSummary` + `screenshots`
```json
{
  "screenshots": [
    {"index": 0, "url": "/api/media/screenshots/12/0.jpg?v=1730000000", "width": 640, "height": 360}
  ]
}
```

`Stats`
```json
{
  "version": "1.0.0",
  "counts": {"total": 123, "unclassified": 100, "keep": 20, "trash": 3, "missing": 0},
  "screenshots": {"pending": 4, "running": 1, "partial": 0, "ready": 118, "failed": 0},
  "cache": {"images": 1062, "movies": 118, "bytes": 52428800, "limit_bytes": 21474836480},
  "scan": {},
  "screenshot_engine": {"running": true, "ffmpeg_ok": true, "concurrency": 2, "queued": 4, "running_jobs": 1, "active": 1, "last_job_seconds": 0.8, "last_error": null},
  "delete": {"active_job_id": null},
  "media_root": "/media",
  "media": {"root": "/media", "ok": true, "message": ""},
  "ffmpeg_ok": true
}
```

`ScanStatus.phase` 取值：`idle`、`scanning`、`finished`、`failed`、`interrupted`。数据库内部使用 `running/completed/failed/interrupted`，API 对外映射为上述值。

`ScanStatus`
```json
{
  "running": true,
  "phase": "scanning",
  "job_id": 3,
  "mode": "incremental",
  "started_at": "2026-01-01T00:00:00+00:00",
  "finished_at": null,
  "scanned": 1234,
  "added": 10,
  "updated": 2,
  "missing": 1,
  "current_path": "/media/library/电影/xxx.mkv",
  "error": null,
  "auto_enabled": true,
  "scan_interval_minutes": 30,
  "next_scan_at": "2026-01-01T00:30:00+00:00"
}
```

## 鉴权

- `POST /api/auth/login` `{"password":"..."}` → `200 {"authenticated":true,"version":"1.0.0"}`；失败 401，连续失败限流 429。
- `POST /api/auth/logout` → `204`。
- `GET /api/auth/session` → `{"authenticated":true,"auth_required":true,"version":"1.0.0"}`。

## 统计与健康

- `GET /api/health`（免登录）→ `{"ok":true,"version":"1.0.0","ffmpeg":true}`。
- `GET /api/stats` → `Stats`。

## 影片与筛选队列

- `POST /api/movies/queue`
```json
{"category":"unclassified","limit":12,"after_id":null,"prioritize":true}
```
  → `{"items":[MovieDetail],"has_more":true,"next_cursor":123,"counts":Counts,"category":"unclassified"}`
  - 仅返回 `missing=0`；`id > after_id`；`limit` 1–50。
  - 排序：截图状态 `ready > partial > running > failed > pending`，同状态按 `id ASC`；优先把截图已完整的影片展示给用户。
  - `prioritize=true` 时把第 1 个提升为截图最高优先级、后 3 个为次高优先级；不等待截图。
- `GET /api/movies?category=trash&page=1&page_size=24&q=关键词` → `{"items":[MovieSummary],"total":33,"page":1,"page_size":24,"total_pages":2,"counts":Counts}`。
  - `category` 必填；`q` 匹配文件名，忽略大小写；`page_size` 1–100。
- `GET /api/movies/ids?category=trash&q=关键词` → `{"ids":[1,2,3],"total":3}`。用于“全选当前筛选结果”。
- `GET /api/movies/{id}` → `MovieDetail`。
- `POST /api/movies/{id}/category` `{"category":"keep"}` →
  `{"movie_id":12,"category":"keep","updated_at":"...","counts":Counts}`。
  - 幂等；仅写分类字段，不移动/删除源文件。`trash` 仅标记待删除。
- `GET /api/movies/{id}/screenshots` →
  `{"movie_id":12,"filename":"...","status":"pending","error":null,"expected":9,"generated":0,"duration":5420.5,"screenshots":[]}`
  - 若未生成且无排队，自动以较高优先级入队；不等待生成。
- `POST /api/movies/{id}/screenshots/retry` → `{"queued":true}`（失败重试）。
- `POST /api/movies/{id}/screenshots/regenerate` → `{"queued":true}`（删除该片截图后重建）。
- `GET /api/media/screenshots/{movie_id}/{index}.jpg?v=...` → JPEG 文件（需登录）。
  - 响应带 ETag/Cache-Control；路径不存在返回 404。

## 目录管理

- `GET /api/directories` → `{"items":[{"id":1,"name":"电影","path":"/media/library/电影","exists":true,"readable":true,"file_count":100,"created_at":"..."}],"media_root":"/media"}`。
- `POST /api/directories` `{"path":"/media/library/电影","name":"电影"}` → 目录对象。
  - 路径必须真实存在、位于 `MEDIA_ROOT` 内、不能与已有目录相同或互相包含。
- `PATCH /api/directories/{id}` `{"name":"新名称","path":"..."}`（字段均可选；路径修改仅做配置迁移，不移动/删除源文件）→ 目录对象。
- `DELETE /api/directories/{id}` → `{"ok":true,"removed_movies":100}`。仅移除配置；源文件不动，相关记录隐藏（`missing=1`），重新添加同一路径并扫描可恢复原分类。

## 扫描

- `POST /api/scan` `{"mode":"incremental"}`（可选 `full`）→ `202 {"job_id":3,"status":"started"}`；已在扫描时返回当前 job `{"status":"already_running"}`。
- `GET /api/scan/status` → `ScanStatus`。

## 设置

- `GET /api/settings` →
```json
{
  "display_size": 300,
  "screenshot_count": 9,
  "screenshot_width": 640,
  "screenshot_quality": 8,
  "screenshot_concurrency": 2,
  "prefetch_count": 4,
  "auto_scan_enabled": true,
  "scan_interval_minutes": 30,
  "scan_on_startup": true,
  "cache_limit_gb": 20
}
```
- `PATCH /api/settings` 上述字段任意子集 → 完整设置对象。
  - `display_size`：截图显示目标宽度 160–720 px，立即生效，不重建截图。
  - `screenshot_quality`：1–10，10 最清晰；仅影响后续生成。
  - 截图数量/分辨率/质量变化后，已查看影片在下次打开时按新参数重建，后台不批量重生成旧缓存。
  - 并发数会即时调整截图 worker 数。
- `POST /api/cache/clear` `{"all":true}` 或 `{"movie_id":12}` → `{"deleted_images":9,"deleted_movies":1}`。
- `POST /api/cache/cleanup` → 按容量上限立即清理，返回同上。
- `GET /api/cache` → 同 `Stats.cache` 加 `screenshot_dir`。

## 删除（必须二次确认）

- `POST /api/delete/jobs`，请求头必须包含 `X-Confirm-Delete: true`：
```json
{"movie_ids":[1,2,3]}
```
  → `201 {"job":DeleteJob}`。仅接受当前分类为 `trash`、`missing=0` 的影片；任何不合法 ID → `400 {"detail":"...","invalid_ids":[...]}`。
- `GET /api/delete/jobs/{id}` → `DeleteJob`
```json
{"id":1,"status":"running","total":10,"processed":3,"succeeded":2,"failed":1,
 "created_at":"...","started_at":"...","finished_at":null,"error":null}
```
  - `status`：`queued`、`running`、`completed`、`partial`、`failed`。
- `GET /api/delete/jobs/{id}/items?status=failed&page=1&page_size=100` →
  `{"items":[{"id":1,"movie_id":2,"filename":"...","path":"...","status":"failed","error":"...","finished_at":"..."}],"total":1,"page":1,"page_size":100}`。
- `GET /api/delete/jobs?limit=10` → `{"items":[DeleteJob]}`。
- `POST /api/delete/jobs/{id}/retry-failed` → `{"job_id":2}`（只重试失败项，生成新任务）。
- `GET /api/delete/logs?limit=50` → 操作审计日志列表（不含敏感凭据）。

## 前端约定

- 筛选切换在本地队列完成，绝不等待网络或其他后台任务；下一次点击前已更新当前影片。
- 分类先乐观更新界面，失败时必须回滚计数/队列并提示。
- 图片 URL 会带版本参数；使用 `new Image()` 预加载下一批。
- 键盘：`1` 保留、`2` 不保留、`3` 未分类/跳过、`←/→` 上一部/下一部、`Esc` 关闭弹层。
