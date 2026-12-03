# fn-bing-wallpaper-weekly 1.1.0 · 安全重构版

飞牛 fnOS 应用：每日必应 4K 壁纸，保留最近 7 张，自动入库并设为桌面壁纸。

1.1.0 把 1.0.4 的「整个 Python 以 root 跑」拆成了两段：

```
/etc/cron.d/fn-bing-wallpaper-weekly
        │  00:05 / 开机 +60s
        ▼
bin/run-daily.sh（root，flock 互斥，固定路径，无可拼接参数）
        │
        ├─ runuser -u <target_uid> ──► bing_wallpaper.py
        │      · 请求 Bing API、下载 4K 图
        │      · 随机临时文件 + O_NOFOLLOW + JPEG magic/体积校验
        │      · ffmpeg 生成 480 宽缩略图（不需要 root）
        │      · 只保留最近 7 张（含缩略图）
        │
        └─ root ──► bin/wallpaper_helper.py apply
               · 复核源文件：realpath 在 dl_dir 内、普通文件、属主=target_uid、JPEG
               · 复制进 /usr/trim/var/trim_sac/wallpaper/<uid>/（O_EXCL|O_NOFOLLOW）
               · 单个 psql 事务：INSERT wallpaper（或复用今日行）+ 设 user_preference
               · 失败回滚事务并删除本次新建文件
               · 顺手清理 48h 以上、未被 wallpaper 表引用的孤儿文件
```

没有常驻进程、没有监听端口、没有 sudoers 规则、没有向普通用户开放的提权入口。

## 目录

```
app/
  bing_wallpaper.py         # 普通用户：下载 + 缩略图 + 轮换
  bin/run-daily.sh          # root：调度包装（flock + runuser + helper）
  bin/wallpaper_helper.py   # root：校验 + 落盘 + 单事务入库
pkg/
  manifest 由 build_fpk.py 生成
  config/privilege          # fnOS 生命周期脚本仍以 root 执行（见下）
  cmd/*                     # install/config/upgrade/uninstall + main
  wizard/install            # 安装/设置页字段
assets/                     # ICON.PNG / ICON_256.PNG（沿用 1.0.4）
build_fpk.py                # 打包 dist/fn-bing-wallpaper-weekly-1.1.0.fpk
tests/static_check.py       # 本地静态自检（含打包校验）
```

## 安装

应用中心 → 手动安装 → 选择 `dist/fn-bing-wallpaper-weekly-1.1.0.fpk`。

向导三个字段：

| 字段 | 默认 | 说明 |
|---|---|---|
| 壁纸保存目录 | `/vol1/1000/bing-wallpaper` | 不存在会自动创建，并 chown 给下面的 UID |
| 壁纸所属用户 UID | `1000` | 下载/缩略图以该用户运行；壁纸只设置给这个用户 |
| 开机自动补刷 | 开启 | 关闭后不写 `@reboot` 任务 |

> 固定 1000 的版本：把 `pkg/wizard/install` 里的 `wizard_uid` 项删掉，install/upgrade 回调的默认值本来就是 1000。

安装时会检查：`/usr/bin/python3`、ffmpeg（缺失只告警，缩略图回退原图）、目标 UID 是否存在、下载目录对目标用户可写。任何一项不满足会**中止安装**并写 `install.log`，不会悄悄回退成 root。

## 从 1.0.4 升级

直接安装 1.1.0 覆盖即可。`upgrade_callback` 会：

- 保留 1.0.4 的 `dl_dir` 与开机补刷设置（`app.conf` 只是补齐 `target_uid` / `app_dir`）；
- 删除 1.0.4 写在 **root crontab** 里的旧任务（那批任务行里含应用名，可整组清掉）；
- 重建唯一的 `/etc/cron.d/fn-bing-wallpaper-weekly`；
- 保留 `/vol1/1000/bing-wallpaper` 里的图片、`cron.log`、`last_set.txt` 和已经入库的壁纸记录。

## 卸载

应用中心卸载即可：删除 cron.d 任务、清理 root crontab 残留；**不会删除**用户下载的壁纸和已入库的壁纸记录。

## 配置

`/vol1/@appdata/fn-bing-wallpaper-weekly/app.conf`（root 所有 0644，普通用户只读）：

```ini
app_dir=/vol1/@appcenter/fn-bing-wallpaper-weekly
dl_dir=/vol1/1000/bing-wallpaper
keep=7
target_uid=1000
reboot_run=true
```

设置页保存时只覆盖本次提交的字段，未提交的保留原值；`dl_dir` 必须是绝对路径、`target_uid` 必须是本机存在的用户，否则拒绝保存。

## 1.0.4 的问题对照

