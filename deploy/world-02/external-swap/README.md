# world 外接版换版套件（公开版存根）

本目录的脚本把 world 从自带库切到外接 PostgreSQL 与对象存储，并用于之后的换版：只读预检（`h1-readonly.sh`）、
备份（`h2-backup.sh`）、清理与切换（`h6-clear-leftovers.sh`、`h6-swap.sh`）、切换后核验（`h7-verify.sh`），
配套的 SQL 指纹与 Python 辅助脚本在同一目录，套件参数见 `kit.env.example`。

`h2-backup.sh` 的整库导出由 `db_backup.sh dump` 加密，钥匙在部署目录的 `backup-keys/<备份目录名>/`，不进备份目录；解密、30 天保留期与每日备份见 `deploy/offline-release/README.md` 第 4 节。

从加密之前的部署（固定目录里的 `db_backup.sh` 是 2026-11-28 以前的）换版时，h2 经 compose 跑的还是旧的那份：这一趟的导出是明文 `.dump`，`manifest.json` 记 `"encrypted": false`、`key` 为 null，换版照常走完；新的部署文件到 h6 才装，之后的备份才加密。这份明文 30 天后由 `db_backup.sh prune --apply` 按名字里的时间删。

h6 只认 `backups/` 下最新的那一项（`daily/` 除外）：最新的那趟 h2 停下或 INCONSISTENT、没写 `manifest.json`，h6 就停，不退回去用更早的备份。挑最新那项按 `backups/` 下各项的修改时间；新鲜度看 `manifest.json` 的修改时间，导出还在不在按 `SHA256SUMS` 核。h2 和 h6 之间 `prune --apply` 删了更早某个 h2 目录里的导出，那个目录的修改时间刷新、排到最前，h6 也会停：重跑 h2 再换版。

原来的 README 是内部主机上的换版操作记录，不随公开版发布。
