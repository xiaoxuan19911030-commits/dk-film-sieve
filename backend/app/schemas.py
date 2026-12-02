"""API 请求模型（与 docs/API_CONTRACT.md 保持一致）。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Category = Literal["unclassified", "keep", "trash"]
ScreenshotFilter = Literal["all", "ready", "incomplete", "failed"]
SortOption = Literal[
    "ready_first",
    "size_desc",
    "size_asc",
    "duration_desc",
    "duration_asc",
    "folder_asc",
    "newest",
]


class LoginRequest(BaseModel):
    password: str = Field(min_length=1, max_length=200)


class QueueRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category: Category = "unclassified"
    limit: int = Field(default=12, ge=1, le=50)
    after_id: int | None = Field(default=None, ge=0)
    offset: int = Field(default=0, ge=0)
    exclude_ids: list[int] = Field(default_factory=list, max_length=2000)
    prioritize: bool = True
    # 筛选页下拉：按媒体库、截图完成状态、排序方式与关键词过滤。
    directory_id: int | None = Field(default=None, ge=1)
    screenshot_filter: ScreenshotFilter = "all"
    sort: SortOption = "ready_first"
    q: str = Field(default="", max_length=200)


class CategoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category: Category


class RestoreCategoryItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    movie_id: int = Field(ge=1)
    category: Category


class RestoreCategoriesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[RestoreCategoryItem] = Field(min_length=1, max_length=20000)


class FolderCategoryRequest(BaseModel):
    """同文件夹批量分类；keep_ids 中的影片保持/标记为保留，其余按 category 处理。"""

    model_config = ConfigDict(extra="forbid")
    category: Literal["trash", "keep"] = "trash"
    keep_ids: list[int] = Field(default_factory=list, max_length=20000)


class DirectoryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=1000)
    name: str | None = Field(default=None, max_length=100)
    exclude_paths: list[str] | None = Field(default=None, max_length=200)


class DirectoryBatchCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[DirectoryCreate] = Field(min_length=1, max_length=50)
    auto_scan: bool = False


class DirectoryUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str | None = Field(default=None, min_length=1, max_length=1000)
    name: str | None = Field(default=None, max_length=100)
    exclude_paths: list[str] | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def at_least_one(self) -> "DirectoryUpdate":
        if self.path is None and self.name is None and self.exclude_paths is None:
            raise ValueError("至少提供 name、path 或 exclude_paths")
        return self


class ScanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["incremental", "full"] = "incremental"


class SettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_size: int | None = Field(default=None, ge=160, le=720)
    screenshot_count: int | None = Field(default=None, ge=3, le=50)
    # 兼容旧客户端可能发送的字段；后端静默忽略，截图统一按原片分辨率生成。
    screenshot_width: int | None = Field(default=None, ge=320, le=1920)
    screenshot_quality: int | None = Field(default=None, ge=1, le=10)
    screenshot_concurrency: int | None = Field(default=None, ge=1, le=32)
    prefetch_count: int | None = Field(default=None, ge=1, le=12)
    auto_scan_enabled: bool | None = None
    scan_interval_minutes: int | None = Field(default=None, ge=1, le=1440)
    scan_on_startup: bool | None = None
    screenshots_paused: bool | None = None
    cache_limit_gb: int | None = Field(default=None, ge=0, le=10000)
    exclude_dir_names: list[str] | None = Field(default=None, max_length=200)


class DeleteCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    movie_ids: list[int] = Field(min_length=1, max_length=20000)


class CacheClearRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    all: bool = False
    movie_id: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def one_scope(self) -> "CacheClearRequest":
        if not self.all and self.movie_id is None:
            raise ValueError("必须指定 all=true 或 movie_id")
        if self.all and self.movie_id is not None:
            raise ValueError("all 与 movie_id 不能同时指定")
        return self


class ScreenshotDirUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(default="", max_length=1000)
    migrate: bool = True
