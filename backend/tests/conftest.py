"""pytest 全局路径与隔离环境。

导入 app 之前设置环境变量，避免测试运行在开发数据目录 `/data` 或 `.dev-data`。
各个测试仍应使用 tmp_path 覆盖并初始化自己的数据库。
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

_SESSION_TMP = Path(tempfile.mkdtemp(prefix="dk-pytest-session-"))
os.environ.setdefault("DATA_DIR", str(_SESSION_TMP / "data"))
os.environ.setdefault("MEDIA_ROOT", str(_SESSION_TMP / "media"))
os.environ.setdefault("STATIC_DIR", str(_SESSION_TMP / "static"))
os.environ.setdefault("APP_PASSWORD", "test-password")
os.environ.setdefault("SESSION_SECRET", "pytest-session-secret-" + "x" * 32)
os.environ.setdefault("LOG_LEVEL", "WARNING")

