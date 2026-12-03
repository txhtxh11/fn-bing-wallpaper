#!/bin/bash
# fn-bing-wallpaper-weekly 1.1.0 · 每日任务包装（root 调度，业务降权）
#
# 流程：root 加锁 -> 读 app.conf 里的 target_uid -> runuser 降权下载 -> root helper 入库。
# 用户可影响的部分只有 app.conf 的值，路径来自安装时写入的 app_dir。
set -u

VAR_DIR="${TRIM_PKGVAR:-/vol1/@appdata/fn-bing-wallpaper-weekly}"
CONF="$VAR_DIR/app.conf"
LOG="$VAR_DIR/cron.log"
LOCK="$VAR_DIR/run.lock"

mkdir -p "$VAR_DIR" 2>/dev/null || true
chmod 755 "$VAR_DIR" 2>/dev/null || true

ts() { date '+%Y-%m-%d %H:%M:%S'; }
log() { echo "[$(ts)] $1" >> "$LOG" 2>/dev/null || true; }

read_key() {
  sed -n "s/^$1=//p" "$CONF" 2>/dev/null | head -n 1
}

APP_DIR="${TRIM_APPDEST:-}"
[ -n "$APP_DIR" ] || APP_DIR="$(read_key app_dir)"
APP_DIR="${APP_DIR:-/vol1/@appcenter/fn-bing-wallpaper-weekly}"

# 互斥：定时任务 / 开机补刷 / 手动触发同时到来时只跑一个
exec 9>"$LOCK" 2>/dev/null || { echo "无法创建锁文件 $LOCK" >&2; exit 1; }
if ! flock -n 9; then
  log "已有实例在运行，本次跳过"
  exit 0
fi

TARGET_UID="$(read_key target_uid)"
case "$TARGET_UID" in
  ''|*[!0-9]*) TARGET_UID=1000 ;;
esac

RUN_USER="$(getent passwd "$TARGET_UID" 2>/dev/null | cut -d: -f1)"
if [ -z "$RUN_USER" ]; then
  log "❌ target_uid=$TARGET_UID 在本机不存在，拒绝以 root 顶替，本次跳过"
  exit 4
fi
HOME_DIR="$(getent passwd "$TARGET_UID" 2>/dev/null | cut -d: -f6)"
HOME_DIR="${HOME_DIR:-/tmp}"

log "===== 开始（uid=$TARGET_UID user=$RUN_USER）====="

DL_RC=0
if command -v runuser >/dev/null 2>&1; then
  runuser -u "$RUN_USER" -- /usr/bin/env TRIM_PKGVAR="$VAR_DIR" HOME="$HOME_DIR" \
    /usr/bin/python3 "$APP_DIR/bing_wallpaper.py" >> "$LOG" 2>&1
  DL_RC=$?
else
  su -s /bin/sh "$RUN_USER" -c \
    "TRIM_PKGVAR='$VAR_DIR' HOME='$HOME_DIR' /usr/bin/python3 '$APP_DIR/bing_wallpaper.py'" >> "$LOG" 2>&1
  DL_RC=$?
fi

if [ "$DL_RC" -ne 0 ]; then
  log "⚠️ 下载步骤返回 $DL_RC（仍尝试复用已存在的今日图片）"
fi

/usr/bin/python3 "$APP_DIR/bin/wallpaper_helper.py" apply >> "$LOG" 2>&1
HELPER_RC=$?

log "===== 结束（下载 $DL_RC / 入库 $HELPER_RC）====="

# 日志只留最近 300 行
if [ -f "$LOG" ]; then
  tail -n 300 "$LOG" > "$LOG.tmp" 2>/dev/null && mv -f "$LOG.tmp" "$LOG" 2>/dev/null
  chmod 640 "$LOG" 2>/dev/null || true
fi

[ "$HELPER_RC" -eq 0 ] || exit 1
exit 0
