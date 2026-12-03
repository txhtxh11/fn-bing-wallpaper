#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fn-bing-wallpaper-weekly 1.1.0 · 下载器（以普通用户身份运行）

职责：
  1. 读 ${TRIM_PKGVAR}/app.conf（root 写入，0644，只含 dl_dir/keep/target_uid/reboot_run）
  2. 把当天的必应 4K 图落到用户自己的目录（随机临时名 + os.replace，不跟随符号链接）
  3. 用 ffmpeg 在用户权限下生成缩略图（ffmpeg 本身不需要 root）
  4. 轮换，只保留最近 keep 张正式图及对应缩略图

不接触数据库、不写 /usr/trim、不写应用数据目录，因此不需要 root。
入库与设壁纸由 root helper（bin/wallpaper_helper.py）完成。
"""

import datetime
import glob
import json
import os
import posixpath
import sys
import tempfile
import urllib.request

API_URL = ("https://www.bing.com/HPImageArchive.aspx"
           "?format=js&idx=0&n=1&mkt=zh-CN")

DEFAULT_VAR = "/vol1/@appdata/fn-bing-wallpaper-weekly"
DEFAULT_DIR = "/vol1/1000/bing-wallpaper"
DEFAULT_KEEP = 7
THUMB_WIDTH = 480

VAR_DIR = os.environ.get("TRIM_PKGVAR") or DEFAULT_VAR
CONF_FILE = os.path.join(VAR_DIR, "app.conf")

# 不允许把下载目录指到系统目录（安装向导是自由文本，必须自己兜底）
DENY_PREFIXES = (
    "/etc", "/usr", "/bin", "/sbin", "/lib", "/lib64", "/boot", "/root",
    "/proc", "/sys", "/dev", "/run", "/var", "/tmp",
)

MIN_BYTES = 100 * 1024
MAX_BYTES = 80 * 1024 * 1024
JPEG_MAGIC = b"\xff\xd8\xff"


def log(msg):
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def read_conf(path=CONF_FILE):
    conf = {"dl_dir": DEFAULT_DIR, "keep": DEFAULT_KEEP, "target_uid": 1000}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key, value = key.strip(), value.strip()
                if key == "dl_dir" and value:
                    conf["dl_dir"] = value
                elif key == "keep" and value.isdigit():
                    conf["keep"] = max(1, min(30, int(value)))
                elif key == "target_uid" and value.isdigit():
                    conf["target_uid"] = int(value)
    except FileNotFoundError:
        log(f"配置不存在（用默认值）: {path}")
    except Exception as exc:  # noqa: BLE001 - 配置读失败不应中断下载
        log(f"配置读取失败（用默认值）: {exc}")
    return conf


def sanitize_dir(path):
    """只接受普通存储路径；拒绝系统目录、相对路径、..、以及过浅的路径。"""
    if not path or not path.startswith("/"):
        return None
    path = posixpath.normpath(path)
    if path == "/" or ".." in path.split("/"):
        return None
    if len([part for part in path.split("/") if part]) < 2:
        return None
    for deny in DENY_PREFIXES:
        if path == deny or path.startswith(deny + "/"):
            return None
    return path


def check_image(path, min_bytes=MIN_BYTES, max_bytes=MAX_BYTES):
    """体积与 JPEG magic 校验；返回 (ok, reason)。"""
    try:
        if os.path.islink(path):
            return False, "是符号链接"
        if not os.path.isfile(path):
            return False, "不是普通文件"
        size = os.path.getsize(path)
    except OSError as exc:
        return False, f"取不到大小: {exc}"
    if size < min_bytes:
        return False, f"文件过小: {size}"
    if size > max_bytes:
        return False, f"文件过大: {size}"
    try:
        with open(path, "rb") as f:
            if f.read(3) != JPEG_MAGIC:
                return False, "不是 JPEG（magic 不匹配）"
    except OSError as exc:
        return False, f"读取失败: {exc}"
    return True, ""


def download(url, dest, dl_dir):
    """把 url 下到随机临时文件，校验后原子替换到 dest。

    临时文件名不可预测，写入只发生在自己创建的 fd 上；os.replace 不会跟随
    目标位置的符号链接，因此预置软链接无法把内容写到别处。
    """
    fd, tmp = tempfile.mkstemp(dir=dl_dir, prefix=".bing-", suffix=".part")
    try:
        with os.fdopen(fd, "wb") as out, urllib.request.urlopen(url, timeout=60) as resp:
            total = 0
            while True:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_BYTES:
                    raise RuntimeError(f"响应过大（>{MAX_BYTES} bytes）")
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        ok, reason = check_image(tmp)
        if not ok:
            raise RuntimeError(reason)
        os.chmod(tmp, 0o644)
        os.replace(tmp, dest)
        return os.path.getsize(dest)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def make_thumb(src, dst):
    """ffmpeg 生成 480 宽缩略图；先写随机临时名再原子替换。

    ffmpeg 不需要 root，因此放在普通用户进程里执行。
    """
    tmp = dst + ".tmp"
    for stale in (tmp,):
        try:
            os.unlink(stale)
        except OSError:
            pass
    try:
        import subprocess
        proc = subprocess.run(
            ["ffmpeg", "-nostdin", "-y", "-i", src,
             "-vf", f"scale={THUMB_WIDTH}:-2", "-q:v", "4", tmp],
            capture_output=True, timeout=120,
        )
        if proc.returncode == 0 and os.path.isfile(tmp) and os.path.getsize(tmp) > 1024:
            os.chmod(tmp, 0o644)
            os.replace(tmp, dst)
            return True
        log(f"缩略图生成失败（rc={proc.returncode}），将回退为原图")
    except Exception as exc:  # noqa: BLE001
        log(f"缩略图生成异常: {exc}")
    try:
        os.unlink(tmp)
    except OSError:
        pass
    return False


def rotate(dl_dir, keep, today):
    pattern = os.path.join(dl_dir, "bing-*.jpg")
    files = [p for p in sorted(glob.glob(pattern))
             if os.path.isfile(p) and not os.path.islink(p)]
    removed = 0
    for old in files[:-keep]:
        try:
            os.unlink(old)
            removed += 1
            log(f"轮换清理: {old}")
        except OSError as exc:
            log(f"清理失败 {old}: {exc}")
        thumb = os.path.join(dl_dir, "thumb-" + os.path.basename(old))
        try:
            os.unlink(thumb)
        except OSError:
            pass

    # 清理不属于任何保留日期的缩略图 + 一天以上的残留临时文件
    kept_dates = {os.path.basename(p) for p in files[-keep:]}
    for thumb in glob.glob(os.path.join(dl_dir, "thumb-bing-*.jpg")):
        if os.path.basename(thumb).replace("thumb-", "") not in kept_dates:
            try:
                os.unlink(thumb)
            except OSError:
                pass

    cutoff = datetime.datetime.now().timestamp() - 86400
    for junk in glob.glob(os.path.join(dl_dir, ".bing-*.part")):
        try:
            if os.path.getmtime(junk) < cutoff:
                os.unlink(junk)
        except OSError:
            pass
    for junk in glob.glob(os.path.join(dl_dir, "thumb-*.jpg.tmp")):
        try:
            if os.path.getmtime(junk) < cutoff:
                os.unlink(junk)
        except OSError:
            pass
    if removed:
        log(f"本次清理 {removed} 张旧壁纸")


def main():
    conf = read_conf()
    dl_dir = sanitize_dir(conf["dl_dir"])
    if not dl_dir:
        log(f"下载目录不合法，拒绝执行: {conf['dl_dir']!r}")
        return 1
    try:
        os.makedirs(dl_dir, mode=0o750, exist_ok=True)
    except OSError as exc:
        log(f"无法创建下载目录 {dl_dir}: {exc}")
        return 1

    today = datetime.date.today().strftime("%Y-%m-%d")
    dest = os.path.join(dl_dir, f"bing-{today}.jpg")
    thumb = os.path.join(dl_dir, f"thumb-bing-{today}.jpg")

    if os.path.isfile(dest) and os.path.getsize(dest) > MIN_BYTES:
        log(f"今日壁纸已存在，跳过下载: {dest}")
    else:
        log(f"今日壁纸缺失，开始下载（dir={dl_dir}）")
        try:
            with urllib.request.urlopen(API_URL, timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            image_url = "https://www.bing.com" + data["images"][0]["urlbase"] + "_UHD.jpg"
        except Exception as exc:  # noqa: BLE001
            log(f"获取必应接口失败: {exc}")
            return 1
        log(f"壁纸地址: {image_url}")
        try:
            size = download(image_url, dest, dl_dir)
        except Exception as exc:  # noqa: BLE001
            log(f"下载失败: {exc}")
            return 1
        log(f"下载完成 {size} bytes -> {dest}")

    if not (os.path.isfile(thumb) and os.path.getsize(thumb) > 1024):
        log("生成缩略图")
        make_thumb(dest, thumb)

    rotate(dl_dir, conf["keep"], today)
    return 0


if __name__ == "__main__":
    sys.exit(main())
