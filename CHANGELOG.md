# Changelog

## 1.1.0 — 安全重构

### 权限

- 下载、缩略图生成、轮换全部改由普通用户（默认 UID 1000）执行。
- 新增受限 root helper：只做「校验今日图片 → 复制进壁纸库 → 单事务写库并设壁纸」。
- 不安装 sudoers 规则；普通用户没有任何提权入口。
- `target_uid` 必须存在，否则安装中止 / 任务跳过，不再退化为 root。

### 安全

- 下载临时文件改为 `mkstemp` 随机名，`os.replace` 原子替换，不再使用可预测的 `.part`。
- helper 复核源文件：realpath 必须在下载目录内、`O_NOFOLLOW`、普通文件、属主 = 目标 UID、体积上限、JPEG magic。
- 目标文件 `O_EXCL|O_NOFOLLOW` 创建，`fsync` 后落盘。
- 下载目录拒绝系统路径（`/etc`、`/usr`、`/var`、`/tmp` 等）与 `..`。

### 数据

- 单 psql 事务：`INSERT wallpaper`（或复用今日记录）+ `UPDATE/INSERT user_preference`，`ON_ERROR_STOP`。
- 用 `RETURNING` 与 `count(*)` 判断受影响行数，不再用 `"UPDATE" in out` 这种子串判断。
- 库写失败回滚事务并删除本次新建的图片/缩略图；成功标记最后写。
- 固定使用配置的 `target_uid`，不再 `SELECT uid FROM users ORDER BY uid LIMIT 1`。

### 调度

- 调度从 root crontab 迁移到 `/etc/cron.d/fn-bing-wallpaper-weekly` 单文件，原子替换。
- 修 1.0.4 `config_callback` / `upgrade_callback` 因标记行不匹配导致的 cron 重复叠加。
- 修卸载只删注释行、任务残留的问题。
- `flock` 互斥：定时、开机补刷、手动触发同时到来时只跑一个。

### 配置

- `app.conf` 增加 `app_dir`、`target_uid`，并保持 root 所有、普通用户只读。
- 设置页只覆盖本次提交字段，非法值拒绝保存，不再把目录静默重置为默认。
- 向导新增「壁纸所属用户 UID」（默认 1000），去掉 1.0.4 自动取最小 UID 的行为。

### 兼容

- 保留 appname `fn-bing-wallpaper-weekly`，可直接覆盖升级 1.0.4。
- 升级保留下载目录、已下载图片、`cron.log`、`last_set.txt` 与已入库记录。
- `.fpk` 按 fnOS 要求打成 gzip 压缩的 tar（`1f 8b`），内部 `app.tgz` 同为 tar.gz，`checksum` = 内层 `app.tgz` 的 MD5；不再使用裸 tar 或带 `@PaxHeader` 的包。

### 验证

- 2026-12-03：82（fnOS，x86）应用中心手动安装 1.1.0 成功并正常运行（用户确认）。