| 1.0.4 问题 | 1.1.0 处理 |
|---|---|
| 下载器以 root 运行，`.part` 固定文件名 + `urlretrieve`，可被预置符号链接利用 | 下载降权到目标用户；`mkstemp` 随机名 + `os.replace`；helper 再以 `O_NOFOLLOW` 复核 |
| `SELECT uid FROM users ORDER BY uid LIMIT 1` 取最小 UID | 使用 `target_uid`（向导/配置），并校验用户存在 |
| `config/upgrade` 用 `grep -v "# fn-bing-wallpaper-weekly"` 过滤，真实任务行不含该标记 → 每次保存设置/升级都叠加任务 | 不再操作 crontab，改写固定文件 `/etc/cron.d/...`，原子替换，天然幂等 |
| 卸载只删注释行，真实任务残留 | 卸载 `rm -f` cron.d + 清 root crontab 残留 |
| `if "UPDATE" in out` 判断，`UPDATE 0` 也当成功 | 单事务 + `RETURNING`/`count(*)` 明确判断受影响行数 |
| 下载、缩略图、入库全在 root 下，失败会留下半套文件 | 文件先落盘、库写失败回滚事务并删除本次文件；成功标记最后写 |
| 并发：定时 + 开机 + 手动可能同时跑 | `flock` 互斥，后到的直接退出 |
| 配置回调依赖 `wizard_dl_dir`，可能把目录重置为默认 | 先读旧配置，只覆盖本次提交字段；非法值拒绝保存 |

## 仍然保留 root 的部分（以及为什么）

`config/privilege` 仍是 `run-as: root`。fnOS 只允许生命周期脚本（install/config/upgrade/uninstall、cmd/main）以该身份运行；它们需要写 `/etc/cron.d`、chown 用户目录，这是平台限制。这些脚本：

- 只在安装/改设置/升级/卸载时短时执行，不联网、不处理图片；
- 内容随包安装、root 所有，普通用户不可修改；
- 不做任何用户输入拼接（路径来自 `app_dir`，参数经过 case 校验）。

日常下载与图片处理已经不在 root 下；root helper 只接收「今天的那张图」，且会复核真实路径、属主、文件类型、体积与 JPEG magic。

**没有安装 sudoers 规则**：helper 只由 root 的 `run-daily.sh` 调用，普通用户没有任何提权入口。这比「NOPASSWD 调用 helper」更严格；如果以后需要手动触发，再单独设计受限规则。

## 打包格式（容易踩的坑）

飞牛的 `.fpk` 必须是 **gzip 压缩的 tar**（`1f 8b` 开头），内部 `app.tgz` 再套一层 tar.gz，`checksum` 是内层 `app.tgz` 的 MD5——与 1.0.4 / 官方 fnpack 一致。

如果打成**裸 tar**、或让 Python 的 `tarfile` 写出 `././@PaxHeader` 扩展头，应用中心会直接提示「**不是有效的 fpk 文件**」。`build_fpk.py` 已固定为：

- 外层与内层都用 `tar.gz`；
- `USTAR_FORMAT` + 固定 mtime、gzip mtime=0（同样输入产出同样字节）；
- 写入 `./`、`./config/`、`./cmd/`、`./wizard/` 目录项（与 1.0.4 的包结构一致）。

## 本地自检

```powershell
python tests\static_check.py
```

覆盖：python 语法、bash -n、路径白名单、JPEG 校验、helper 安全断言、cron 生命周期断言、打包结构与 `checksum = md5(app.tgz)`。

## 尚未在真机验证（重要）

以下三项只能上 fnOS 实机确认，静态检查不能替代：

1. `trim_sac.wallpaper` / `user_preference` 的实际列类型与约束（本期沿用 1.0.4 已验证的列集）。
2. `docker`/应用中心环境下 `su -s /bin/sh postgres -c psql` 的可用性（1.0.4 用同样方式，预期一致）。
3. fnOS 桌面是否按 `/sac/desktop/v1/bgImg/<uuid>.jpg` 与缩略图命名识别新壁纸（1.0.4 已验证同一路径规则）。

验证建议（NAS 上）：

```bash
# 1) 手动跑一次（会真实下载并设壁纸）
TRIM_PKGVAR=/vol1/@appdata/fn-bing-wallpaper-weekly \
  /bin/bash /vol1/@appcenter/fn-bing-wallpaper-weekly/bin/run-daily.sh
tail -n 50 /vol1/@appdata/fn-bing-wallpaper-weekly/cron.log

# 2) 确认只跑了一个实例、任务只有一组
crontab -l | grep -c bing          # 期望 0（旧任务已清）
cat /etc/cron.d/fn-bing-wallpaper-weekly

# 3) 确认降权
ps -o user= -p $$                  # run-daily 里下载阶段的日志会写 user=...
```

## 回滚

重新安装 1.0.4 的 fpk 即可。1.1.0 的 cron.d 文件会在 1.0.4 安装时变成孤儿（1.0.4 不认它），需要手动：

```bash
rm -f /etc/cron.d/fn-bing-wallpaper-weekly
```
