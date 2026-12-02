#!/bin/sh
set -e

DATA_DIR="${DATA_DIR:-/data}"
MEDIA_ROOT="${MEDIA_ROOT:-/media}"

mkdir -p "$DATA_DIR" "$DATA_DIR/screenshots" "$DATA_DIR/logs" "$MEDIA_ROOT"

if [ -n "${UMASK:-}" ]; then
  case "$UMASK" in
    [0-7][0-7][0-7]|[0-7][0-7][0-7][0-7])
      umask "$UMASK"
      ;;
  esac
fi

TARGET_UID="${PUID:-0}"
TARGET_GID="${PGID:-0}"

if [ "$(id -u)" = "0" ] && { [ -n "${PUID:-}" ] || [ -n "${PGID:-}" ]; }; then
  case "$TARGET_UID" in
    *[!0-9]*|"") TARGET_UID=0 ;;
  esac
  case "$TARGET_GID" in
    *[!0-9]*|"") TARGET_GID=0 ;;
  esac

  if [ "$TARGET_UID" != "0" ] || [ "$TARGET_GID" != "0" ]; then
    CUR_OWNER="$(stat -c '%u:%g' "$DATA_DIR" 2>/dev/null || echo '')"
    if [ "$CUR_OWNER" != "${TARGET_UID}:${TARGET_GID}" ]; then
      chown -R "${TARGET_UID}:${TARGET_GID}" "$DATA_DIR"
    fi
    exec setpriv --reuid="$TARGET_UID" --regid="$TARGET_GID" --clear-groups -- "$@"
  fi
fi

exec "$@"
