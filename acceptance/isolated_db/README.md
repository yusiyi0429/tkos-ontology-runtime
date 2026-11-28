# 隔离验收库建库工具

各验收目录新建隔离库的统一入口。它不属于任何一个协议家族：Method、A2、A3 等家族的验收目录退役时，这里不跟着移走。

## 前提

- 隔离验收栈正在运行：`python3 acceptance/runtime/infra.py status`（项目 `tkos-ontology-runtime-acceptance`）。本工具不启动、停止或重建容器。
- 工具要求当前 Docker 上下文连的是本机守护进程（端点是 `unix://` socket：Docker Desktop 的 `desktop-linux`、CI runner 的 `default`），其他上下文（包括设了 `DOCKER_HOST=tcp://…`）以 `unexpected Docker context` 拒绝。
- 基础 env 为仅本人可读的 `.runtime-acceptance/env.json`（infra 自身状态文件）：应用与迁移角色分离，owner 端点必须就是上述栈 PostgreSQL 当前发布的回环端口。不要打印 env、DSN 或令牌，也不要提交 `.runtime-acceptance/`。
- 只接受 `infra.py` 起的隔离验收栈，不连 54350/54351 的 Clark 联动栈。

## 用法

```sh
STAMP=$(date +%Y%m%d-%H%M%S)
.venv/bin/python -m acceptance.isolated_db.database create \
  --env-file .runtime-acceptance/env.json \
  --private .runtime-acceptance/isolated-db-$STAMP \
  --output artifacts/runtime-acceptance/isolated-db-$STAMP
.venv/bin/python -m acceptance.isolated_db.database upgrade \
  --env-file .runtime-acceptance/isolated-db-$STAMP/env.json \
  --source src \
  --output artifacts/runtime-acceptance/isolated-db-$STAMP-upgrade
```

`create` 在隔离容器内新建 `tkos_a1_method_*` 库，从接受基线 `083a3b3`（历史改写前记作 `1b8cec9`）迁移到 0020（重复迁移为空），私有 env 写入 `--private` 目录（0600）。`upgrade` 必须恰好应用给定源码中 0020 之后的全部迁移，重复迁移为空，再按发布规则（`deploy/offline-release/db_admin.py`）授予应用角色运行时表权限，并以应用角色核对。两者都不打印凭据，不改动已有数据库；失败时保留新建的库与私有 env 供核查。

库名前缀 `tkos_a1_method_` 是历史沿用的，库里没有 Method 专属内容；各验收脚本用 `DATABASE` 这个正则认库，改名会让它们认不出旧库。

## 同模块里的共用件

- `grants(env)`：把应用角色的表权限设成发布规则给出的权限，再以应用角色核对。
- `socket_sql(container, database, statement)`：经容器本地 socket 做管理员 SQL。
- `release_rules()`、`PRIVILEGE_VERBS`：发布规则的加载与权限动词，验收矩阵逐表核对授权时用。
- `same_instance(env)`、`DATABASE`、`CONTAINER`、`BASE_COMMIT`：核对 env 指向隔离栈，以及接受基线。
