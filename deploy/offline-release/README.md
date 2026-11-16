# Offline deployment

2026-11-12 起每个架构包只含两个 Linux 镜像：Runtime API（`tkos/world-ontology-runtime`，带备份用的 PG 17 客户端）与 Runtime Worker（`tkos/world-ontology-worker`），以及外接版部署文件（ADR-0019）。PostgreSQL、MinIO、MinIO Client 镜像不再随包：库和对象存储由使用方提供。Clark、Nginx、模型服务、凭据、数据库备份和业务数据不在包内。

2026-11-17 起 API 镜像在包里还有一个名字 `tkos/world-ontology-mcp:<版本>-<架构>`（同一个镜像 id，不是第三个镜像），只有 world-mcp 用，`docker ps` 分得出两个容器。`.env` 样例里是 `WORLD_MCP_IMAGE`；删掉这一行，world-mcp 就用 `RUNTIME_API_IMAGE`。

v0.10.0 及以前的包带五个镜像、用自带库的 `compose.yaml` 和 `start-offline.sh`；那两个文件留在仓库里给旧实例和验收用，不再进包。

## 0. 使用方要先准备好

- PostgreSQL 17，装好 pgvector（≥ 0.7）；一个库，三个身份：应用、迁移（库属主）、备份（`BYPASSRLS`、`pg_read_all_data`、默认只读）。三个身份的期望值写进 `.env` 的 `POSTGRES_EXPECTED_*`。
- S3 兼容的对象存储：证据桶开版本化与对象锁，设默认保留（GOVERNANCE）；应用账号与可选的只读备份账号。
- 放部署文件的固定目录，目录名就是 compose 项目名。

## 1. 校验并加载

选择与目标机器一致的 `linux-amd64` 或 `linux-arm64` 包。先校验下载目录中的 `SHA256SUMS`，再执行：

```bash
tar -xzf tkos-ontology-runtime-<版本>-linux-ARCH.tar.gz
cd tkos-ontology-runtime-<版本>-linux-ARCH
python3 deploy/offline-release/verify_bundle.py . --load
```

校验器拒绝缺少组件、额外镜像、架构不符、内部哈希不符或危险归档路径，并核外接版 compose 恰好引用包里的名字（两个镜像的标签，加 API 镜像给 world-mcp 的那个名字）。`--load` 只写入本机镜像库，不启动服务。

## 2. 摆固定目录

```bash
D=/srv/<固定目录>          # 目录名就是项目名
mkdir -p $D && cd deploy/offline-release
cp compose.external.yaml $D/compose.yaml
cp db_admin.py db_backup.sh fill_env_passwords.py start-external.sh $D/
cp external.env.example $D/.env && chmod 600 $D/.env
mkdir -m 700 $D/secrets $D/backups
```

- `.env`：替换全部 `CHANGE_ME`，`COMPOSE_PROJECT_NAME` 写目录名。三个数据库密码放 `secrets/postgres-{app,migration,backup}.password`（400，部署用户），再用 `python3 $D/fill_env_passwords.py $D` 填进连接串，不要手打进命令行。密码只用字母和数字。
- 对象存储应用凭据：`secrets/object-store-access-key`、`secrets/object-store-secret-key`，属主 10001、属组 0、权限 440（API 与 Worker 以 uid 10001 运行）。可选的桶只读备份账号放 `object-store-backup-access-key`、`-secret-key`。
- 库或对象存储走内部 CA 时，`.env` 的 `POSTGRES_CA_FILE`、`OBJECT_STORE_CA_FILE` 写 CA 的主机路径（644）。
- `compose.yaml` 只把 Runtime 端口绑定到 `127.0.0.1`；公网 TLS、域名和反向代理由宿主机 Nginx 管理。

## 3. 首次启动

```bash
$D/start-external.sh $D
```

脚本按顺序做 预检（三个身份、证据桶）→ 迁移（迁移身份）→ 授权 → 核对 → 起 API、Worker → 本机探活，任何一步不对就停。它不起任何数据服务。库里已有数据时不要用它换版：换版先整库导出（`db-backup`，用 API 镜像里的 PG 17 客户端）、核前后快照，做法见 `deploy/world-02/external-swap/`。

本包不会创建企业正式 scope、人员身份、角色分配或 Method Profile 激活记录。启动健康只证明进程就绪；业务使用前，仍需通过控制 CLI 导入经确认的身份与授权，并在目标环境完成备份恢复、业务回归及 Nginx 切换验收。
