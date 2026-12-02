"""SQLite WAL 持久化层。

- 每个线程独立连接，避免 sqlite3 跨线程问题。
- 写操作使用短事务和 busy_timeout，截图/扫描任务不会长时间持有写锁。
- 数据库文件、WAL、截图缓存都在 DATA_DIR 下，容器重建不丢失。
"""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from . import config

_local = threading.local()
_db_path: Path = config.DB_PATH


class DatabaseError(RuntimeError):
    pass


def set_db_path(path: str | Path) -> None:
    """测试/初始化时切换数据库文件位置。"""
    global _db_path
    _db_path = Path(path)
    close_thread_connection()


def get_db_path() -> Path:
    return _db_path


def close_thread_connection() -> None:
    conn = getattr(_local, "conn", None)
    if conn is not None:
        try:
            conn.close()
        finally:
            _local.conn = None


def get_conn() -> sqlite3.Connection:
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = sqlite3.connect(
            str(_db_path),
            timeout=10.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA temp_store=MEMORY")
        _local.conn = conn
        _local.db_path = str(_db_path)
    elif getattr(_local, "db_path", None) != str(_db_path):
        close_thread_connection()
        return get_conn()
    return conn


@contextmanager
def transaction(immediate: bool = True) -> Iterator[sqlite3.Connection]:
    """短写事务。禁止在事务中执行 ffmpeg/网络等慢操作。"""
    conn = get_conn()
    conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise


def _migrate_schema(conn: sqlite3.Connection) -> None:
    """幂等升级既有数据库表结构。"""
    cols = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(directories)").fetchall()
    }
    if "exclude_paths" not in cols:
        conn.execute(
            "ALTER TABLE directories ADD COLUMN exclude_paths TEXT NOT NULL DEFAULT '[]'"
        )
    conn.execute("PRAGMA user_version=2")


def init_db(path: str | Path | None = None) -> None:
    from .utils import ensure_runtime_dirs

    ensure_runtime_dirs()
    if path is not None:
        set_db_path(path)
    _db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = get_conn()
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA wal_autocheckpoint=1000")
    conn.executescript(SCHEMA_SQL)
    _migrate_schema(conn)


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS directories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    path TEXT NOT NULL UNIQUE,
    exclude_paths TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS movies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL UNIQUE,
    directory_id INTEGER REFERENCES directories(id) ON DELETE SET NULL,
    filename TEXT NOT NULL,
    size INTEGER NOT NULL DEFAULT 0,
    mtime REAL NOT NULL DEFAULT 0,
    duration REAL,
    category TEXT NOT NULL DEFAULT 'unclassified'
        CHECK (category IN ('unclassified', 'keep', 'trash')),
    missing INTEGER NOT NULL DEFAULT 0,
    screenshot_status TEXT NOT NULL DEFAULT 'pending'
        CHECK (screenshot_status IN ('pending', 'running', 'partial', 'ready', 'failed')),
    screenshot_count INTEGER NOT NULL DEFAULT 0,
    screenshot_error TEXT,
    screenshot_sig TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    classified_at TEXT,
    last_viewed_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_movies_queue
    ON movies(missing, category, id);
CREATE INDEX IF NOT EXISTS idx_movies_category_updated
    ON movies(category, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_movies_directory
    ON movies(directory_id);
CREATE INDEX IF NOT EXISTS idx_movies_missing
    ON movies(missing);
CREATE INDEX IF NOT EXISTS idx_movies_filename
    ON movies(filename);
CREATE INDEX IF NOT EXISTS idx_movies_category_size
    ON movies(missing, category, size DESC, id ASC);
CREATE INDEX IF NOT EXISTS idx_movies_category_duration
    ON movies(missing, category, duration DESC, id ASC);
CREATE INDEX IF NOT EXISTS idx_movies_category_path
    ON movies(missing, category, path ASC, id ASC);
CREATE INDEX IF NOT EXISTS idx_movies_category_mtime
    ON movies(missing, category, mtime DESC, id DESC);

CREATE TABLE IF NOT EXISTS screenshots (
    movie_id INTEGER NOT NULL REFERENCES movies(id) ON DELETE CASCADE,
    idx INTEGER NOT NULL,
    path TEXT NOT NULL,
    width INTEGER,
    height INTEGER,
    bytes INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    PRIMARY KEY (movie_id, idx)
);
CREATE INDEX IF NOT EXISTS idx_screenshots_path ON screenshots(path);

CREATE TABLE IF NOT EXISTS screenshot_jobs (
    movie_id INTEGER PRIMARY KEY REFERENCES movies(id) ON DELETE CASCADE,
    priority INTEGER NOT NULL DEFAULT 100,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running')),
    attempts INTEGER NOT NULL DEFAULT 0,
    not_before REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_screenshot_jobs_queue
    ON screenshot_jobs(status, priority, movie_id);
CREATE INDEX IF NOT EXISTS idx_screenshot_jobs_movie
    ON screenshot_jobs(movie_id);

CREATE TABLE IF NOT EXISTS scan_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mode TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    scanned INTEGER NOT NULL DEFAULT 0,
    added INTEGER NOT NULL DEFAULT 0,
    updated INTEGER NOT NULL DEFAULT 0,
    missing INTEGER NOT NULL DEFAULT 0,
    current_path TEXT,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_scan_runs_started ON scan_runs(started_at DESC);

CREATE TABLE IF NOT EXISTS delete_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'completed', 'partial', 'failed')),
    total INTEGER NOT NULL DEFAULT 0,
    processed INTEGER NOT NULL DEFAULT 0,
    succeeded INTEGER NOT NULL DEFAULT 0,
    failed INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_delete_jobs_status ON delete_jobs(status, id);

CREATE TABLE IF NOT EXISTS delete_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL REFERENCES delete_jobs(id) ON DELETE CASCADE,
    movie_id INTEGER NOT NULL,
    path TEXT NOT NULL,
    filename TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'success', 'failed')),
    error TEXT,
    created_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_delete_items_job
    ON delete_items(job_id, status, id);

CREATE TABLE IF NOT EXISTS deletion_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    movie_id INTEGER NOT NULL,
    path TEXT NOT NULL,
    filename TEXT NOT NULL,
    result TEXT NOT NULL,
    error TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_deletion_audit_created
    ON deletion_audit(created_at DESC);
"""


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def rows_to_dicts(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(row) for row in rows]


def json_load(value: str | None, default: Any = None) -> Any:
    if value is None:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def json_dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
