# DK 影片快筛 — 多阶段构建
#
# 构建阶段 1：Node 构建 React/Vite 前端静态文件（frontend/dist）。
# 构建阶段 2：Python 3.12 slim 运行环境，安装 ffmpeg（截图/探测时长必需）、
#             curl（容器健康检查）、tini（PID 1 信号处理，保证后台任务优雅退出）。
#
# 构建（在项目根目录，即本文件所在目录执行）：
#   docker build -t dk-film-sieve:latest .
# 或用 compose（会读取 .env）：
#   docker compose build
#
# 注意：uvicorn 必须单 worker 启动，扫描/截图/删除后台任务都在单进程内调度。

# ---------- 阶段 1：前端构建 ----------
FROM node:22-bookworm AS frontend-build

WORKDIR /build

# 先只复制依赖清单，充分利用 Docker 层缓存；
# frontend/package-lock.json 由前端开发生成后会被自动带上（package*.json 通配）。
COPY frontend/package*.json ./frontend/

# 有锁文件时用 npm ci 保证可复现；锁文件尚未生成时退化为 npm install。
RUN cd frontend \
    && if [ -f package-lock.json ]; then npm ci --no-audit --no-fund; else npm install --no-audit --no-fund; fi

# 复制前端源码并构建，Vite 产物约定为 frontend/dist（即镜像内 /build/frontend/dist）。
COPY frontend/ ./frontend/
RUN cd frontend && npm run build

# ---------- 阶段 2：运行环境 ----------
FROM python:3.12-slim-bookworm AS runtime

# 非交互安装，避免 tzdata 等包弹出时区交互提示。
ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

# ffmpeg 包同时提供 ffmpeg 与 ffprobe；curl 用于 compose 健康检查；
# tini 作为 PID 1；tzdata 让 TZ 环境变量真正生效（日志时间显示）。
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg curl tini tzdata \
    && rm -rf /var/lib/apt/lists/*

# 先装 Python 依赖，利用缓存；之后修改后端代码不会重复 pip install。
COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --no-cache-dir -r /app/backend/requirements.txt

# 后端代码、版本文件、前端静态文件与统一权限入口脚本。
# config.py 以 /app 为项目根目录（BASE_DIR），版本文件位于 /app/VERSION。
COPY backend/app /app/backend/app
COPY VERSION /app/VERSION
COPY --from=frontend-build /build/frontend/dist /app/static
COPY docker/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN sed -i 's/\r$//' /usr/local/bin/entrypoint.sh && chmod +x /usr/local/bin/entrypoint.sh

# 运行目录。实际数据/媒体由 docker-compose 挂载到 /data、/media；
# 这里先创建占位目录，方便单独 docker run 时不至于直接报错。
RUN mkdir -p /data /media /app/static /app/backend

# 容器内固定路径：数据（数据库/截图/日志）与媒体根目录，与 compose 保持一致。
ENV DATA_DIR=/data \
    MEDIA_ROOT=/media \
    STATIC_DIR=/app/static \
    TZ=Asia/Shanghai

WORKDIR /app/backend

EXPOSE 8080

# 既支持 compose，也支持单独 docker run 时的健康状态。
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8080/api/health || exit 1

# tini 负责转发信号并回收僵尸进程；entrypoint 支持 PUID/PGID/UMASK；uvicorn 显式 1 worker。
ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1"]
