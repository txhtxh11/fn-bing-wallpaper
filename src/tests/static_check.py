#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""1.1.0 本地静态自检（Windows 上也能跑）。

覆盖：python 语法、bash 语法（若有 bash）、关键安全断言、打包结果结构与 checksum。
真机项（psql/trim_sac、fnOS 桌面识别）不在此脚本内，见 README「未验证」一节。
"""

import hashlib
import importlib.util
import os
import py_compile
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAILS = []


def check(name, condition, detail=""):
    if condition:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        FAILS.append(name)


def load_module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_python():
    print("[python]")
    for rel in ("app/bing_wallpaper.py", "app/bin/wallpaper_helper.py", "build_fpk.py"):
        path = os.path.join(ROOT, rel)
        try:
            py_compile.compile(path, cfile=os.path.join(tempfile.gettempdir(), "pyc_check.pyc"),
                               doraise=True)
            check(f"py_compile {rel}", True)
        except py_compile.PyCompileError as exc:
            check(f"py_compile {rel}", False, str(exc))


def test_bash():
    print("[bash]")
    bash = shutil.which("bash")
    if not bash:
        for candidate in (r"C:\Program Files\Git\bin\bash.exe",
                          r"C:\Program Files\Git\usr\bin\bash.exe",
                          "/bin/bash", "/usr/bin/bash"):
            if os.path.isfile(candidate):
                bash = candidate
                break
    if not bash:
        print("  skip 未找到 bash")
        return
    scripts = ["app/bin/run-daily.sh"]
    for name in os.listdir(os.path.join(ROOT, "pkg", "cmd")):
        scripts.append(os.path.join("pkg", "cmd", name))
    for rel in scripts:
        path = os.path.join(ROOT, rel)
        proc = subprocess.run([bash, "-n", path], capture_output=True, text=True)
        check(f"bash -n {rel}", proc.returncode == 0, proc.stderr.strip()[:200])


def test_downloader():
    print("[downloader]")
    module = load_module(os.path.join(ROOT, "app", "bing_wallpaper.py"), "bw_dl")
    check("拒绝相对路径", module.sanitize_dir("vol1/x") is None)
    check("拒绝 /etc", module.sanitize_dir("/etc/bing") is None)
    check("拒绝 ..", module.sanitize_dir("/vol1/../etc/x") is None)
    check("拒绝过浅路径", module.sanitize_dir("/vol1") is None)
    check("接受正常目录", module.sanitize_dir("/vol1/1000/bing-wallpaper") == "/vol1/1000/bing-wallpaper")

    with tempfile.TemporaryDirectory() as tmp:
        good = os.path.join(tmp, "a.jpg")
        with open(good, "wb") as handle:
            handle.write(b"\xff\xd8\xff" + b"0" * (200 * 1024))
        ok, _ = module.check_image(good)
        check("接受合法 JPEG", ok)

        bad = os.path.join(tmp, "b.jpg")
        with open(bad, "wb") as handle:
            handle.write(b"\x89PNG" + b"0" * (200 * 1024))
        ok, _ = module.check_image(bad)
        check("拒绝非 JPEG", not ok)

        small = os.path.join(tmp, "c.jpg")
        with open(small, "wb") as handle:
            handle.write(b"\xff\xd8\xff" + b"0")
        ok, _ = module.check_image(small)
        check("拒绝过小文件", not ok)


def test_helper():
    print("[helper]")
    module = load_module(os.path.join(ROOT, "app", "bin", "wallpaper_helper.py"), "bw_helper")
    with tempfile.TemporaryDirectory() as root:
        inside = os.path.join(root, "a.jpg")
        open(inside, "wb").close()
        check("realpath 在目录内", module.realpath_inside(inside, root))
        outside = os.path.join(tempfile.gettempdir(), "outside.jpg")
        check("realpath 越界拒绝", not module.realpath_inside(outside, root))

    source = open(os.path.join(ROOT, "app", "bin", "wallpaper_helper.py"), encoding="utf-8").read()
    check("helper 强制 root", "os.geteuid() != 0" in source)
    check("helper 不接受任意 uid 参数", 'argv[1] if len(argv) > 1 else "apply"' in source)
    check("单事务 BEGIN/COMMIT", "BEGIN;" in source and "COMMIT;" in source)
    check("psql 使用 ON_ERROR_STOP", "ON_ERROR_STOP" in source)
    check("不用字符串包含判断 INSERT/UPDATE", '"UPDATE" in' not in source and '"INSERT" in' not in source)
    check("O_NOFOLLOW", "O_NOFOLLOW" in source)


def test_lifecycle():
    print("[lifecycle]")
    cron_files = ("pkg/cmd/install_callback", "pkg/cmd/upgrade_callback", "pkg/cmd/config_callback")
    for rel in cron_files:
        text = open(os.path.join(ROOT, rel), encoding="utf-8").read()
        check(f"{rel} 无 CRON_TAG 过滤", "CRON_TAG" not in text)
        check(f"{rel} 用 cron.d 固定文件", "/etc/cron.d/fn-bing-wallpaper-weekly" in text)
        check(f"{rel} 任务行带明确用户 root", "5 0 * * * root " in text)
        check(f"{rel} 原子替换 cron", "mv -f" in text and ("mktemp /etc/cron.d/" in text or "$CRON_FILE.tmp" in text))

    uninstall = open(os.path.join(ROOT, "pkg", "cmd", "uninstall_callback"), encoding="utf-8").read()
    check("卸载删除 cron.d", 'rm -f "$CRON_FILE"' in uninstall)
    check("卸载清旧 root crontab", "crontab -l" in uninstall)

    runner = open(os.path.join(ROOT, "app", "bin", "run-daily.sh"), encoding="utf-8").read()
    check("run-daily 有 flock", "flock -n 9" in runner)
    check("run-daily 降权 runuser", "runuser -u" in runner)
    check("run-daily 不存在用户时不降级 root", 'exit 4' in runner)


def test_build():
    print("[build]")
    sys.path.insert(0, ROOT)
    import build_fpk  # noqa: E402

    fpk = build_fpk.build()
    check("fpk 存在", os.path.isfile(fpk))

    with tarfile.open(fpk, "r:gz") as tar:
        names = [member.name.lstrip("./") for member in tar.getmembers() if member.isfile()]
        members = {member.name.lstrip("./"): member for member in tar.getmembers() if member.isfile()}
        check("fpk 是 gzip 压缩（fnOS 要求）", open(fpk, "rb").read(2) == b"\x1f\x8b")
        dirnames = {member.name.rstrip("/") for member in tar.getmembers() if member.isdir()}
        check("包含顶层目录项", "." in dirnames)
        check("包含 config/ 目录项", "./config" in dirnames)
        check("包含 cmd/ 目录项", "./cmd" in dirnames)
        check("包含 manifest", "manifest" in members)
        check("包含 app.tgz", "app.tgz" in members)
        check("包含图标", "ICON.PNG" in members and "ICON_256.PNG" in members)
        for name in ("cmd/main", "cmd/install_callback", "cmd/config_callback",
                     "cmd/upgrade_callback", "cmd/uninstall_callback", "wizard/install",
                     "config/privilege", "config/resource"):
            check(f"包含 {name}", name in members)
        for name in ("cmd/main", "cmd/install_callback", "cmd/uninstall_callback"):
            check(f"{name} 可执行", members[name].mode & 0o111 != 0)

        manifest = tar.extractfile(members["manifest"]).read().decode("utf-8")
        app_tgz = tar.extractfile(members["app.tgz"]).read()
        md5 = hashlib.md5(app_tgz).hexdigest()
        check("manifest checksum = md5(app.tgz)", f"checksum                   = {md5}" in manifest)
        check("manifest 版本 1.1.0", "version                    = 1.1.0" in manifest)
        check("manifest appname 不变", "appname                    = fn-bing-wallpaper-weekly" in manifest)

    with tempfile.TemporaryDirectory() as tmp:
        with tarfile.open(os.path.join(tmp, "app.tgz"), "w:gz") as _:
            pass
    # app.tgz 内部结构
    import io
    with tarfile.open(fileobj=io.BytesIO(app_tgz), mode="r:gz") as inner:
        inner_names = {member.name: member for member in inner.getmembers() if member.isfile()}
        check("app.tgz 含下载器", "bing_wallpaper.py" in inner_names)
        check("app.tgz 含 helper", "bin/wallpaper_helper.py" in inner_names)
        check("app.tgz 含 run-daily", "bin/run-daily.sh" in inner_names)
        check("app.tgz 脚本可执行", inner_names["bin/run-daily.sh"].mode & 0o111 != 0)


def test_sql_script():
    print("[sql]")
    module = load_module(os.path.join(ROOT, "app", "bin", "wallpaper_helper.py"), "bw_sql")
    captured = {}

    def fake_psql(db, script, **params):
        captured["db"] = db
        captured["script"] = script
        captured["params"] = params
        return ["WID=7 CHANGED=1"]

    module.psql = fake_psql
    wid = module.apply_wallpaper(1000, "bing-2026-12-03", "/sac/a.jpg", "/sac/t.jpg", None)
    check("apply 返回新 id", wid == 7)
    script = captured["script"]
    check("SQL 有事务边界", "BEGIN;" in script and "COMMIT;" in script)
    check("SQL 用 psql 变量而非拼接", ":'uid'::int" in script and ":'name'" in script)
    check("SQL 未直接嵌入 uid 值", "VALUES (100, 1000" not in script)
    check("SQL 用 RETURNING 取 id", "RETURNING id AS wp_id" in script)
    check("SQL 用 count(*) 判断受影响行", "AS pref_changed" in script)
    check("新插入分支包含 wallpaper INSERT", "INSERT INTO wallpaper" in script)
    check("\\gset 前不能有分号（否则 query buffer 为空）",
          not re.search(r";\s*\n\s*\\gset", script))

    module2 = load_module(os.path.join(ROOT, "app", "bin", "wallpaper_helper.py"), "bw_sql2")
    captured.clear()
    module2.psql = fake_psql
    wid2 = module2.apply_wallpaper(1000, "bing-2026-12-03", "/sac/a.jpg", "/sac/t.jpg", 7)
    check("复用分支返回原 id", wid2 == 7)
    check("复用分支不重复 INSERT", "INSERT INTO wallpaper" not in captured["script"])


def test_download_flow():
    print("[download-flow]")
    import io
    import datetime

    module = load_module(os.path.join(ROOT, "app", "bing_wallpaper.py"), "bw_flow")

    class FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.close()
            return False

    payload = b"\xff\xd8\xff" + b"x" * (200 * 1024)

    with tempfile.TemporaryDirectory() as tmp:
        module.urllib.request.urlopen = lambda url, timeout=60: FakeResp(payload)
        dest = os.path.join(tmp, "bing-2026-12-03.jpg")
        size = module.download("https://example.invalid/x.jpg", dest, tmp)
        check("下载写入目标", os.path.isfile(dest) and size == len(payload))
        check("下载后无 .part 残留", not [n for n in os.listdir(tmp) if n.endswith(".part")])

        # 非法内容：必须抛错且不留下临时文件
        with tempfile.TemporaryDirectory() as tmp2:
            module.urllib.request.urlopen = lambda url, timeout=60: FakeResp(b"<html>nope</html>")
            try:
                module.download("https://example.invalid/x.jpg", os.path.join(tmp2, "a.jpg"), tmp2)
                check("拒绝非图片响应", False)
            except Exception:
                check("拒绝非图片响应", True)
            check("失败后无残留", os.listdir(tmp2) == [])

    with tempfile.TemporaryDirectory() as tmp:
        for day in range(1, 10):
            path = os.path.join(tmp, f"bing-2026-11-{day:02d}.jpg")
            with open(path, "wb") as handle:
                handle.write(b"\xff\xd8\xff" + b"0" * 1024)
            with open(os.path.join(tmp, f"thumb-bing-2026-11-{day:02d}.jpg"), "wb") as handle:
                handle.write(b"\xff\xd8\xff" + b"0" * 64)
        module.rotate(tmp, 7, "2026-12-03")
        full = [n for n in os.listdir(tmp) if n.startswith("bing-")]
        thumbs = [n for n in os.listdir(tmp) if n.startswith("thumb-bing-")]
        check("轮换保留 7 张", len(full) == 7)
        check("轮换同步删除缩略图", len(thumbs) == 7)


def main():
    test_python()
    test_bash()
    test_downloader()
    test_download_flow()
    test_helper()
    test_sql_script()
    test_lifecycle()
    test_build()
    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项: {FAILS}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
