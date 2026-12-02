#!/usr/bin/env bash
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_ROOT"

ENV_FILE="$PROJECT_ROOT/.env"
COMPOSE_LOCAL="$PROJECT_ROOT/docker-compose.desktop.local.yml"

echo "============================================================"
echo "  DK 影片快筛 - 桌面 Docker 一键授权与启动向导 (macOS/Linux)"
echo "============================================================"

if ! command -v docker >/dev/null 2>&1; then
  echo "[错误] 未检测到 docker 命令，请先安装 Docker Desktop 或 Docker Engine。" >&2
  exit 1
fi

if ! docker info >/dev/null 2>&1; then
  echo "[错误] Docker 服务未运行，请先启动 Docker Desktop / dockerd。" >&2
  exit 1
fi

MOUNTS=()
USED_NAMES=()

is_used_name() {
  local needle
  needle="$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')"
  for existing in "${USED_NAMES[@]:-}"; do
    if [ "$existing" = "$needle" ]; then
      return 0
    fi
  done
  return 1
}

unique_container_name() {
  local host_path="$1"
  local base candidate idx
  base="$(basename "$host_path" | sed 's/[[:space:]]\+/_/g')"
  [ -z "$base" ] && base="videos"
  candidate="$base"
  idx=2
  while is_used_name "$candidate"; do
    candidate="${base}_${idx}"
    idx=$((idx + 1))
  done
  USED_NAMES+=("$(printf '%s' "$candidate" | tr '[:upper:]' '[:lower:]')")
  printf '%s' "$candidate"
}

pick_folder() {
  if [ "$(uname -s)" = "Darwin" ] && command -v osascript >/dev/null 2>&1; then
    osascript -e 'try' -e 'POSIX path of (choose folder with prompt "请选择需要授权给 DK 影片快筛 的影片文件夹")' -e 'on error' -e 'return ""' -e 'end try' 2>/dev/null || true
  else
    local input_path=""
    read -r -p "请输入本地影片目录绝对路径（留空结束选择）: " input_path
    printf '%s' "$input_path"
  fi
}

echo
echo "请选择要挂载给容器的本地影片目录（可连续添加多个）："
while true; do
  SELECTED="$(pick_folder)"
  SELECTED="${SELECTED%/}"
  if [ -z "$SELECTED" ]; then
    if [ "${#MOUNTS[@]}" -eq 0 ]; then
      echo "[取消] 未选择任何目录，已退出。"
      exit 1
    fi
    break
  fi
  if [ ! -d "$SELECTED" ]; then
    echo "  [跳过] 目录不存在：$SELECTED"
    continue
  fi
  CNAME="$(unique_container_name "$SELECTED")"
  read -r -p "  已选「$SELECTED」-> /media/$CNAME。允许网页删原片？[Y]读写(默认)/[N]只读: " RW_ANS
  SUFFIX=""
  if [ "${RW_ANS:-Y}" = "N" ] || [ "${RW_ANS:-Y}" = "n" ]; then
    SUFFIX=":ro"
  fi
  MOUNTS+=("${SELECTED}:/media/${CNAME}${SUFFIX}")
  echo "  [+] 已加入：${SELECTED} -> /media/${CNAME}${SUFFIX}"

  read -r -p "继续添加下一个目录？[y/N]: " MORE
  if [ "${MORE:-N}" != "y" ] && [ "${MORE:-N}" != "Y" ]; then
    break
  fi
done

read -r -p "网页访问端口（直接回车默认 8686）: " PORT_INPUT
APP_PORT="${PORT_INPUT:-8686}"
read -r -p "设置网页登录密码（直接回车默认 123456）: " PASS_INPUT
APP_PASSWORD="${PASS_INPUT:-123456}"

mkdir -p "$PROJECT_ROOT/data"
SESSION_SECRET="$(LC_ALL=C tr -dc 'a-f0-9' </dev/urandom | head -c 48 || echo "dk_desktop_secret_000000000000000000000000")"

