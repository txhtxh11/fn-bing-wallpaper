# fn-bing-wallpaper

飞牛 fnOS 应用：**每日必应 4K 壁纸 · 7 天轮换 · 自动设为桌面壁纸**

**当前版本：1.1.0（安全重构）**

## 1.1.0 改了什么

1.0.4 是「整个 Python 以 root 运行」。1.1.0 把权限拆成两段：

- **下载 / 缩略图 / 轮换**：以普通用户（默认 UID 1000）运行，不再需要 root；
- **入库 / 设壁纸**：由受限 root helper 完成，只做这一件事。

具体修复（对照 1.0.4）：

| 1.0.4 | 1.1.0 |
|---|---|
| 下载器以 root 跑，`.part` 固定文件名，可被符号链接利用 | 降权到目标用户；`mkstemp` 随机名 + `os.replace`；helper 再以 `O_NOFOLLOW` 复核 |
| `SELECT uid ... ORDER BY uid LIMIT 1` 取最小用户 | 使用配置的 `target_uid`，并校验用户存在 |
| 保存设置/升级会不断叠加 cron 任务 | 改为固定文件 `/etc/cron.d/...`，原子替换 |
| 卸载只删注释行，真实任务残留 | 卸载删 cron.d + 清 root crontab 残留 |
| `"UPDATE" in out` 把 `UPDATE 0` 当成功 | 单事务 + `RETURNING` / `count(*)` 判断 |
| 无并发保护 | `flock` 互斥，后到的直接退出 |
| 失败会留下半套文件 | 文件先落盘，库写失败回滚事务并删除本次文件 |

## 安装

1. 下载 `fn-bing-wallpaper-weekly-1.1.0.fpk`
2. 飞牛 OS → 应用中心 → **手动安装** → 选择该文件
3. 向导填写：壁纸保存目录、壁纸所属用户 UID（默认 `1000`）、是否开机补刷
4. 安装完成后自动执行一次

> 目标 UID 必须是 fnOS 里已存在的用户（`id -u 用户名` 可查）。不存在会中止安装，不会悄悄用 root 顶替。

## 从 1.0.4 升级

直接覆盖安装 1.1.0 即可：

- 保留原下载目录、已下载图片、`cron.log`、`last_set.txt` 和已入库的壁纸记录；
- 自动清掉 1.0.4 写在 root crontab 里的旧任务；
- 重建唯一一组 `/etc/cron.d/fn-bing-wallpaper-weekly` 任务。

卸载不会删除你下载的壁纸和已入库记录。

## 兼容性

- 平台：x86
- 飞牛 OS >= 1.1.8
- 依赖：`python3`、`ffmpeg`（缺失时缩略图回退为原图）、`postgresql-client`

## 工作原理

```
/etc/cron.d/fn-bing-wallpaper-weekly   （00:05 / 开机 +60s）
        └─ run-daily.sh（root，flock）
             ├─ runuser -u <uid> ─ bing_wallpaper.py
             │    下载必应 4K、生成 480 宽缩略图、保留最近 7 张
             └─ wallpaper_helper.py（root）
                  复核图片 → 复制到 /usr/trim/var/trim_sac/wallpaper/<uid>/
                  → 单事务写 trim_sac.wallpaper 并设 user_preference
```

没有常驻进程、没有监听端口、没有 sudoers 规则。

## 安全说明

- `config/privilege` 仍是 `run-as: root`：fnOS 的生命周期脚本（安装/设置/升级/卸载）需要写 `/etc/cron.d` 和 chown 目录，这是平台限制；这些脚本短时执行、不联网、随包安装且 root 所有，普通用户不可修改。
- 日常下载与图片处理**不在 root 下**；helper 会复核源文件的真实路径（必须在下载目录内）、`O_NOFOLLOW`、普通文件、属主、体积上限、JPEG magic。
- 数据库写入走单个 psql 事务（`ON_ERROR_STOP`，值全部走 psql 变量，不拼 SQL 字面量）。
- 普通用户没有任何提权入口：helper 只由 root 的 `run-daily.sh` 调用，子命令只有 `apply` / `check`。

## 日志

- 运行：`/vol1/@appdata/fn-bing-wallpaper-weekly/cron.log`
- 入库 helper：同目录 `helper.log`
- 安装/设置：同目录 `install.log`

## 源码与自检

源码在 [`src/`](src/)，含打包脚本与自检：

```bash
python src/tests/static_check.py    # python 语法 / bash -n / 安全断言 / 打包校验
python src/build_fpk.py             # 生成 dist/fn-bing-wallpaper-weekly-1.1.0.fpk
```

架构细节见 [`src/README.md`](src/README.md)。

## 真机验证

- **2026-12-03**：在 82（fnOS，x86）通过应用中心「手动安装」装上 1.1.0，安装成功、应用正常运行（用户确认）。
- 安装包为 gzip tar（`1f 8b`），`checksum` = 内层 `app.tgz` 的 MD5；本地构建与 GitHub 上的文件字节一致。

复核命令（NAS 上）：

```bash
tail -n 50 /vol1/@appdata/fn-bing-wallpaper-weekly/cron.log   # 应看到 user=... 与“完成：wallpaper id=...”
crontab -l | grep -c bing                                     # 期望 0（旧任务已清）
cat /etc/cron.d/fn-bing-wallpaper-weekly
```

## 其他

- 作者: [TXH](https://github.com/txhtxh11)
- 博客: <https://txhtxh11.github.io>

## 许可证

本项目采用 MIT 许可证，详见 [LICENSE](LICENSE)。
