# world 外接版换版套件（公开版存根）

本目录的脚本把 world 从自带库切到外接 PostgreSQL 与对象存储，并用于之后的换版：只读预检（`h1-readonly.sh`）、
备份（`h2-backup.sh`）、清理与切换（`h6-clear-leftovers.sh`、`h6-swap.sh`）、切换后核验（`h7-verify.sh`），
配套的 SQL 指纹与 Python 辅助脚本在同一目录，套件参数见 `kit.env.example`。

原来的 README 是内部主机上的换版操作记录，不随公开版发布。