cat > "$ENV_FILE" <<EOF
APP_PORT=$APP_PORT
APP_PASSWORD="$APP_PASSWORD"
SESSION_SECRET=$SESSION_SECRET
DATA_DIR=$PROJECT_ROOT/data
TZ=Asia/Shanghai
COOKIE_SECURE=false
EOF

IMAGE_REF="dk-film-sieve:latest"
BUILD_FLAG="--build"
if ! docker image inspect dk-film-sieve:latest >/dev/null 2>&1 && ! docker image inspect dk-film-sieve:1.0.0 >/dev/null 2>&1; then
  for candidate in \
    "$PROJECT_ROOT/dk-film-sieve-latest.tar" \
    "$PROJECT_ROOT/dk-film-sieve-latest.tar.gz" \
    "$PROJECT_ROOT/release/dk-film-sieve-latest.tar" \
    "$PROJECT_ROOT/release/dk-film-sieve-latest.tar.gz" \
    "$PROJECT_ROOT/dk-film-sieve-1.0.0.tar" \
    "$PROJECT_ROOT/dk-film-sieve-1.0.0.tar.gz"
  do
    if [ -f "$candidate" ]; then
      echo "[导入] 检测到离线镜像包 $candidate，正在自动导入 Docker..."
      docker load -i "$candidate"
      break
    fi
  done
fi

if docker image inspect dk-film-sieve:latest >/dev/null 2>&1; then
  BUILD_FLAG=""
elif docker image inspect dk-film-sieve:1.0.0 >/dev/null 2>&1; then
  IMAGE_REF="dk-film-sieve:1.0.0"
  BUILD_FLAG=""
elif [ ! -f "$PROJECT_ROOT/Dockerfile" ]; then
  echo "[错误] 未检测到本地镜像、离线镜像包 (.tar/.tar.gz) 或 Dockerfile。" >&2
  exit 1
fi

{
  cat <<EOF
# 由 scripts/setup-desktop.sh 自动生成
services:
  dk-film-sieve:
EOF
  if [ -f "$PROJECT_ROOT/Dockerfile" ]; then
    cat <<'EOF'
    build:
      context: .
      dockerfile: Dockerfile
EOF
  else
    echo "    pull_policy: never"
  fi
  cat <<EOF
    image: $IMAGE_REF
    container_name: dk-film-sieve
    restart: unless-stopped
    ports:
      - "\${APP_PORT:-8686}:8080"
    environment:
      APP_PASSWORD: "\${APP_PASSWORD}"
      SESSION_SECRET: "\${SESSION_SECRET:-}"
      TZ: "\${TZ:-Asia/Shanghai}"
      DATA_DIR: /data
      MEDIA_ROOT: /media
      COOKIE_SECURE: "false"
    volumes:
      - "\${DATA_DIR:-./data}:/data"
EOF
  for m in "${MOUNTS[@]}"; do
    printf '      - "%s"\n' "$m"
  done
  cat <<'EOF'
    healthcheck:
      test: ["CMD", "curl", "-fsS", "http://127.0.0.1:8080/api/health"]
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 40s
    stop_grace_period: 30s
EOF
} > "$COMPOSE_LOCAL"

echo
echo "[提示] macOS 外接移动硬盘需在「系统设置 -> 隐私与安全性 -> 完全磁盘访问权限」授权 Docker。"
if [ -n "$BUILD_FLAG" ]; then
  docker compose -f "$COMPOSE_LOCAL" up -d --build
else
  docker compose -f "$COMPOSE_LOCAL" up -d --no-build
fi

URL="http://127.0.0.1:$APP_PORT"
echo "[等待] 检查服务健康状态 $URL/api/health ..."
for _ in $(seq 1 45); do
  if curl -fsS "$URL/api/health" >/dev/null 2>&1; then
    echo "启动成功：$URL"
    if [ "$(uname -s)" = "Darwin" ]; then
      open "$URL" || true
    elif command -v xdg-open >/dev/null 2>&1; then
      xdg-open "$URL" >/dev/null 2>&1 || true
    fi
    exit 0
  fi
  sleep 1
done

echo "容器已启动，请稍后手动打开 $URL。"
