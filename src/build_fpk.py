#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 pkg/ + app/ 打包成飞牛 .fpk。

飞牛 .fpk = **gzip 压缩的 tar**（与官方 fnpack / 1.0.4 一致），内部 app.tgz 也是一层 tar.gz。
checksum = 内层 app.tgz 的 MD5（1.0.4 与 fnpack 的规则一致）。

产物：
  dist/fn-bing-wallpaper-weekly-1.1.0.fpk
  dist/SHA256SUMS
"""

import gzip
import hashlib
import os
import shutil
import tarfile

ROOT = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.join(ROOT, "pkg")
APP = os.path.join(ROOT, "app")
ASSETS = os.path.join(ROOT, "assets")
OUT = os.path.join(ROOT, "dist")

NAME = "fn-bing-wallpaper-weekly"
VERSION = "1.1.0"
DISPLAY = "每日必应壁纸"
DESC = ("每日自动下载必应 4K 壁纸并设为桌面壁纸，保留最近 7 张；"
        "下载以普通用户运行，入库由受限 root helper 完成。")
MAINTAINER = "TXH"
MIN_OS = "1.1.8"
CHANGELOG = "1.1.0 安全重构：下载降权到普通用户；root helper 单事务入库；修 cron 重复与卸载残留"

# 固定 mtime，保证同样输入产出同样字节（fnOS 不依赖 mtime）
FIXED_MTIME = 1790000000

MODES = {
    "cmd/main": 0o755,
    "cmd/install_init": 0o755,
    "cmd/install_callback": 0o755,
    "cmd/uninstall_init": 0o755,
    "cmd/uninstall_callback": 0o755,
    "cmd/upgrade_init": 0o755,
    "cmd/upgrade_callback": 0o755,
    "cmd/config_init": 0o755,
    "cmd/config_callback": 0o755,
    "config/privilege": 0o644,
    "config/resource": 0o644,
    "wizard/install": 0o644,
}

APP_FILES = [
    ("app/bing_wallpaper.py", "bing_wallpaper.py", 0o755),
    ("app/bin/run-daily.sh", "bin/run-daily.sh", 0o755),
    ("app/bin/wallpaper_helper.py", "bin/wallpaper_helper.py", 0o755),
]

# 与 1.0.4 相同的顶层顺序（manifest / 图标 / wizard / cmd）
ORDER = [
    "config/privilege",
    "config/resource",
    "app.tgz",
    "manifest",
    "ICON_256.PNG",
    "ICON.PNG",
    "wizard/install",
    "cmd/main",
    "cmd/install_init",
    "cmd/install_callback",
    "cmd/uninstall_init",
    "cmd/uninstall_callback",
    "cmd/upgrade_init",
    "cmd/upgrade_callback",
    "cmd/config_init",
    "cmd/config_callback",
]


def manifest_text(checksum):
    rows = [
        ("appname", NAME),
        ("version", VERSION),
        ("display_name", DISPLAY),
        ("desc", DESC),
        ("platform", "x86"),
        ("source", "thirdparty"),
        ("maintainer", MAINTAINER),
        ("maintainer_url", "https://github.com/txhtxh11"),
        ("distributor", MAINTAINER),
        ("distributor_url", "https://txhtxh11.github.io"),
        ("ctl_stop", "false"),
        ("checkport", "false"),
        ("os_min_version", MIN_OS),
        ("disable_authorization_path", "true"),
        ("changelog", CHANGELOG),
        ("checksum", checksum),
    ]
    return "".join(f"{key:<27}= {value}\n" for key, value in rows)


def add_dir(tar, name):
    info = tarfile.TarInfo(name)
    info.type = tarfile.DIRTYPE
    info.mode = 0o755
    info.uid = info.gid = 0
    info.uname = info.gname = "root"
    info.mtime = FIXED_MTIME
    tar.addfile(info)


def add_file(tar, path, arcname, mode):
    info = tar.gettarinfo(path, arcname=arcname)
    info.uid = info.gid = 0
    info.uname = info.gname = "root"
    info.mode = mode
    info.mtime = FIXED_MTIME
    # USTAR 不写 PAX 扩展头；飞牛的解析器对 @PaxHeader 不友好
    info.pax_headers = {}
    with open(path, "rb") as handle:
        tar.addfile(info, handle)


class GzTar:
    """确定性的 tar.gz 写入器（gzip mtime=0，USTAR 格式）。"""

    def __init__(self, path):
        self.raw = open(path, "wb")
        self.gz = gzip.GzipFile(filename="", mode="wb", fileobj=self.raw, mtime=0, compresslevel=9)
        self.tar = tarfile.open(fileobj=self.gz, mode="w", format=tarfile.USTAR_FORMAT)

    def __enter__(self):
        return self.tar

    def __exit__(self, *exc):
        self.tar.close()
        self.gz.close()
        self.raw.close()
        return False


def build():
    for rel in MODES:
        if not os.path.isfile(os.path.join(PKG, rel)):
            raise SystemExit(f"缺少文件: pkg/{rel}")
    for src, _arc, _mode in APP_FILES:
        if not os.path.isfile(os.path.join(ROOT, src)):
            raise SystemExit(f"缺少文件: {src}")

    if os.path.exists(OUT):
        shutil.rmtree(OUT)
    os.makedirs(OUT)
    stage = os.path.join(OUT, "stage")
    os.makedirs(stage)

    # 1) 内层 app.tgz（tar.gz）
    app_tgz = os.path.join(stage, "app.tgz")
    with GzTar(app_tgz) as tar:
        for src, arc, mode in APP_FILES:
            add_file(tar, os.path.join(ROOT, src), arc, mode)

    checksum = hashlib.md5(open(app_tgz, "rb").read()).hexdigest()

    # 2) 顶层文件
    for rel, mode in MODES.items():
        dst = os.path.join(stage, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(os.path.join(PKG, rel), dst)

    with open(os.path.join(stage, "manifest"), "w", encoding="utf-8", newline="\n") as handle:
        handle.write(manifest_text(checksum))

    for icon in ("ICON.PNG", "ICON_256.PNG"):
        src = os.path.join(ASSETS, icon)
        if not os.path.isfile(src):
            raise SystemExit(f"缺少图标: assets/{icon}")
        shutil.copyfile(src, os.path.join(stage, icon))

    # 3) 打成 gzip tar（.fpk）
    fpk = os.path.join(OUT, f"{NAME}-{VERSION}.fpk")
    with GzTar(fpk) as tar:
        add_dir(tar, "./")
        emitted_dirs = set()
        for rel in ORDER:
            parent = os.path.dirname(rel)
            if parent and parent not in emitted_dirs:
                add_dir(tar, f"./{parent}/")
                emitted_dirs.add(parent)
            add_file(tar, os.path.join(stage, rel), "./" + rel, MODES.get(rel, 0o644))

    digest = hashlib.sha256(open(fpk, "rb").read()).hexdigest()
    with open(os.path.join(OUT, "SHA256SUMS"), "w", encoding="utf-8", newline="\n") as handle:
        handle.write(f"{digest}  {os.path.basename(fpk)}\n")

    shutil.rmtree(stage)

    print(f"生成: {fpk}")
    print(f"大小: {os.path.getsize(fpk)} 字节")
    print(f"app.tgz md5: {checksum}")
    print(f"fpk sha256: {digest}")
    return fpk


if __name__ == "__main__":
    build()
