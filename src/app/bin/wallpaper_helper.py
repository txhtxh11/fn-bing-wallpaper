#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fn-bing-wallpaper-weekly 1.1.0 · 受限 root helper

由 root 的 run-daily.sh 调用（普通用户没有任何提权入口），只做固定三件事：

  apply  校验下载器落下的当日图 + 缩略图 -> 复制进飞牛壁纸目录 -> 单事务写库并设壁纸
  check  检查 psql 连通性与两张表是否存在
  （未来如需手动触发再引入 sudoers；当前不安装任何 sudo 规则）

它不接受任意路径、任意 SQL、任意 uid：目标 uid 来自 root 所有的 app.conf，
文件名由日期推出，图片必须通过真实路径 / 普通文件 / 属主 / 体积 / JPEG magic 校验。
"""

import datetime
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import time
import uuid

VAR_DIR = os.environ.get("TRIM_PKGVAR") or "/vol1/@appdata/fn-bing-wallpaper-weekly"
CONF_FILE = os.path.join(VAR_DIR, "app.conf")
LOG_FILE = os.path.join(VAR_DIR, "helper.log")

WALLPAPER_ROOT = "/usr/trim/var/trim_sac/wallpaper"
DEFAULT_DIR = "/vol1/1000/bing-wallpaper"

MIN_BYTES = 100 * 1024
MAX_BYTES = 80 * 1024 * 1024
MIN_THUMB_BYTES = 1024
JPEG_MAGIC = b"\xff\xd8\xff"

O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


class HelperError(Exception):
    pass


def log(msg):
    line = f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    try:
        fd = os.open(LOG_FILE, os.O_WRONLY | os.O_CREAT | os.O_APPEND | O_NOFOLLOW, 0o640)
        try:
            os.write(fd, (line + "\n").encode("utf-8"))
        finally:
            os.close(fd)
    except OSError:
        pass


def read_conf():
    conf = {"dl_dir": DEFAULT_DIR, "target_uid": 1000}
    try:
        with open(CONF_FILE, "r", encoding="utf-8", errors="replace") as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key, value = key.strip(), value.strip()
                if key == "dl_dir" and value:
                    conf["dl_dir"] = value
                elif key == "target_uid" and value.isdigit():
                    conf["target_uid"] = int(value)
    except FileNotFoundError:
        raise HelperError(f"配置不存在: {CONF_FILE}")
    return conf


def psql(db, script, **params):
    """以 postgres 身份执行 SQL 脚本（stdin），返回非空输出行。

    值全部走 psql 变量（:'name'），不拼 SQL 字面量。ON_ERROR_STOP 保证出错即回滚退出。
    """
    cmd = ["psql", "-d", db, "-At", "-v", "ON_ERROR_STOP=1"]
    for key, value in params.items():
        cmd += ["-v", f"{key}={value}"]
    inner = " ".join(shlex.quote(part) for part in cmd)
    try:
        proc = subprocess.run(
            ["su", "-s", "/bin/sh", "postgres", "-c", inner],
            input=script, text=True, capture_output=True, timeout=120,
        )
    except Exception as exc:  # noqa: BLE001
        raise HelperError(f"psql({db}) 调用失败: {exc}")
    if proc.returncode != 0:
        raise HelperError(f"psql({db}) 失败: {(proc.stderr or '').strip()[:400]}")
    return [line.strip() for line in (proc.stdout or "").splitlines() if line.strip()]


def realpath_inside(path, root):
    real = os.path.realpath(path)
    root_real = os.path.realpath(root)
    return real == root_real or real.startswith(root_real + os.sep)


def validate_source(path, dl_dir, owner_uid, min_bytes=MIN_BYTES, max_bytes=MAX_BYTES):
    """校验 helper 要复制的文件：不跟随链接、普通文件、属主正确、体积、JPEG magic。"""
    if not realpath_inside(path, dl_dir):
        raise HelperError(f"路径越界: {path}")
    try:
        fd = os.open(path, os.O_RDONLY | O_NOFOLLOW)
    except OSError as exc:
        raise HelperError(f"无法安全打开 {path}: {exc}")
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise HelperError(f"不是普通文件: {path}")
        if st.st_uid != owner_uid and st.st_uid != 0:
            raise HelperError(f"属主不是目标用户({st.st_uid} != {owner_uid})，也不是 root: {path}")
        if not (min_bytes <= st.st_size <= max_bytes):
            raise HelperError(f"体积异常({st.st_size}): {path}")
        head = os.read(fd, 3)
        if head != JPEG_MAGIC:
            raise HelperError(f"不是 JPEG: {path}")
        return st.st_size
    finally:
        os.close(fd)


def write_all(fd, data):
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        view = view[written:]


def copy_regular(src_path, dst_path):
    """安全复制：源 O_NOFOLLOW，目标 O_EXCL|O_NOFOLLOW，fsync 后落盘。"""
    sfd = os.open(src_path, os.O_RDONLY | O_NOFOLLOW)
    try:
        st = os.fstat(sfd)
        if not stat.S_ISREG(st.st_mode):
            raise HelperError(f"源不是普通文件: {src_path}")
        dfd = os.open(dst_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | O_NOFOLLOW, 0o644)
        try:
            while True:
                chunk = os.read(sfd, 1024 * 1024)
                if not chunk:
                    break
                write_all(dfd, chunk)
            os.fsync(dfd)
        finally:
            os.close(dfd)
    finally:
        os.close(sfd)


def user_exists(uid):
    rows = psql("trim", "SELECT EXISTS(SELECT 1 FROM users WHERE uid = :'uid'::int);", uid=str(uid))
    return rows and rows[-1] == "t"


def find_today_row(uid, name):
    rows = psql(
        "trim_sac",
        "SELECT id FROM wallpaper WHERE user_id = :'uid'::int AND name = :'name' "
        "AND created_at >= date_trunc('day', now()) ORDER BY id DESC LIMIT 1;",
        uid=str(uid), name=name,
    )
    for row in reversed(rows):
        if row.isdigit():
            return int(row)
    return None


def parse_wid_changed(rows):
    for row in rows:
        match = re.search(r"WID=(\d+)\s+CHANGED=(\d+)", row)
        if match:
            return int(match.group(1)), int(match.group(2))
    raise HelperError(f"无法解析数据库返回: {rows}")


def apply_wallpaper(uid, name, url, thumb_url, reuse_id):
    """单事务：写 wallpaper 记录（或复用）+ 设 user_preference。"""
    if reuse_id is None:
        head = (
            "INSERT INTO wallpaper\n"
            "  (type, user_id, name, url, thumbnail_url, is_dynamic, created_at, updated_at)\n"
            "VALUES (100, :'uid'::int, :'name', :'url', :'turl', 'f', now(), now())\n"
            "RETURNING id AS wp_id\n"
            "\\gset\n"
        )
    else:
        head = f"\\set wp_id {int(reuse_id)}\n"

    body = (
        "WITH upd AS (\n"
        "  UPDATE user_preference\n"
        "     SET single_photo_wp_id = :wp_id::int, wallpaper_type = 100, updated_at = now()\n"
        "   WHERE user_id = :'uid'::int\n"
        "  RETURNING 1\n"
        "), ins AS (\n"
        "  INSERT INTO user_preference\n"
        "    (user_id, wallpaper_type, single_photo_wp_id, single_color_wp_id,\n"
        "     dynamic_wp_id, fill_mode_type, bg_opacity, created_at, updated_at)\n"
        "  SELECT :'uid'::int, 100, :wp_id::int, 0, 0, 0, 100, now(), now()\n"
        "   WHERE NOT EXISTS (SELECT 1 FROM upd)\n"
        "  RETURNING 1\n"
        ")\n"
        "SELECT (SELECT count(*) FROM upd) + (SELECT count(*) FROM ins) AS pref_changed\n"
        "\\gset\n"
        "SELECT 'WID=' || :wp_id || ' CHANGED=' || :pref_changed;\n"
        "COMMIT;\n"
    )

    script = "\\set ON_ERROR_STOP on\nBEGIN;\n" + head + body
    rows = psql("trim_sac", script, uid=str(uid), name=name, url=url, turl=thumb_url)
    wid, changed = parse_wid_changed(rows)
    if changed < 1:
        raise HelperError(f"user_preference 未更新（changed={changed}）")
    return wid


def delete_row(wid, uid):
    try:
        psql("trim_sac",
             "DELETE FROM wallpaper WHERE id = :'wp'::int AND user_id = :'uid'::int;",
             wp=str(wid), uid=str(uid))
        return True
    except HelperError as exc:
        log(f"清理壁纸记录失败: {exc}")
        return False


def cleanup_orphans(uid, wdir, max_age=48 * 3600):
    """清理「上次复制完文件但没写成库」留下的孤儿文件。

    只动本应用目标用户的壁纸目录；只删 48h 以上、未在 wallpaper 表里引用的 .jpg。
    数据库不可用时跳过，不影响主流程。
    """
    try:
        rows = psql(
            "trim_sac",
            "SELECT url || '|' || COALESCE(thumbnail_url, '') FROM wallpaper "
            "WHERE user_id = :'uid'::int;",
            uid=str(uid),
        )
    except HelperError as exc:
        log(f"孤儿清理跳过（查库失败）: {exc}")
        return
    referenced = set()
    for row in rows:
        for part in row.split("|"):
            if part:
                referenced.add(os.path.basename(part))
    cutoff = time.time() - max_age
    removed = 0
    try:
        names = os.listdir(wdir)
    except OSError:
        return
    for name in names:
        if not name.endswith(".jpg") or name in referenced:
            continue
        path = os.path.join(wdir, name)
        try:
            info = os.lstat(path)
        except OSError:
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_mtime >= cutoff:
            continue
        try:
            os.unlink(path)
            removed += 1
        except OSError:
            pass
    if removed:
        log(f"清理孤儿壁纸文件 {removed} 个（uid={uid}）")


def cmd_check():
    psql("trim", "SELECT 1;")
    rows = psql(
        "trim_sac",
        "SELECT count(*) FROM information_schema.tables "
        "WHERE table_name IN ('wallpaper', 'user_preference');",
    )
    count = rows[-1] if rows else "0"
    if count != "2":
        raise HelperError(f"trim_sac 缺少表（found={count}）")
    log("check: psql/trim/trim_sac 正常")


def cmd_apply():
    conf = read_conf()
    uid = int(conf["target_uid"])
    if uid < 1000 or uid > 65533:
        raise HelperError(f"target_uid 不合法: {uid}")

    dl_dir = conf["dl_dir"]
    if not dl_dir.startswith("/"):
        raise HelperError(f"dl_dir 不合法: {dl_dir}")

    today = datetime.date.today()
    name = f"bing-{today:%Y-%m-%d}"
    src_full = os.path.join(dl_dir, name + ".jpg")
    src_thumb = os.path.join(dl_dir, "thumb-" + name + ".jpg")

    marker = os.path.join(VAR_DIR, "last_set.txt")
    try:
        with open(marker, "r", encoding="utf-8") as f:
            if f.read().strip() == f"{today:%Y-%m-%d}:{uid}":
                log(f"今日已设置过（{today:%Y-%m-%d}, uid={uid}），跳过")
                return 0
    except FileNotFoundError:
        pass
    except OSError:
        pass

    if not user_exists(uid):
        raise HelperError(f"uid={uid} 在 fnOS 用户表中不存在")

    if not os.path.isfile(src_full):
        log(f"今日图片不存在，跳过: {src_full}")
        return 5
    validate_source(src_full, dl_dir, uid)

    use_thumb = os.path.isfile(src_thumb)
    if use_thumb:
        try:
            validate_source(src_thumb, dl_dir, uid, min_bytes=MIN_THUMB_BYTES)
        except HelperError as exc:
            log(f"缩略图不可用，改用原图: {exc}")
            use_thumb = False

    wdir = os.path.join(WALLPAPER_ROOT, str(uid))
    if os.path.islink(wdir):
        raise HelperError(f"壁纸目录是符号链接，拒绝操作: {wdir}")
    os.makedirs(wdir, exist_ok=True)
    cleanup_orphans(uid, wdir)

    fname = f"{uuid.uuid4()}.jpg"
    tname = f"thumb-{fname}"
    dst_full = os.path.join(wdir, fname)
    dst_thumb = os.path.join(wdir, tname)
    url = f"/sac/desktop/v1/bgImg/{fname}"
    thumb_url = f"/sac/desktop/v1/bgImg/{tname}"

    created = []
    inserted_id = None
    try:
        # 1) 文件先落盘（失败可完全清理），数据库后写（失败回滚）
        copy_regular(src_full, dst_full)
        created.append(dst_full)
        copy_regular(src_thumb if use_thumb else src_full, dst_thumb)
        created.append(dst_thumb)
        os.chmod(dst_full, 0o644)
        os.chmod(dst_thumb, 0o644)

        # 2) 今日已有可用记录则复用（避免重复入库）
        reuse = find_today_row(uid, name)
        if reuse is not None:
            log(f"今日已有壁纸条目 id={reuse}，复用并重设壁纸")
            old_name = None
            rows = psql("trim_sac",
                        "SELECT url FROM wallpaper WHERE id = :'wp'::int;", wp=str(reuse))
            if rows:
                old_name = os.path.basename(rows[-1])
            if not old_name or not os.path.isfile(os.path.join(wdir, old_name)):
                log("旧记录对应文件已不存在，改为新建记录")
                reuse = None

        if reuse is None:
            # 文件已就位，这里只写库；宽限：库写失败则删除文件
            pass
        else:
            for path in created:
                try:
                    os.unlink(path)
                except OSError:
                    pass
            created = []

        wid = apply_wallpaper(uid, name, url, thumb_url, reuse)
        if reuse is None:
            inserted_id = wid

        # 3) 成功标记只在全部成功之后写
        fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | O_NOFOLLOW, 0o644)
        try:
            os.write(fd, f"{today:%Y-%m-%d}:{uid}\n".encode("utf-8"))
        finally:
            os.close(fd)

        log(f"完成：wallpaper id={wid}，uid={uid}，文件 {fname}")
        return 0
    except Exception:
        for path in created:
            try:
                os.unlink(path)
            except OSError:
                pass
        if inserted_id is not None:
            delete_row(inserted_id, uid)
        raise


def main(argv):
    if os.geteuid() != 0:
        log("拒绝执行：不是 root")
        return 3
    cmd = argv[1] if len(argv) > 1 else "apply"
    if cmd not in ("apply", "check"):
        log(f"未知子命令: {cmd}")
        return 2
    try:
        if cmd == "check":
            cmd_check()
            return 0
        return cmd_apply()
    except HelperError as exc:
        log(f"失败: {exc}")
        return 6
    except Exception as exc:  # noqa: BLE001
        log(f"异常: {type(exc).__name__}: {exc}")
        return 6


if __name__ == "__main__":
    sys.exit(main(sys.argv))
