# world：tkos.world 实例

2026-11-11 起外接库（ADR-0019）：app-host-1 上 `tkos-prod-world-ontology` 项目只跑 `runtime-api`、`runtime-worker`、`world-mcp` 三个应用容器，库在 app-host-4、证据在 app-host-3，换版按 `external-swap/README.md`。本段以下是自带库时期 11/04 的状态，留作记录：2026-11-04 12:46 起主机跑 main `2195811` 的内部构建 `world-02-2195811-amd64`（不打 tag、不发版，包版本号仍是 0.10.0）：API、Worker、world-mcp 三个容器用同一份镜像，迁移头 `0060`（54 个），97 张表、67 张 FORCE RLS（11/04 换版核对的实测）。常驻五个容器：`runtime-api`（127.0.0.1:8050）、`runtime-worker`、`world-mcp`（127.0.0.1:8051）、`postgres`、`minio`；compose 的工作目录是 `releases/world-02-2195811`，`.env` 的五个镜像标签与 tkos-secrets 的 `compose.env` 逐字节一致。此前依次是：10/29 晚起 v0.10.0；11/01 23:59 起 API 与 world-mcp 换成 `f142f48` 内部构建（Worker 仍是 v0.10.0）；10/28 先后 v0.9.1、v0.9.2；10/27 晚 v0.9.0；10/27 下午 v0.8.4（带迁移 0042、0043；10/21 晚起是 v0.8.3，当天先后换过 v0.8.0、v0.8.2；10/20 起是 v0.7.1，10/15 起是 v0.7.0）。五个 scope 都已原地升级到 tkos.world/0.3（见文末记录，做法见第 17 节）。供给、加域、冒烟、示例与播种的脚本跟随 scope 的契约版本（#178）：升级过的 scope 加域装 0.3 的策略，冒烟与示例按 0.3 走；新建 scope 默认仍按 0.2，加 `CONTRACT_VERSION=tkos.world/0.3` 直接按 0.3 供给。主机 `$SRC` 是 `releases/world-02-2195811`，里面的脚本就是 2195811 源码里的那一份。

实例叫 world，原代号 world-02；部署目录、compose 项目、数据卷、主机目录与 tkos-secrets 里的目录都沿用原代号，不改。对外地址是 `https://world.example.com`（2026-10-19 起，不带版本号；文档与说明只写这个）。原地址 `https://world-02.example.com` 指向同一套服务、永久保留，只为兼容已经配了它的客户端，两者互不跳转（第 6.5 节）。

在火山主机 `prod-host`（203.0.113.10，x86_64，Ubuntu 22.04，部署用户 deploy）上，与 world-lab（0.1 联调，8040）并排再起一套独立的 compose 项目，对外走宿主机 Nginx。它有自己的 PostgreSQL 与 MinIO 卷。2026-09-28 为 `world/0.2` 分支建，0.2 锁版前迁移 0039 会重写（ADR-0009），那时换版本即重建（第 9.5 节）；9/30 起跑发布版，之后换版本都是原地换镜像，10/15 五个 scope 原地升到 0.3（文末记录、第 17 节）。现在上面有正在用的数据，第 9、9.5 节的清空重建只留作当时的记录。

复用 `deploy/offline-release/` 的 compose，只换 env、端口、项目名与镜像：11/11 外接库起是 `compose.external.yaml`（固定目录里叫 `compose.yaml`），之前是自带库的 `compose.yaml` 与 `start-offline.sh`。主机不通 GitHub 与 Docker Hub（PyPI、daocloud 通），镜像在本机构建后传过去。从第一个 `tkos/world-ontology-*` 版本起（做法 11/12 合进 main）只用自建的两个：`tkos/world-ontology-runtime`（API、world-mcp 和 migrate、db-backup 等一次性服务共用，自带 PG 17 客户端 `pg_dump`、`pg_restore`、`psql`）与 `tkos/world-ontology-worker`，`.env` 按 digest 引用（见「镜像标签与回滚镜像」）；离线包也只带这两个镜像，不再用 PostgreSQL、MinIO、MinIO 客户端这三个基础镜像。线上 20261111.2 还是旧名 `tkos/ontology-runtime`、`tkos/ontology-worker`，它的部署文件里 db-backup 用 `tkos/offline-postgres-pgvector:v0.10.0-amd64` 当客户端：换到新版之前的 h1、h2 靠它，回滚到 20261111.2 也要它。自带库时期用的三个基础镜像是主机上的 `tkos/offline-postgres-pgvector|offline-minio|offline-minio-mc`（10/29 起是 `v0.10.0-amd64`，之前是 `v0.5.0-amd64`）。

下文 `R=<发布号>`（构建日期加当日序号，如 `R=20261110.1`，见「镜像标签与回滚镜像」一节）、`C=<短提交>`（本机 `C=$(git rev-parse --short=7 origin/main)`，只用于示例文档里标注出处，不进镜像标签）、`APP=/srv/app/apps/tkos-world-02`、`SRC=$APP/releases/world-02-$R`（源码）、`LAB=$APP/world-02`（env 与输出）、`B=world-02-$R-amd64`（构建产物目录名）。

本目录的文件：`build_images.py`（本机构建两个镜像并打包）、`world-02.env.example`（env 模板）、`spec.example.json`（冒烟 scope 的域、主体与角色）、`spec.eo.example.json`（实验 scope 的名单，第 11 节）、`provision.py`（建 scope、域、主体、角色并生成 0.2 或 0.3 的策略文件）、`provision-and-install.sh`（第 4–5 步整段，每个 scope 跑一遍，可重跑）、`smoke.py`（第 7 步：实验 scope 只探活，冒烟 scope 跑整条链，可重跑）、`examples.py`（第 7.5 节：在冒烟 scope 上实跑、生成给天枢的请求与返回示例）、`seed-eo-2026-10.json` 与 `seed_eo.py`（第 11 节：实验 scope 的 E&O 十月起点，按人分段播种）、`add_principals.py`、`add-principals.sh` 与 `principals-add.example.json`（第 12 节：给已在运行的 scope 加主体）、`add_domains.py`、`add-domains.sh` 与 `domains-add.example.json`（第 13 节：给已在运行的 scope 加域）、`change_roles.py`、`change-roles.sh` 与 `roles-change.example.json`（第 14 节：调整已有主体的角色）、`nginx/world-02.conf`。

## 与 world-lab 的隔离

| | world-lab（0.1） | world（原代号 world-02，10/15 起各 scope 跑 0.3） |
|-|-|-|
| 域名 → 端口 | `world-lab.example.com` → 127.0.0.1:8040 | `world.example.com`、`world-02.example.com` → 127.0.0.1:8050 |
| compose 项目（容器与卷的前缀） | `tkos-world-lab` | `tkos-world-02` |
| 应用目录 | `/srv/app/apps/tkos-world-lab` | `/srv/app/apps/tkos-world-02` |
| 源码与 MinIO 应用密钥（`private/`） | `releases/v0.5.0/deploy/offline-release/private` | `releases/world-02-<R>/deploy/offline-release/private`（11/04 前的目录用短提交号，如 `world-02-2195811`） |
| 自建镜像 | `v0.5.0-amd64` | `world-02-<R>-amd64`（11/04 前是 `world-02-<短提交>-amd64`） |
| 库、角色、桶 | `tkos_worldlab*`、`tkos-worldlab-*` | `tkos_world02*`、`tkos-world02-*` |
| Nginx | `sites-available/world-lab.conf` | `sites-available/world-02.conf` |

三个基础镜像只读，不要删：world-lab 起库和对象存储要用；world 11/11 外接后不再起这两样，但线上 20261111.2 的 db-backup 现在就用 pg 那个，换到新版之前的 h1、h2 和回滚到 20261111.2 都靠它（见下一节的表）。所有 compose 命令都带 `--env-file $LAB/.env`：项目名从它来，漏了它 compose 会落到默认项目 `tkos-ontology-runtime`，`down -v` 之类的命令就会打到别处。

## 镜像标签与回滚镜像

**命名（11/12 起，本人定）**：自建的两个镜像是 `tkos/world-ontology-runtime`、`tkos/world-ontology-worker`。标签 11/16 起是 `v<版本>-<架构>`（版本取提交里 `pyproject.toml` 的 `version`），如 `tkos/world-ontology-runtime:v0.13.0-amd64`，不带发布号；11/12–11/16 的构建标签是 `<发布号>-<架构>`，如 `20261116.1-amd64`。包是 `world-ontology-<R>-src.tar.gz`、`world-ontology-<R>-amd64-images.tar.gz`，本机构建目录 `world-ontology-<R>-amd64/`，主机发布目录 `/srv/app/apps/tkos-prod-world-ontology/releases/<R>/`。生产 `.env` 按 digest 引用：11/16 起（本人定，`docker ps` 要看得出名字和版本号）写成 `tkos/world-ontology-runtime:v<版本>-amd64@sha256:<镜像 id>`，h6 加载后按镜像 id 打上 `v<版本>-amd64` 标签；之前是 `tkos/world-ontology-runtime@sha256:<镜像 id>`（构建清单的 `images.*.reference`）。`build_images.py` 拒绝标签里出现 `world-02`、旧仓库名或提交的短 SHA；换版按 `external-swap/README.md` 的「镜像命名」。

**world-mcp 的名字（11/17 起，本人 11/16 定：`docker ps` 要分得出 runtime-api 和 world-mcp）**：不重出镜像、不拆镜像。`build_images.py` 在 API 镜像上多打一个 `tkos/world-ontology-mcp:v<版本>-<架构>`，构建清单多一项 `images.mcp`（`id` 与 `images.runtime` 相同），`docker save` 带上它。生产 `.env` 多一行 `WORLD_MCP_IMAGE=tkos/world-ontology-mcp:v<版本>-amd64@sha256:<API 镜像 id>`，只有 world-mcp 用；runtime-api 和 migrate、db-backup、control 等一次性服务照旧用 `tkos/world-ontology-runtime`。compose 写 `${WORLD_MCP_IMAGE:-${RUNTIME_API_IMAGE}}`，`.env` 没有这一行（回退拷回的旧 `.env`）就用 API 那一行。

**11/04–11/11 的命名**：两个镜像标签是 `tkos/ontology-runtime:world-02-<发布号>-<架构>`（worker 同），如 `world-02-20261110.1-amd64`；线上 20261111.2 仍是这个名字，它和以前的都是回滚引用，保留原名，不改不删。下面第 1、2、9.5 节等自带库时期的步骤按这套旧名写，外接后的换版不再照它们做。

- 标签里不放 Git 提交号，短提交做后缀也不行。完整提交号只写在镜像的 OCI 标签 `org.opencontainers.image.revision` 和 `build-manifest.json` 里，后者同时记发布号、镜像 ID 和架构。
- 同一个发布号只构建一次：`build_images.py` 遇到已存在的输出目录就拒绝，当天第二次构建用下一个序号。镜像标签不重新指向：本机已有同名的 `v<版本>-<架构>` 标签也拒绝（A18 每次换版都换版本号；三个名字都查，含 `tkos/world-ontology-mcp`）。同版本的 GitHub Release 离线包（`prepare_images.py`）也打这几个标签，两边是两次构建、镜像 id 不同；同一台机器上先构建了离线包的话，确认它已打包、不再要之后先 `docker rmi` 这三个标签。「一个版本只有一份镜像」还没做。
- 源码目录、构建产物目录跟着用发布号：11/04–11/11 是 `releases/world-02-<R>`、`world-02-<R>-amd64/`，11/12 起见上面。
- 11/04 以前的标签和目录用短提交号（如 `world-02-2195811-amd64`、`world-02-f142f48-amd64`）。它们是回滚要用的引用，保留原名，不改不删。

**回滚要用的镜像**：清理主机镜像之前，先对照这张表和 `$LAB/.env`，表里的不删。每次换版当天更新这张表，并在下面的换版记录里写一句。

| 用途 | 镜像标签 | 镜像 ID | 完整提交号 | 包版本 | 来源 |
| --- | --- | --- | --- | --- | --- |
| 现行：API、world-mcp、migrate、db-admin | `tkos/ontology-runtime:world-02-2195811-amd64` | `sha256:43a4c1c3e5144e30fc54691494f752300b52551aeeddbdaf7396460c63771a32` | `2195811db8b6db728ec42349f7892f2ec8969fa0` | 0.10.0 | 构建清单；主机实测一致 |
| 现行：Worker | `tkos/ontology-worker:world-02-2195811-amd64` | `sha256:ac8a7bff01faa851acd31e45b9d1b60df983632815d70c061590117851748d20` | 同上 | 0.10.0 | 构建清单；主机实测一致 |
| 回滚：API、world-mcp（11/01 用 override 换上的那份） | `tkos/ontology-runtime:world-02-f142f48-amd64` | `sha256:48675eb1eb7e70f61320afc56301029bce269c1939a91cfa36f3734be059326f` | `f142f487c7b01cf80f12eb42772667e58964becf` | 0.10.0 | 主机实测 |
| 回滚：Worker | `tkos/ontology-worker:v0.10.0-amd64` | `sha256:5fd89430cdb24962c8ca77be92b940465f49a7ab626a759b904107ea94856cf2` | `ca15ba5447597c9c5588743bbba493f70732125e`（v0.10.0 的发布附件由这个提交构建，见 `docs/releases/v0.10.0.md`；`v0.10.0` 标签本身指向 f356f7e） | 0.10.0 | 主机实测 |
| 现行与回滚：20261111.2 及以前部署文件里 db-backup 的 PG 17 客户端（第一个 `tkos/world-ontology-*` 版本起用 API 镜像自带的，不再要它） | `tkos/offline-postgres-pgvector:v0.10.0-amd64` | `sha256:f193b9c848deb27b0e892f85ed07b53fd83ccb1feb634ba415b1cdc44411bedc` | — | — | v0.10.0 离线包的 `images.json`；11/04 主机实测一致；11/12 10:26 在 app-host-1 上被清理删掉，开发主体 11/12 说已放回（本表没核；现行 compose 要它而它不在时 h1 报停） |
| 自带库时期的 MinIO（world 11/11 外接后不用） | `tkos/offline-minio:v0.10.0-amd64` | `sha256:3f97c5651cb6662b880c787a232b6b34fec8d8922e08d6617b25d241a21164bb` | — | — | v0.10.0 离线包的 `images.json`；11/04 主机实测一致 |
| 自带库时期的 MinIO 客户端（同上） | `tkos/offline-minio-mc:v0.10.0-amd64` | `sha256:2582c2f48b1e31545143ba5285c67d7b38c8b8f6912142d0630686dc7aaac28b` | — | — | 同上 |

2026-11-04 20:11（UTC+8）在主机上用只读的 `docker image inspect` 逐个核过：七个镜像都在，ID 与表里一致；`.env` 指向的五个镜像、运行中五个容器用的镜像都在表里。以后换版或清理后，用同样的命令重核，再改这张表。

## 0. 前提

- DNS：`world-02`、`world` 两条 A 记录都指向 203.0.113.10（都已生效），第 6 步、第 6.5 节要用。
- 端口：8050（主机已用 22、80、443、1933、3120、3121、5435、8040、8080、8081）。
- 构建提交必须含本目录（合入 #58 之后的 `world/0.2`）：主机上的脚本来自源码包，`build_images.py` 对不含本目录的提交会警告（`deploy_scripts_included: false`）。

## 1. 本机构建并传包

```bash
git fetch origin
python3 deploy/world-02/build_images.py --commit origin/main --release $R --arch amd64 --output-dir ~/tkos-world-02-build \
  [--wheel-cache <已有的 amd64 wheelhouse 目录>]
```

脚本用 `git archive` 取提交源码（不看工作区），按提交里的 `requirements.lock` 取第三方 wheel（`--wheel-cache` 里架构与哈希对得上的直接复用，缺的在 Docker 里用 pip 下载，与发布工具同一个镜像与平台标签）、从提交源码构建项目 wheel，再按提交里的 Dockerfile 构建两个镜像（11/16 起是 `tkos/world-ontology-{runtime,worker}:v<版本>-amd64`，11/12–11/16 是 `:<R>-amd64`；OCI 版本标签是包版本，修订标签是完整提交号，`TKOS_WORLD_BUILD` 是发布号）。构建后在镜像里核对 `/opt/tkos/docs` 下 0.2 的 profile、契约、登记与支持登记和提交源码逐字节一致、协议支持集合含 `tkos.world/0.2`。产物在 `~/tkos-world-02-build/world-ontology-$R-amd64/`：`world-ontology-$R-src.tar.gz`、`world-ontology-$R-amd64-images.tar.gz`、`build-manifest.json`（`images.*.reference` 就是 `.env` 要写的 `<仓库>:v<版本>-amd64@<镜像 id>`）、`SHA256SUMS`（11/11 及以前是 `$B/` 下的 `world-02-$R-src.tar.gz`、`$B-images.tar.gz`）。输出目录已存在就拒绝。外接后传到主机的 `releases/$R/build`，按 `external-swap/README.md` 换版。

```bash
# 11/12 起的构建，传到外接后的固定目录（下文第 2 节起是自带库时期的步骤，用的还是旧的 $APP、$B）
N=world-ontology-$R-amd64 P=/srv/app/apps/tkos-prod-world-ontology
(cd ~/tkos-world-02-build/$N && shasum -a 256 -c SHA256SUMS)
ssh prod-host "mkdir -p $P/releases/$R/build"
rsync -a --partial --timeout=60 ~/tkos-world-02-build/$N/ prod-host:$P/releases/$R/build/      # 断了重跑即续传
```

## 2. 主机上加载与配置

```bash
cd $LAB/$B && sha256sum -c SHA256SUMS
gunzip -c $B-images.tar.gz | docker load
docker images | grep -E "world-02-$R-amd64|offline-.*v0.5.0-amd64"     # 两个自建、三个基础
mkdir -p $SRC && tar -xzf world-02-$R-src.tar.gz -C $SRC
test -f $SRC/deploy/world-02/provision-and-install.sh

cp $SRC/deploy/world-02/world-02.env.example $LAB/.env && chmod 600 $LAB/.env
sed -i "s/__RELEASE__/$R/g" $LAB/.env
python3 - $LAB/.env <<'PY'
import re, secrets, sys, pathlib
p = pathlib.Path(sys.argv[1]); s = p.read_text()
s = s.replace("CHANGE_ME_MINIO_ROOT_USER", secrets.token_hex(8))
p.write_text(re.sub(r"CHANGE_ME[A-Z_]*", lambda m: secrets.token_hex(24), s))
PY
grep -cE 'CHANGE_ME|__[A-Z_]+__' $LAB/.env          # 应为 0
cd $SRC/deploy/offline-release && mkdir -m 700 -p private
openssl rand -hex 16 > private/minio-app-access-key
openssl rand -hex 32 > private/minio-app-secret-key
sudo chown 10001:0 private/minio-app-* && sudo chmod 440 private/minio-app-*
cp $SRC/deploy/world-02/spec.eo.example.json $LAB/spec.json && chmod 600 $LAB/spec.json   # 实验 scope 的名单（第 11 节），三个人的 display_name 在这里改成真名
python3 -c 'import json,sys; s=json.load(open(sys.argv[1])); s["tenant_id"]+="-smoke"; s["notes"]="world-02 冒烟 scope：只给 smoke.py 建对象，可随时清空重建"; json.dump(s,open(sys.argv[2],"w"),ensure_ascii=False,indent=1)' $SRC/deploy/world-02/spec.example.json $LAB/spec-smoke.json
```

MinIO 应用密钥文件必须是属主 10001、属组 0、权限 440：`minio-init` 以 root 运行但 `cap_drop: [ALL]`，只能按普通的 uid 0 / gid 0 判权限，API 与 Worker 以 uid 10001 运行；停在部署用户的 600 会让 `minio-init` 读不到（world-lab 2026-09-28 主机实测）。之后部署用户读这两个文件要 `sudo cat`。

一个实例供给两个 scope：**实验 scope**（`spec.json` → `out/`，tenant `example-world`）给天枢与 E&O 用，冒烟一个对象都不在里面建；**冒烟 scope**（`spec-smoke.json` → `out-smoke/`，tenant `example-world-smoke`，域与主体按 `spec.example.json`）只给 `smoke.py` 建对象。两个 scope 的身份、凭证、对象互不可见（scope 外 404）。

`tenant_id` 是可改名的内部标识：治理路径、凭证、登录和历史记录都按 `scope_id` 认 scope；运行任务与回执的效果按 `(tenant_id, company_id)` 副本配对，改名命令在有未结束任务或带效果回执时拒绝。生产的五个 scope 建时叫 `example-world-02`、`-smoke`、`-test`、`-demo`、`-group`，A27 起改为 `example-world` 加同样的后缀（`tkos-governed-control rename-tenant`，scope_id 不变，审计 `scope_tenant_renamed` 记旧名）；上线前的历史记录照旧写旧名。冒烟只认 `-smoke` 结尾的 scope，改名命令守着这一条。

spec 的键就是凭证文件名。实验 scope 的名单见第 11 节。冒烟 scope 按 `spec.example.json`，完整冒烟按它的键写（改键就改 `smoke.py` 的 `KEYS`）：公司域 `company`、责任单元 `eo`（E&O）与 `agents`（Agents）；人 `ceo`、`eo-dri`、`agents-dri`、`eo-owner`（E&O 的 Mission Owner，兼 IC）、`eo-ic`、`agents-ic`；Agent `tianshu`（天枢服务主体，在三个域都持 AGENT，用于代记与每周快照）、`eo-coagent`（E&O 的 Co-Agent）、`exec-agent`（执行 Agent，在 E&O 持 AGENT）。CEO 在三个域都持 CEO（确认单元里的周期目标、在单元域建责任单元要用）。

## 3. 启动

```bash
cd $SRC/deploy/offline-release && ./start-offline.sh $LAB/.env
```

依次起 PostgreSQL 与 MinIO、建桶与应用账号、建 owner 与 app 双角色、迁移到 0039、收紧授权、起 API 与 Worker，最后请求 `127.0.0.1:8050/v1/health`。重复执行幂等。

## 4–5. 供给、装 tkos.world、签发凭证（先实验 scope，再冒烟 scope）

```bash
mkdir -p $LAB/out $LAB/out-smoke && sudo chown 10001 $LAB/out $LAB/out-smoke   # 一次性容器以 uid 10001 运行，要能写
SRC=$SRC LAB=$LAB bash $SRC/deploy/world-02/provision-and-install.sh                                        # 实验：spec.json -> out/
SRC=$SRC LAB=$LAB SPEC=$LAB/spec-smoke.json OUT=$LAB/out-smoke bash $SRC/deploy/world-02/provision-and-install.sh   # 冒烟
sudo chown -R "$USER:$USER" $LAB/out $LAB/out-smoke   # 收回给部署用户；以后要重跑本步，先再 chown 给 10001
ls -l $LAB/out $LAB/out-smoke
```

脚本一次供给一个 scope：`SPEC` 默认 `$LAB/spec.json`、`OUT` 默认 `$LAB/out`，两遍各自按下面的幂等规则跑，下文的 `out/` 对冒烟那一遍就是 `out-smoke/`。`CONTRACT_VERSION` 是 scope 的默认契约：不给就是 `tkos.world/0.2`（命令与以前相同）；给 `CONTRACT_VERSION=tkos.world/0.3` 就直接按 0.3 供给，装的材料与原地升级（第 17 节）装的一致（契约 0.3 第 1.1 节）。

1. `provision.py`（在 `migrate` 服务的容器里跑，`DATABASE_URL` 是 owner 连接串，`--contract-version` 取上面的版本）先校验 spec，再在一个事务里建 scope、域、主体与角色指派，并写 `out/ids.json`（scope、域、主体 id 与角色，`contract_version` 记供给时的版本；角色可以带到期时间，见第 14.5 节）、`out/scope-policy.json`（默认协议 `tkos.world`、默认契约即这个版本、钉同版本的 profile）、每个域一份 `out/activation-<域id>.json`。0.2 的激活策略与 0.2 验收（`acceptance/world_v02/fixture.py`）同一规则：只开支持登记里已实现的动作，门动作按登记的门表（周期目标的承诺 DOMAIN_DRI、确认 CEO，Mission 的承诺 OWNER、确认 DOMAIN_DRI，长期目标确认与关注标记 CEO），其余对全部 world 角色开放，谁能做什么由服务代码的责任人规则拦下。0.3 的就是升级命令给各域装的那一版（`world_v03_upgrade.activation_policy`：同一规则按 0.3 的支持登记与登记，没有验收通过与退回，写明 `contract_version: tkos.world/0.3`），只有 notes 写域键。`out/ids.json` 已存在就跳过（否则会建出第二个 scope）。
2. 镜像里的 `tkos-governed-control`（安装材料在 `/opt/tkos/docs/`，owner 连接串给 `MIGRATION_DATABASE_URL`）依次 `install-profile`（这个版本的 profile、契约、登记三份一起校验钉定）、`install-policy`、`set-registry`（这个版本的支持登记）、每个域一次 `install-activation-policy`，最后 `status`。重跑时 profile 报 `already_installed`，策略与登记各加一条同内容的新序号，无害。
   - 版本护栏：装之前先核对，这次要装的版本与 `out/ids.json` 记的一致，scope 库里已有的默认契约（`status` 里 scope 级创建策略的最新一条）也一致，否则停下、什么都不装。原地升级过的 scope 库里已是 0.3、`ids.json` 记的还是 0.2，所以不再重跑本步：`out/` 里的策略文件是供给时按 0.2 写的，重装会把 scope 切回 0.2。升级过的 scope 加主体照第 12 节，加域照第 13 节。
3. 每个主体签一枚不过期的凭证（`--no-expiry`，ADR-0028）写进 `out/<键>.token`（0600，不进日志）；已有的文件跳过。换令牌用 `rotate-credential --grace-minutes`，吊销用 `revoke-credential`；旧凭证带到期的，用 `set-credential-expiry` 原地改成不过期（`credential-operations.md`「改到期」）。

一次性容器都以 `run -T … </dev/null` 起：不接 `/dev/null` 的话 `docker compose run` 会吃掉管道里的 stdin，签发循环只走一轮。

## 6. Nginx 与证书

先放一个只有 80 的临时 server 让 certbot 用 webroot 校验（与 memory-api、world-lab 同法：`/var/www/certbot`、ecdsa，续期也走 webroot），签到证书再换正式配置。正式配置引用证书文件，证书没签之前 `nginx -t` 过不了，顺序不能反；正式配置的 80 server 保留 acme-challenge 路径给续期：

```bash
sudo tee /etc/nginx/sites-available/world-02.conf >/dev/null <<'NG'
server {
    listen 80;
    server_name world-02.example.com;
    location /.well-known/acme-challenge/ { root /var/www/certbot; }
    location / { return 404; }
}
NG
sudo ln -sf /etc/nginx/sites-available/world-02.conf /etc/nginx/sites-enabled/world-02.conf
sudo nginx -t && sudo systemctl reload nginx
sudo certbot certonly --webroot -w /var/www/certbot -d world-02.example.com --key-type ecdsa --non-interactive
sudo cp $SRC/deploy/world-02/nginx/world-02.conf /etc/nginx/sites-available/world-02.conf
sudo nginx -t && sudo systemctl reload nginx
sudo certbot renew --cert-name world-02.example.com --dry-run
```

`nginx -t` 不过就别 reload：删掉 `sites-enabled/world-02.conf` 再查，同机还有 world-lab、memory-api 与别的站点。

## 6.5 不带版本号的地址 world.example.com

原代号 world-02 是 2026-09-28 为 0.2 建实例时起的名字，10/15 起各 scope 都是 0.3，名字容易让人误会成协议版本。2026-10-19 起另加 `world.example.com`，2026-10-21 起文档与说明里实例也改叫 world；和 `world-02.example.com` 指向同一套服务：同一个库、同一批凭证（服务端不看域名）。旧地址永久保留，已经配好旧地址的客户端不用改。

- 两个名字互不跳转，不设 301、308：客户端写入是 POST，很多 HTTP 库遇到跳转不会重发。
- 新名字单独一份证书，做法同第 6 节（webroot、ecdsa），`world-02.example.com` 的证书不动。`nginx/world-02.conf` 文末是新名字的 80 段与 443 段，原有两段不变。
- 顺序同第 6 节：DNS 生效后，先装只多新名字 80 段的那一版（本文件去掉文末的 443 段），`nginx -t` 通过再 reload；签证书；再装本文件。每次换之前把原文件备份在 `sites-available`（nginx.conf 只加载 `sites-enabled`，备份不会被加载），`nginx -t` 不过就拷回备份。

```bash
sudo cp -p /etc/nginx/sites-available/world-02.conf /etc/nginx/sites-available/world-02.conf.bak-<日期>
# 先装只多新名字 80 段的那一版：sudo nginx -t && sudo systemctl reload nginx
sudo certbot certonly --webroot -w /var/www/certbot -d world.example.com --key-type ecdsa --non-interactive
sudo cp $SRC/deploy/world-02/nginx/world-02.conf /etc/nginx/sites-available/world-02.conf
sudo nginx -t && sudo systemctl reload nginx
sudo certbot renew --cert-name world.example.com --dry-run
```

- 续期演练以非交互方式跑时，certbot 会先随机等最多 8 分钟，不是卡住了；certbot 有 `--no-random-sleep-on-renew` 可以跳过（这里没试过）。
- 核对：两个名字各查证书、`/v1/health`、`/v1/whoami`（同一枚凭证得到同一个主体），再发一个空请求体的 `POST /v1/actions/prepare`，应是 422，不是 3xx。

## 7. 冒烟

```bash
python3 $SRC/deploy/world-02/smoke.py http://127.0.0.1:8050 $LAB/out --probe-only        # 实验 scope：不写库
python3 $SRC/deploy/world-02/smoke.py http://127.0.0.1:8050 $LAB/out-smoke               # 冒烟 scope：整条链
# Nginx 之后把地址换成 https://world.example.com 各跑一次
```

只用标准库，只从给的目录读凭证、不打印。两种都先查：健康、`/openapi.json` 的 world 路由、无凭证 401、每枚凭证都能认证且读不存在（scope 外）的对象 404（探活按 `ids.json` 里实际有的主体逐个查，完整冒烟按 `KEYS`；探活跳过两种主体：没有凭证文件的人主体——人的凭证只交本人、主机不留，见 ADR-0014——以及吊销后旧文件已改名为 `<键>.token.revoked-*` 的 Agent。Agent 缺了凭证文件照旧 FAIL）。对实验 scope 只跑到这里（`--probe-only`），加上第 5 步末尾的 `ctl status`，就是不写库的确认：凭证与 scope 可用，里面没有冒烟对象。完整冒烟只认 tenant 以 `-smoke` 结尾的 scope，对 `out/` 跑会直接 FAIL。它经 prepare 与 commit 按 scope 的契约版本走一条链，每步断言回执、生命周期与读回。版本跟随 scope：先列一个对象，取它绑定的版本（同 `tkos-world` 的 `auto`）；scope 里还没有对象（刚供给）时取 `ids.json` 记的供给时的版本；升级过、却还没有对象的 scope 加 `--contract-version tkos.world/0.3`。给了 `--contract-version` 而与探到的不一致就 FAIL，什么都不写。

- 骨架（一个 scope 一套）：CEO 建 Company 与 Strategy（责任结构块带 `eo`、`agents` 两个责任单元条目组件），CEO 建两个责任单元（`architecture_ref` 以组件引用指到各自的条目）并指派 DRI。
- 每跑一次新建（标题以「冒烟 <run>」开头）：公司级与 E&O 长期目标（CEO 确认）→ 周期目标（DRI 承诺、CEO 确认）→ Mission（DRI 指派 Owner、Owner 承诺、DRI 确认、Owner 开始）→ Task（Owner 指派 IC、IC 开始）→ Activity（IC 指派执行 Agent，Agent 带写入声明开始、交付，IC 验收）→ Task 交付、Owner 验收 → 天枢记一条外部事件（每周同步）、写引用它的执行状态快照（`source_event_refs`，进展条目组件），读回生成者与未经确认标记 → CEO 给天枢登记一小时的门委托（E&O 域）、天枢代 CEO 标核心战役（读回代记信息）、CEO 撤销委托 → 执行 Agent 从 Activity 取上下文，沿主干到 Company，Task 的验收条件以钉定的组件引用返回。
- 0.3 的链只在完成上不同（契约 0.3 第 10.5、10.6 节）：IC 先确认 Task 计划（`world_confirm_task_plan`）再开始；执行 Agent 交付即关闭，没有验收；Task 由 IC 引用 Activity 的交付事件确认完成（`world_confirm_completion`），没有交付与验收。Mission 承诺要带 Task 全景（至少一条写明 Task 名称与 Task DRI 的计划条目），两版的冒烟 Mission 建时都带着。Mission 两版都停在进行中。

建好的 id 记在 `out-smoke/smoke-world-02.json`：骨架在 `skeleton`（一个 scope 只有一个 Company、一个域只有一个责任单元），重跑沿用；每次的对象在 `runs`。骨架用确定的幂等键建，即使这个文件丢了，重跑也会拿回同一套骨架（前提是骨架没被改过）。冒烟 scope 里的对象随时可以连同实验 scope 一起按第 9 节清掉。

`--mcp-cli`：链跑完后再以执行 Agent 的凭证、`TKOS_WORLD_CONTRACT_VERSION=auto`（跟随 scope）走命令行与 MCP：`tkos-world` 读 Activity、取上下文、`act world_record_event` 写一条外部事件；经 stdio 起 `tkos-world-mcp`，工具清单是 Agent 面的十三个（五读八写，#63 加了列对象，#61 加了提出问题、路由问题、退回形成；0.3 的与 0.2 同名，另有锁版契约之外的两读：事件检索 `world_find_events`（#201）与等我记的门 `world_pending_gates`（#204）），读 Activity、写一条外部事件（做法同 `acceptance/world_v02/agent_face.py`），运行日志不含凭证；回执与上下文的版本都是 scope 的版本，两条事件经 HTTP 读回，记录者是执行 Agent。它要 `tkos-world`、`tkos-world-mcp` 与 MCP 客户端，主机上没有，在本机仓库检出里跑：`uv run python deploy/world-02/smoke.py https://world.example.com <out-smoke> --mcp-cli`，`<out-smoke>` 是第 10 节归档里冒烟 scope 的那份（`ids.json`、凭证与 `smoke-world-02.json`）。

## 7.5 给天枢的实测示例

`examples.py` 在冒烟 scope 上按天枢的接入顺序真打一遍接口，生成 `docs/world-v02-tianshu-examples.md`（#72）；scope 是 0.3 的就生成 `docs/world-v03-tianshu-examples.md`（#178，0.3 接口变化清单承诺的实测示例）。它只用标准库，同 `smoke.py --mcp-cli` 一样在本机仓库检出里经域名跑，凭证目录用第 10 节归档里冒烟 scope 的那份。先按第 7 节跑过完整冒烟，骨架就已经在了：

```bash
git clone https://github.com/example-org/tkos-secrets.git /tmp/tkos-secrets
S=/tmp/tkos-secrets/ontology-runtime/world-02/smoke U=https://world.example.com
python3 deploy/world-02/examples.py run $U $S ~/tkos-world-02-examples --commit $C --doc docs/world-v03-tianshu-examples.md
rm -rf /tmp/tkos-secrets
```

- 只认 tenant 以 `-smoke` 结尾的 scope，对实验 scope 在发出任何请求之前 FAIL。凭证只从目录读，不打印，也不写进任何输出。
- 契约版本跟随冒烟 scope，认法同第 7 节（`--contract-version` 同样可给）。原始记录里记下版本，`render` 按它渲染：0.2 的文档与以前相同；0.3 的标题与请求按 0.3，第 1–11 节与 0.2 同序，第 5 节委托多登记建对象、修订两族，任务卡提交的候选带 Task 全景，第 6 节天枢给 Task 全景的计划条目补时间边界，第 7 节天枢代建 Task、代 Task DRI 确认 Task 计划与确认完成（引用证据）、代 Mission DRI 引用问题重开，第 11 节多两条 0.3 才有的错误（声明 0.3 调验收通过；切换之后还声明 0.2），另加第 12 节（确认 Task 改动、确认治理点变更）、第 13 节（再确认 Mission 与基线）。0.3 的几处取对象只为看一项（`plan_confirmation`、`pending_change`、`baseline`），文档只列这一项，原始记录留完整返回。
- 0.2 的十一步依次是：列对象与按外部引用查回、天枢写 Mission 的外部引用、每周同步（来源事件与执行状态快照）、会议事件、代记门（月度计划提交与任务卡提交带 Content Pact 新块的候选内容，确认接受后读回写回）、天枢写执行计划的计划条目、Task 的建与代记指派和生命周期、Co-Agent 再加一条计划条目、议题（提出、路由与代记承接、退回形成、处置）、取上下文、典型错误；末尾撤销本次登记的委托。每步断言返回码与关键字段，失败即停并以 1 退出，停之前尽力撤销已登记的委托。议题的代记要求服务含 #71（386f7f5）的议题族。
- 外部 id 按天枢定下的写法，`system` 一律 `tianshu`：Mission 是 `mission:demo-<run>`，执行事项是 `todo:<uuid>`（每跑一次新生成的真 uuid，进展条目、计划条目的组件 id 与 Task 的外部引用共用），E&O 责任单元是能力域 `capability:05`。单元的那一对由 E&O DRI 本人在准备阶段写（天枢改单元的外部引用是 403，列在典型错误里）。
- 每跑一次新建一套对象（标题以「示例 <run>」开头）；骨架里只重写 E&O 责任单元的外部引用，同一对原样再写。骨架已在时 `smoke-world-02.json` 不变，不用推回 tkos-secrets。
- 输出：原始记录 `~/tkos-world-02-examples/examples-<run>.json`（含真实 id，不含凭证，0600，不入库）；文档写到 `--doc`，不给时写在输出目录里。文档里的 id 按指向换成占位（`<mission-1>`、`<event-3>`、`<principal:tianshu>`、`<todo-uuid>`……），显示名换成冒烟名单的角色名，运行标记写作 `<run>`；有说不出指向什么的 uuid、残留的凭证或真名，就不写文档。
- 只重新渲染、不连服务：`python3 deploy/world-02/examples.py render ~/tkos-world-02-examples/examples-<run>.json --doc docs/world-v03-tianshu-examples.md --commit $C`（0.2 的原始记录渲染到 `world-v02-…`）。

实例按第 9 或 9.5 节重建、或契约与接口改动之后，在新实例上重跑一遍，提交更新后的文档。接口没变时，差异只在时刻、运行标记与占位编号。

## 8. 交付

只交实验 scope（`out/`）的东西，冒烟 scope 的凭证与清单不给任何人：

- 地址 `https://world.example.com`，`/openapi.json` 可访问；清单 `out/ids.json`（域、主体 id 与角色）。
- `out/tianshu.token` 给天枢，人的凭证给本人，Agent 的凭证给运行它的人，都走安全渠道，不进文档与聊天。

## 9. 清空重建

同一版本下清数据：停掉并删卷，删掉 `out/` 与 `out-smoke/`，从第 3 步重来（只动 `tkos-world-02` 这个项目）。`.env` 与 MinIO 应用密钥可以沿用：新卷按它们初始化。

```bash
cd $SRC/deploy/offline-release && docker compose --env-file $LAB/.env -f compose.yaml down -v
sudo rm -rf $LAB/out $LAB/out-smoke
```

两个 scope 的凭证全部换新，第 10 节的归档要整目录替换。

## 9.5 换版本即重建

0039 在锁版（2026-09-30）前反复重写，实例上已应用的是锁版前的某一版，再迁移会报「已应用的迁移文件被改动过」，所以换提交一律重建，不原地升级；10 月 8 日切到锁版后的提交同样按本节重建。新提交记作 `C2`：

```bash
# 本机：按第 1 节以新发布号 R2 构建并传包；主机：按第 2 节校验、加载、解到 releases/world-02-$R2（记作 SRC2）
cd $SRC/deploy/offline-release && docker compose --env-file $LAB/.env -f compose.yaml down -v   # 用旧发布目录停并删卷
sudo rm -rf $LAB/out $LAB/out-smoke
sudo cp -a $SRC/deploy/offline-release/private $SRC2/deploy/offline-release/                  # 带属主 10001:0 与 440
sed -i -E "s#(tkos/ontology-(runtime|worker)):world-02-[0-9a-f.]+-amd64#\1:world-02-$R2-amd64#" $LAB/.env   # 旧的短提交标签和发布号标签都能换
cd $SRC2/deploy/offline-release && ./start-offline.sh $LAB/.env
# 之后按第 4–5 节（SRC=$SRC2）与第 7 节，再按第 10 节重新归档
```

Nginx 配置不随版本变时不用动（`cmp $SRC2/deploy/world-02/nginx/world-02.conf /etc/nginx/sites-available/world-02.conf`）。旧镜像与旧发布目录确认不用回退后再删（`docker image rm tkos/ontology-{runtime,worker}:world-02-<旧发布号或旧短提交>-amd64`，旧 `private/` 是密钥副本）；删之前对照「镜像标签与回滚镜像」那张表，表里的不删，删完更新表。

## 10. 归档到 tkos-secrets

密钥与清单放进私有仓库 `example-org/tkos-secrets`（明文、LF 行尾、只能靠轮换撤销）的 `ontology-runtime/world-02/`。主机不通 GitHub，先拉回本机再推：

```bash
git clone https://github.com/example-org/tkos-secrets.git /tmp/tkos-secrets
D=/tmp/tkos-secrets/ontology-runtime/world-02; rm -rf "$D"; mkdir -p "$D"      # 重建后整目录替换
scp prod-host:$LAB/.env "$D/compose.env"
for k in minio-app-access-key minio-app-secret-key; do ssh prod-host "sudo cat $SRC/deploy/offline-release/private/$k" > "$D/$k"; done
scp "prod-host:$LAB/spec.json" "prod-host:$LAB/out/ids.json" "prod-host:$LAB/out/*.token" "$D/"             # 实验 scope
mkdir -p "$D/smoke" && scp "prod-host:$LAB/spec-smoke.json" "prod-host:$LAB/out-smoke/ids.json" \
  "prod-host:$LAB/out-smoke/smoke-world-02.json" "prod-host:$LAB/out-smoke/*.token" "$D/smoke/"             # 冒烟 scope
# 另写 $D/README.md 列出每个文件是什么（照 ontology-runtime/world-lab/README.md），注明 smoke/ 只给冒烟用、不交付；
# 并在仓库根 README 的目录表里加一行
cd /tmp/tkos-secrets && git add -A && git commit -m "world-02: 0.2 实验实例的 compose.env、MinIO 应用密钥、两个 scope 的清单与凭证" && git push
rm -rf /tmp/tkos-secrets
```

## 11. 实验 scope 的名单与十月起点播种

实验 scope 建时只有公司域 `company` 与 E&O 域 `eo`，名单按 `spec.eo.example.json`（2026-10-09 起另有 Agents、Method 两个域与追加的主体，E&O 的 DOMAIN_DRI 两人都持，见文末记录）：

| 键 | 是谁 | 角色 |
|-|-|-|
| `ceo` | CEO | company、eo：CEO |
| `eo-dri` | E&O DRI（兼 Mission Owner 与 IC） | eo：DOMAIN_DRI、OWNER、IC |
| `eo-owner` | E&O Mission Owner（兼 IC） | eo：OWNER、IC |
| `tianshu` | 天枢服务主体 | company、eo：AGENT |
| `eo-coagent` | E&O Co-Agent | eo：AGENT |
| `exec-agent` | 执行 Agent | eo：AGENT |

E&O DRI 持 OWNER，是因为三个 Mission 里有一个的 Owner 是他本人：被指派为 Mission Owner 的人须在该域持 OWNER。

第 2 步由它生成主机上的 `spec.json`（构建提交要含本节的文件），三个人的 `display_name` 在主机上改成真名。真名只出现在主机的 `spec.json`、库里的主体与事件、tkos-secrets 的归档里；仓库里的样例、计划与测试一律用占位（「CEO」「E&O DRI」「E&O Mission Owner」）。已经按旧名单供给过的实验 scope（`spec.example.json` 的，或 E&O DRI 还没有 OWNER 的）随第 9 或 9.5 节的重建换名单；不要在同一个库里删掉 `out/` 重新供给，那样旧 scope 与它的凭证还留在库里。

**播种计划** `seed-eo-2026-10.json`（17 步）只写主体与域的键，id 与显示名运行时取 `ids.json`。2026-09-29 E&O 定：本体的 Mission 以天枢里的个人任务为准（#73）。E&O 的三个个人任务分属两张任务卡，都还没在天枢里确认，十月月度计划也没签发，所以周期目标与 Mission 都建成未确认，门留给天枢按委托代记。

- 公司层照旧：Company、Strategy（草稿，责任结构块只有 E&O 一个责任单元条目组件）、E&O 责任单元（`architecture_ref` 以组件引用指到那个条目）、公司级与 E&O 长期目标，两个长期目标由 CEO 确认。正文取自 `experiments/world_v01/seed.json`（E&O 九月回放），2026-09-30 按方法侧 Content Pact 的块与组件重排（#81，映射表 `docs/world-v02-content-pact-mapping.md`）：原有正文按意思放进最合适的新组件，不另写内容，没有原文的组件留空，每步的 `note` 写明怎么放、哪些留空。同日（#67）Company 与 Strategy 的正文换成公司知识库《总体战略定位与阶段路径》（2026-07）的原句，逐条原句与页码在 `experiments/world_v02/strategy_material.json`，两步的 `note` 逐条写了页码；材料第 10 页待管理层确认的六个问题都以问句放进组件，不写成已定。组件的 id 与放法和实验 E 的主干（`experiments/world_v02/b_source-2026-10.json`）一致；表里「id：类型」的写法是组件 id 与类型不同时。原稿的 `feishu.example` 占位链接不带。

  | 对象 | 新块｛有原文的组件｝ | 留空的组件 |
  |-|-|-|
  | Company | `identity`｛`long-term-identity`：`business_definition`（第 10 页问题 1，问句）、`vision`（第 2 页长期愿景）、`token-principle`：`values_principles`（9/23 会议的「不追求 Token 用量最大化」，不在材料里，保留 0.1 原文）、`core-principle`：`values_principles`（第 2 页核心原则）｝ | `corporate_purpose` |
  | Strategy | `strategy_core`｛六条 `strategic_thesis`（含 `main-line`：第 2 页阶段打法、`path`：第 8 页阶段路径）、三条 `value_proposition`（第 3 页三层）、七条 `competitive_advantage`（含 `foundation`：第 10 页问题 3，第 4 页五个控制点各一条）、三条 `go_to_market`（第 8 页三段）、三条 `trade_offs`｝；`business_logic`｛八条 `business_model`、四条 `value_logic`、`token-traction`：`assumption`（第 7 页关键判断）、两条 `strategy_constraint`｝；`responsibility_structure`（原样，取自战场图 V1，带 `eo` 条目） | `target_customers`、`target_markets` |
  | E&O 责任单元 | `definition`｛`contribution`（支撑哪些 Mission）、`mandate`（能力域与它主导的事）、`boundary`：`scope_boundary`（原边界）、`method-frozen` 与 `no-graph-db`：两条 `key_constraint`（原约束按分号拆开）｝ | 无 |
  | 公司级与 E&O 长期目标 | `target`｛`outcome`｝ | `success_criterion`、`realization_logic`；`alignment` 整块 |
- E&O 责任单元建时就带外部引用：system `tianshu`，id `capability:05`。责任单元没有门，天枢也不是它的责任人，不能以 Agent 身份修订它（#72 实测 403），所以由播种写好；这个编号不带人名。
- E&O 十月周期目标（2026-10，`goal_ref` 指 E&O 长期目标，不带 `review_ref`）：正文沿用原草案，结果与验收标准各三条，组件 id 不变，同在目标定义块 `target`；`alignment` 整块与 `target` 的 `time_boundary`、`realization_logic` 没有原文，留空。只建，不承诺、不确认。
- 三个 Mission，`goal_ref` 指十月周期目标，内容取天枢里 E&O 的个人任务（标题、目标与验收，人名换成角色名）：目标写成战役定义块 `definition` 里的战役结果组件（id `outcome`），每条验收一个成功 / 验收标准组件（id 为 `ac-1`、`ac-2` 等），同在战役定义块；`contribution`、`time_boundary`、`scope_boundary` 与 Mission 计划块 `mission_plan` 没有原文，留空，由任务卡提交时天枢代记的候选写入。只建并指派 Owner，不承诺、不确认。

  | 键 | 标题 | Owner | 验收条件 |
  |-|-|-|-|
  | `mission_grounding` | Ontology & Data Grounding | `eo-owner` | 4 条 |
  | `mission_blueprint` | ENO / Engine Blueprint | `eo-owner` | 3 条 |
  | `mission_context` | 可信 Context / Memory 与真实 Agent 读写闭环 | `eo-dri` | 4 条 |

- 不建 Task：执行事项由天枢先写成 Mission 执行计划块里的计划条目（组件 id 为 `todo:<天枢里的 id>`，`responsible` 写某个人），E&O 再在 Mission 下建 Task，`external_refs` 带同一个 `todo:<id>`。
- 三个人各给天枢登记一条委托：门、指派、生命周期与议题（议题族是 #71 加的，含承接、处置与退回形成），域是他持角色的域（CEO 为公司域与 E&O 域，另两人为 E&O 域），有效期至 2026-10-31T23:59:59+08:00。
- Mission 的外部引用不预写：天枢的个人任务编号带人名拼音，不进仓库。由天枢第一批自己以修订写入，写法是 system `tianshu`、id `mission:<编号>`。Mission 有门，但外部引用是活动属性，天枢以 Agent 身份带写入声明就能直接修订。

换任务卡之前的原计划（33 步：三个 Mission 下 8 个 Task，周期目标与 Mission 都过门）另存为 `experiments/world_v02/b_source-2026-10.json`（正文与顺序原样，块形状 9/30 按 Content Pact 改过，#82；Company 与 Strategy 的正文同日换成战略材料原句，与本计划相同，#67），是对照实验 B 的源数据，实验 E 的主干也照它核对；实例不再用它。

**门与之后的事由天枢代记**：播种之后，天枢以自己的凭证带 `on_behalf_of`（被代记的人、天枢里的记录 id、外部确认时刻）代记：

- 月度计划签发：代 E&O DRI 承诺十月周期目标（形成锚定：E&O 长期目标已确认；scope 里还没有已确认的公司复盘，不带 `review_ref` 放行），代 CEO 确认。
- 任务卡确认：每个 Mission 代 Owner 承诺、代 E&O DRI 确认（守卫：十月周期目标已确认）。`mission_context` 的 Owner 就是 E&O DRI，承诺与确认都代他本人记。
- 之后 Task 的指派（代 Mission Owner）、开始与交付（代执行人）、打回与验收（代 Mission Owner），以及议题的承接与处置（代承接人）。议题的提出与路由由天枢以自己的身份记，不是代记。

**按人分段**：播种会让记录挂在真人名下，所以 `seed_eo.py` 每一段只用一个人的凭证（`<out>/<键>.token`，不打印），只做他名下前置已满足、还没做过的步骤；要等别人时停下，打印状态视图（每步谁做、做没做、本人执行还是代录、在等谁）与「下一步：谁 做 什么」。每一段由本人在场执行，或经本人同意代为执行（代录，见下）。五段（CEO 7 步、DRI 9 步、Owner 1 步）：

| 段 | 谁 | 做什么 |
|-|-|-|
| 1 | ceo | 建 Company、Strategy、E&O 责任单元（带 `capability:05`）、公司级长期目标 |
| 2 | eo-dri | 建 E&O 长期目标（草稿） |
| 3 | ceo | 确认公司级与 E&O 长期目标；登记委托（company、eo） |
| 4 | eo-dri | 建十月周期目标；建三个 Mission 并各自指派 Owner；登记委托（eo） |
| 5 | eo-owner | 登记委托（eo） |

计划的前置按这五段写，比 0.2 本身严。0.2 只要求：建对象时主干上一级已存在、建的人是主干上某一级的责任人；被指派为 Mission Owner 的人在 E&O 域持 OWNER；登记委托时 scope 里已有 Company。Owner 那一段挂在两个 Mission 指派给他之后。责任单元的 DRI 按角色解析，不用指派。

**命令**：主机没有仓库检出，脚本只用标准库，在本机仓库检出里经域名跑（同 `smoke.py --mcp-cli`）。`<out>` 用第 10 节归档里实验 scope 的那份（`ids.json` 与凭证）；状态文件 `seed-eo-state.json` 写在同一目录，回执、事件与对象 id 都在里面，重跑沿用，每段跑完推回 tkos-secrets（段与段隔了时间就每段重新克隆、跑完删掉）。幂等键固定为 `world-02-eo-seed:<步骤>`；提交前请求先记进状态文件，中断后重跑原样重发，已提交的拿回原回执。实验 scope 重建后，旧状态文件随第 10 节的整目录替换一起作废（脚本拒绝另一个 scope 的状态文件）。

**契约版本**跟随 scope（#178）：第一次要提交时列一个对象取它绑定的版本，scope 里还没有对象时取 `ids.json` 记的供给时的版本（升级过、却还没有对象的 scope 加 `--contract-version tkos.world/0.3`）；给了而与探到的不一致就停下。计划头的 `contract_version` 是计划内容按哪一版写的：`seed-eo-2026-10.json` 按 0.2 写，0.3 是 0.2 的超集，四种步骤在两版里同名、同参数，所以照样能播进 0.3 的 scope，请求声明 0.3；按 0.3 写的计划不能播进 0.2 的 scope。升级前记下、没提交的请求重跑时原样重发，被拒（4xx）就按 scope 现在的版本重新 prepare。

状态文件丢了不要直接重跑，先从 tkos-secrets 取回。直接重跑时不会建出第二个对象，但会多记一条代录说明：CEO 第一段里 Company 与 Strategy 拿回原回执，E&O 责任单元在 prepare 被拒（`INVALID_STATE`：外部引用 `capability:05` 已指向那个单元），这一段停下；停下前脚本按新的状态文件为拿回的两步补记一条代录说明（本机预演实测）。

```bash
git clone https://github.com/example-org/tkos-secrets.git /tmp/tkos-secrets
O=/tmp/tkos-secrets/ontology-runtime/world-02 U=https://world.example.com P=deploy/world-02/seed-eo-2026-10.json
python3 deploy/world-02/seed_eo.py $U $O $P --status                                    # 只看状态，不连服务
python3 deploy/world-02/seed_eo.py $U $O $P --as ceo --proxy-operator eo-dri --dry-run   # 先列出这一段会做什么，不写
python3 deploy/world-02/seed_eo.py $U $O $P --as ceo --proxy-operator eo-dri             # 1 CEO 段：代录，operator eo-dri
python3 deploy/world-02/seed_eo.py $U $O $P --as eo-dri                                  # 2 DRI 段：本人执行
python3 deploy/world-02/seed_eo.py $U $O $P --as ceo --proxy-operator eo-dri             # 3
python3 deploy/world-02/seed_eo.py $U $O $P --as eo-dri                                  # 4
python3 deploy/world-02/seed_eo.py $U $O $P --as eo-owner --proxy-operator eo-dri        # 5 Owner 段：代录，operator eo-dri
python3 deploy/world-02/smoke.py $U $O --probe-only
cd /tmp/tkos-secrets && git add ontology-runtime/world-02/seed-eo-state.json && git commit -m "world-02: E&O 十月起点播种状态" && git push
rm -rf /tmp/tkos-secrets
```

**代录**：`--proxy-operator <键>` 表示这一段仍用 `--as` 那个人的凭证写，实际由 operator 代为录入；只在本人同意时用。CEO 两段与 Owner 一段按上面的命令代录（operator eo-dri），DRI 两段本人执行。记录里如实写明：

- 收内容的门动作（这份计划里只有 CEO 确认两个长期目标）：`content.text` 是「E&O 十月起点播种。由<operator>代<本人>录入，待本人复核」，显示名取 `ids.json`；`--proxy-note` 换后一句的模板（可用 `{operator}`、`{person}`、`{date}`）。本人执行时只有「E&O 十月起点播种」。
- 建对象、指派、登记委托不收内容，所以一段代录跑完后，以 operator 自己的凭证补记一条外部事件（category `other`，operator 是人不带写入声明）作代录说明：主体是这一段涉及的对象（对象形式，钉到当前版本；委托的主体是 Company）；正文「以下<本人>名下的记录由<operator>于 <日期> 代为录入，待本人复核：」之后逐条列出这一段写下的事件 id 与动作名，门事件也列；`content.refs` 是这些事件的 `event:<id>` 引用；发生时刻取这一段最后一张回执的记录时刻。幂等键 `world-02-eo-seed:proxy-note:<本人键>:<步骤集合的摘要>`，重跑不重复记；一段中途失败，已写下的也补记。按上面的命令共 3 条代录说明：CEO 两段各一条，分别列 4 条与 3 条事件；Owner 一段一条，列 1 条。
- 状态视图与状态文件标出每步是本人执行还是代录、由谁代录。

真名与代录说明里的姓名只出现在主机（库里的主体与事件）与 tkos-secrets 的数据里，不进仓库、文档与聊天。

### 外接库以后（ADR-0019）

库在 app-host-4、证据在 app-host-3、compose 在固定目录 `/srv/app/apps/tkos-prod-world-ontology`（项目 `tkos-prod-world-ontology`）以后，本节和第 12–14 节的四个脚本把 `LAB=` 换成 `APP=<固定部署目录>`，`OUT` 要写明（供给还要写明 `SPEC`）。两种写法由同目录的 `compose-target.sh` 分开，`APP` 与 `LAB` 只给一个：

- 外接（`APP=`）：compose 在固定目录里执行，`--project-directory`、`-p`（默认 `tkos-prod-world-ontology`，`PROJECT=` 可改）、`-f compose.yaml`、`--env-file .env` 写全。控制面走一次性服务 `control`（`MIGRATION_DATABASE_URL` 由 `POSTGRES_MIGRATION_URL` 映射），Python 脚本走 `migrate`（`DATABASE_URL` 也由 `POSTGRES_MIGRATION_URL` 映射），都是迁移身份。连接串只在 compose 的 environment 里，不经 `-e`、不进命令行，脚本也不读 `.env`。
- 自带库（`LAB=`）：命令照旧，控制面的 owner 连接串仍由 `$LAB/.env` 拼出、经 `-e` 传进 `migrate`。这套自带库的 `postgres` 没在跑就停下并提示改用 `APP=`（外接切换以后的旧项目 `tkos-world-02` 就是这样），不再让一次性容器去连一个已经不在的库。

```bash
APP=/srv/app/apps/tkos-prod-world-ontology
OUT=/srv/app/apps/tkos-world-02/world-02/out   # 切换时各 scope 的输出目录还在旧目录；搬进固定目录以后改这里
sudo chown 10001 $OUT
SRC=$SRC APP=$APP OUT=$OUT ADD=<追加清单> bash $SRC/deploy/world-02/add-principals.sh   # 加域同法；改角色是 CHANGE=
SRC=$SRC APP=$APP OUT=$OUT SPEC=<spec> bash $SRC/deploy/world-02/provision-and-install.sh   # 新供给一个 scope
sudo chown -R "$USER:$USER" $OUT
```

- `SRC` 要和在跑的镜像同一版：Python 脚本在镜像里跑，引的是镜像里的模块（#354 以后的 `provision.py` 引 `world_structure_models`，20261109.1 的镜像里没有，会 ImportError）。四个 shell 脚本只调 Python 脚本的命令行，这个命令行 20261109.1 以来没变。所以还在 20261109.1 时，只把 `compose-target.sh` 和四个 `.sh` 拷进那一版源码的 `deploy/world-02/`，`.py` 不拷：`scp deploy/world-02/{compose-target.sh,provision-and-install.sh,add-principals.sh,add-domains.sh,change-roles.sh} prod-host:$SRC/deploy/world-02/`。以后的发布源码里两样都有，不用另拷。
- 外接库上不在这里「清空重建」：`compose down -v` 碰不到库，删掉输出目录再跑只会在同一个库里建出第二个 scope。

## 12. 给已在运行的 scope 加主体

`provision.py` 只在建 scope 时供给一次，控制面只给已有主体签发、轮换、吊销凭证。已在运行的 scope 要加人（例如给某人的 Codex 建一个 Agent 身份），用 `add-principals.sh`：它在 `migrate` 容器里跑 `add_principals.py`，在一个事务里建主体与角色指派，提交前把 `ids.json` 原子换成追加后的版本（没提交成就换回原样）；再给清单里还没有凭证文件的主体签不过期的凭证（ADR-0028）。不重装 profile 与策略，不动已有主体。

追加清单的写法同 spec 的 `principals`（角色可以带到期时间，见第 14.5 节），域键必须是 `ids.json` 里已有的域，校验与供给同一套（Agent 只持 AGENT，人不持 AGENT）。按键幂等：已加过、类型、显示名与角色（含到期时间）都一致的键跳过，不一致就整份拒绝，改已有主体不在这里做。`ids.json` 指的 scope 不在这个库里就拒绝，防止连错库或拿错输出目录。上一次留下的文件已 `chown` 回部署用户也能重跑：`ids.json` 是写临时文件再换名，凭证只写新文件、已有的跳过。

样例 `principals-add.example.json` 给 CEO 的 Codex 建一个只在公司域持 AGENT 的 Agent。它能读整个 scope（读只看 scope 内有没有生效指派）；记外部事件与更正不分域；写快照、修订、提出与路由问题只能落在公司层对象上；E&O 对象的快照、修订、开始与交付都做不了。门、指派、建对象与代记照旧不在 Agent 面上。

主机上的 `$SRC` 是建实例时的源码。没有这几份文件就从本机仓库拷过去：脚本挂进 `migrate` 容器跑，不用重建镜像。四个 shell 脚本都要同目录的 `compose-target.sh`；`.py` 要和在跑的镜像同一版，外接库以后见第 4–5 节末尾。

```bash
scp deploy/world-02/{add_principals.py,add-principals.sh,compose-target.sh,principals-add.example.json} prod-host:$SRC/deploy/world-02/
```

主机上：

```bash
cp $SRC/deploy/world-02/principals-add.example.json $LAB/add-<日期>.json    # 按要加的人改；display_name 在主机上写真名
sudo chown 10001 $LAB/out                                                   # 一次性容器以 uid 10001 运行，要能写 ids.json 与凭证文件
SRC=$SRC LAB=$LAB ADD=$LAB/add-<日期>.json bash $SRC/deploy/world-02/add-principals.sh
sudo chown -R "$USER:$USER" $LAB/out
python3 $SRC/deploy/world-02/smoke.py http://127.0.0.1:8050 $LAB/out --probe-only   # 不写库；新主体也要能认证
```

之后照第 10 节把新的 `ids.json`、追加清单与新凭证拷进 tkos-secrets（只拷这几份，不整目录替换）；凭证照第 8 节给运行它的人，走安全渠道，不进文档与聊天。

## 13. 给已在运行的 scope 加域

0.2 里一个域只能有一个责任单元，能力域与战场各占一个域。`provision.py` 只在建 scope 时建域，第 12 节只往已有的域里加人。已在运行的 scope 要多一个能力域，用 `add-domains.sh`：它在 `migrate` 容器里跑 `add_domains.py`，在一个事务里建域、给清单列的已有主体加新域里的角色，提交前把 `ids.json` 原子换成追加后的版本（没提交成就换回原样）；再给库里还没有激活策略的域装策略（`tkos-governed-control install-activation-policy`，策略与供给时同一规则）。装上之前，新域里的动作一律被拒。不重装 profile，不动已有的域与已有域里的角色。

追加清单：`domains` 是域键到域名；`grants` 是已有主体在新域里的角色，例如 CEO 要在新域持 CEO 才能建单元、确认目标，天枢要持 AGENT 才能在新域写与代记。`grants` 只能落在这份清单列的域上，已有域里改角色不在这里做；角色规则同 spec（可以带到期时间，见第 14.5 节）。按键幂等：`ids.json` 里已有的域跳过，但库里的域名要与清单一致、清单给它的角色（含到期时间）要都已在 `ids.json` 里，否则整份拒绝；重跑只给还没有策略的域装策略。新域里的新主体（DRI、Mission Owner 与他们的 Agent）之后照第 12 节加。

策略文件与待装清单在提交之后写，也是先写临时文件再换名：换名只要输出目录属 10001（下面的 `sudo chown 10001 $LAB/out`），上一次留下、已 `chown` 回部署用户的同名文件挡不住重跑，不必先删。旧版 `add_domains.py` 原地覆盖写，遇到这种文件会在提交之后报 PermissionError、新域的策略没装（2026-10-09 主机上遇到过），主机上的副本要按下面的 `scp` 换成新的。

策略按 scope 现在的默认契约生成（#178）：同一事务里读库里 scope 级创建策略的默认契约，执行输出多一项 `contract_version`。原地升级过的 scope 是 0.3，新域装的就是升级命令给各域装的那一版（写明 `contract_version: tkos.world/0.3`，只有 notes 写域键），0.3 的新门在新域里照样放行；0.2 的 scope 照旧，策略文件与以前逐字节相同。`add-domains.sh` 装策略时的原因照策略文件里写的版本写。`ids.json` 的 `contract_version` 记的是供给时的版本，升级后也不改。#178 之前的 `add_domains.py` 不认版本，在升级过的 scope 上会给新域装 0.2 的策略（新门在那里是 `FORBIDDEN`），不要用。

样例 `domains-add.example.json` 加 Agents 与 Method 两个能力域，给 CEO 与天枢新域里的角色。

```bash
scp deploy/world-02/{provision.py,add_domains.py,add-domains.sh,compose-target.sh,domains-add.example.json} prod-host:$SRC/deploy/world-02/
```

`add_domains.py` 从同目录加载 `provision.py`，两份要一起换。

主机上：

```bash
cp $SRC/deploy/world-02/domains-add.example.json $LAB/domains-<日期>.json   # 按要加的域与角色改
sudo chown 10001 $LAB/out
SRC=$SRC LAB=$LAB ADD=$LAB/domains-<日期>.json bash $SRC/deploy/world-02/add-domains.sh
sudo chown -R "$USER:$USER" $LAB/out
python3 $SRC/deploy/world-02/smoke.py http://127.0.0.1:8050 $LAB/out --probe-only   # 不写库
```

之后照第 10 节把新的 `ids.json` 与追加清单拷进 tkos-secrets。

域加好以后还不能记业务：新域里先要有责任单元与它的目标。下面几步经 HTTP 由本人做（或经同意代录），Agent 做不了：

1. CEO 修订 Strategy 的责任结构块，加上新单元的责任单元条目组件（Strategy 在公司域）。
2. CEO 在新域建责任单元，`architecture_ref` 以组件引用指到那个条目。
3. DRI 建单元的长期目标，CEO 确认；DRI 建周期目标与 Mission、把 Mission 指派给 Owner。周期目标由 DRI 承诺、CEO 确认，Mission 由 Owner 承诺、DRI 确认。
4. 要天枢代记的人，各自登记委托：委托只由本人登记，已有的委托不覆盖新域。

## 14. 调整已有主体的角色

已有域里换人持某个角色（例如一个域的 DOMAIN_DRI 换人），用 `change-roles.sh`：它在 `migrate` 容器里跑 `change_roles.py`，在一个事务里停用要撤的指派（`active=false`，`valid_to` 记为此刻，已经到期的保留原值；不删）、建要加的指派，并推进 scope 的 `auth_epoch`（同控制面吊销，与在途的已授权事务串行）；提交前把 `ids.json` 原子换成调整后的版本。不签凭证，不动策略与主体本身。

调整清单：`grant` 与 `revoke` 都是 `{主体键: {域键: [角色…]}}`，主体与域必须已在 `ids.json` 里；加的角色按 spec 的规则校验（可以带到期时间，见第 14.5 节），撤只写角色名，同一个主体、域、角色不能既加又撤。按内容幂等：已持有的（域、角色、到期时间都相同）不再加，`ids.json` 里已经没有的不再撤，跳过的项都打印出来；要撤的指派在库里已经停用（`ids.json` 与库不一致）就整份拒绝，只是到期、还没停用的照样撤。

样例 `roles-change.example.json` 把 E&O 的 DOMAIN_DRI 从 `eo-dri` 换到 `eo-owner`，两人原有的 OWNER 与 IC 不动。主体键是供给时起的名字，换角色后键与凭证文件名都不改。

换角色只改此后的判权，已记的事件与回执不变：

- 域的 DRI（责任单元的 DRI、周期目标的责任人与承诺人、Mission 的确认人）随即换成新持有人。
- 天枢代记时按被代记的人当前的角色判权（按代记规则推断，未实测）：新 DRI 已登记、覆盖门的委托直接可用；代旧 DRI 记 DRI 的门会被拒。

```bash
scp deploy/world-02/{change_roles.py,change-roles.sh,compose-target.sh,roles-change.example.json} prod-host:$SRC/deploy/world-02/
```

主机上：

```bash
cp $SRC/deploy/world-02/roles-change.example.json $LAB/roles-<日期>.json   # 按要调的角色改
sudo chown 10001 $LAB/out
SRC=$SRC LAB=$LAB CHANGE=$LAB/roles-<日期>.json bash $SRC/deploy/world-02/change-roles.sh
sudo chown -R "$USER:$USER" $LAB/out
```

之后把主机上 `spec.json` 里的角色照改（重建时按它供给），连同新的 `ids.json` 与调整清单照第 10 节拷进 tkos-secrets。

## 14.5 带到期时间的角色

供给（第 4–5 节的 spec）、加主体（第 12 节）、加域（第 13 节）、调整角色（第 14 节的 `grant`）里的每个角色条目，都可以写成带到期时间的形式，用于临时授权，例如预装期给代录身份的 CEO：

```json
{"company": [{"role": "CEO", "valid_to": "2026-10-22T00:00:00+08:00"}], "aidc": ["CEO"]}
```

- 到期时间是带时区的 ISO 8601，必须晚于现在。它写进这条指派的 `valid_to`，`ids.json` 里这一行也多一个 `valid_to`（照清单的写法记）。不写就不到期，行为和以前一样。
- 到期以后不用撤。world 0.2 的判权（鉴权时取生效指派、激活策略）、「谁负责」、路由承接人与验收人的检查都按 `valid_to` 过滤，到期就不再算。一个主体的指派全部到期后，读也是 403。Method、A2、A3 的指派查询没有逐个核过，带到期的授权先只在 world 0.2 的 scope 里用。
- 按内容幂等时，到期时间算内容（同一时刻的不同写法算同一个）。主体、域、角色相同而到期时间不同，是两条指派：已持有不到期的同一角色时再加带到期的，两条并存，这个角色不会到期。要让已有的角色到期，先按第 14 节撤，再另跑一次加。
- 撤只写角色名：这个主体在这个域持有的这个角色，不论到期时间都撤。已经到期的照样能撤，停用但 `valid_to` 保留原值，打印时标「已到期」。
- 到期以后，原来那份清单不能重跑（到期时间已不晚于现在，整份拒绝）。要续期，另写一份带新到期时间的清单。
- 打印：`provision.py` 与 `add_principals.py` 的执行输出多一项 `expiring`，列出带到期时间的指派；`add_domains.py` 与 `change_roles.py` 的 `granted` 照清单原样列出到期时间。
- 只改了四个脚本，不改库、不改服务端、不用发版。主机上照第 12–14 节的 `scp` 换脚本，四个 `.py` 要一起换：另外三个都从同目录加载 `provision.py`，新旧混用会出错。

## 14.6 只读凭证

供给的 spec（第 4–5 节）和加主体的追加清单（第 12 节）里，主体可另写 `"read_only": true`，给它签只读凭证（#161、ADR-0010）。用于拆解产品、天枢读身份这类只读使用方：

```json
{"m2-product": {"type": "agent", "display_name": "拆解产品（读取）", "roles": {"m2-read": ["AGENT"]}, "read_only": true}}
```

- 只读凭证能读、能取上下文；提交、prepare、证据上传与场景事件一律 403 `READ_ONLY_CREDENTIAL`。同一主体用完整凭证提交过的幂等键，拿只读凭证也重放不了。角色照旧要给：能读哪些对象仍按角色指派判。
- `ids.json` 里这个主体多一项 `read_only: true`；`provision-and-install.sh`、`add-principals.sh` 签发时据此加 `--read-only`，打印里多一项 `access_level`。没写的主体，签发命令和以前完全一样。
- 要服务端带只读凭证的那一版（迁移 0040）。主机 2026-10-15 起跑 v0.7.0，可以写 `read_only`；更早的 v0.6.3 控制面不认 `--read-only`，签发那一步会失败。
- 签出去的凭证改不了级别。已有身份要换成只读，就用控制面另签一枚（`tkos-governed-control issue-credential … --read-only`），交付以后吊销旧的；`ids.json` 不记这件事。在追加清单里给已有的键加 `read_only`，会按「内容不同」整份拒绝。
- 用只读凭证启动 `tkos-world-mcp`，只会暴露读工具。

## 15. 要本人授权的写入：`tkos-gate`

记门（承诺、确认、复盘确认，Strategy 的一轮，Task 的三道门，标记核心战役）、确认完成、重开、取消、建对象、指派、登记与撤销委托用 `tkos-gate`（#217，ADR-0014、ADR-0015、ADR-0016）。它和 `tkos-world` 同包，`tkos-world update` 一起装上；Windows 上用 `python -m tkos_world_gate`。给同事的用法已从 `docs/world-onboarding.md` 拿掉（A13），`tkos-gate` 只留在维护方机器上，写法看 `tkos-gate --help`。

三种用法：
- **对话里确认**（v0.8.2 起，ADR-0016，一人一枚人凭证）：本人在对话里明说「确认」后，Agent 加 `--confirmed "<本人的原话>"` 运行。
  - 不要终端、不问 y；
  - 凭证依次取 `TKOS_WORLD_TOKEN`、`TKOS_WORLD_AGENT_TOKEN`、`~/.tkos-world/agent.token`，whoami 必须是人、完整权限；
  - 门事件的内容写上原话；幂等键前缀 `tkos-gate-chat:`。
- **本人模式**（ADR-0014）：在终端里由本人运行，凭证运行时粘贴，whoami 必须是人、完整权限，本人输入 y 才提交。
- **代记模式**（v0.8.1 起，ADR-0015）：用自己凭证的 Agent（例如天枢那样的服务主体）加 `--for <本人主体 id> --record <在哪里确认的>`，按本人登记的委托代记；事件记下记录者是 Agent、被代记的是本人与外部确认。

```sh
tkos-gate --api https://world.example.com list                                 # 等我记的门（服务端要 v0.8.0 起）
tkos-gate --api https://world.example.com show <对象 id>
tkos-gate --api https://world.example.com commit <对象 id>@<版本> [--from-snapshot | --candidate-file <补丁.json>]
tkos-gate --api https://world.example.com confirm <对象 id>@<版本> --accept       # 或 --return --note <理由>
tkos-gate --api https://world.example.com confirm-review <快照 id>@<版本>
tkos-gate --api https://world.example.com create <类型> --domain <分区 id> --payload <载荷.json>
tkos-gate --api https://world.example.com assign <对象 id>@<版本> --to <主体 id>
tkos-gate --api https://world.example.com delegate --to <服务主体 id> --families gate --domains <分区 id,…> --until <到期时刻>
tkos-gate --api https://world.example.com revoke-delegation <登记事件 id>
# 第三批（#217，0.8.4 起）
tkos-gate --api https://world.example.com open-round <Strategy id>@<版本> --to <主体 id,…> [--candidate-file <补丁.json>]
tkos-gate --api https://world.example.com agree <Strategy id>@<版本> [--note <判断>]   # Strategy 的确认仍用 confirm
tkos-gate --api https://world.example.com mark-core <Mission id>@<版本> [--note <理由>]
tkos-gate --api https://world.example.com confirm-plan <Task id>@<版本>
tkos-gate --api https://world.example.com confirm-change <Task id>@<版本>
tkos-gate --api https://world.example.com confirm-checkpoint <Task id>@<版本> --checkpoint <治理点组件引用> --purpose … --evidence … --risk … --fallback …
tkos-gate --api https://world.example.com complete <对象 id>@<版本> (--cite <引用> | --link <链接>)…
tkos-gate --api https://world.example.com reopen <对象 id>@<版本> (--cite <引用> | --link <链接>)… --note <理由>
tkos-gate --api https://world.example.com cancel <对象 id>@<版本> --note <理由>
# 写入的命令加 --confirmed "<本人的原话>" 即对话里确认；不在终端里又没带它，写入一律停下，list、show 用存好的凭证只读
```

- **不属于 Agent 面**：MCP 与 `tkos-world` 不加门、建对象、指派（契约 0.3 第 9.3 节）。
- **钉版本**：`@<版本>` 是 `business.version`，对象不是这一版就停；`expected_version` 提交前现读 `object_version`。
- **建对象的载荷**：`title`；`goal_ref` 或 `parent_ref` 钉 `<对象 id>@<版本>`；`blocks` 下各块的 `components`。写法同第 16 节代录用的 `proxy-templates/mission-create.json`。
- **状态文件** `~/.tkos-world/gate-state.json`（600，不含凭证）：中断后只原样重发同一对象、同一修订、同样参数的那一条；对话里确认的另记本人的原话（建对象、指派的参数里放不下它）。回执与中断的请求只认同一个主体：回执看它的 `actor_id`，中断的请求看 `pending_by`。在同一台机器上换了人的凭证，照常预检、问 y。2026-10-22 以前，换了凭证的人会拿到前一个人的回执，被告知「已经提交过」，其实什么也没提交。
- **候选**的写法同下：Agent 写快照时放在材料块的 text 里，一行 `候选修订：<对象 id>@<版本号>`，紧跟一个 json 代码块（合并补丁，只含正式块与正式属性）。`commit --from-snapshot` 用它，承诺事件的 `content.refs` 引用那个材料块。
- **服务端的两个实测行为**（gate.py 时实测，同样适用）：prepare 不拒旧目标，它按当前最新修订给出目标；过期在提交入口拒（`STALE_DEPENDENCY` / `VERSION_CONFLICT`）。幂等键也在提交入口查，prepare 先判状态。
- **回应请求**（#208）：门有人请过的，记门时加 `--request <请求事件 id>`，门事件的 `content.refs` 带上 `event:<请求事件 id>`；请求怎样记见 `docs/world-cli.md`「门的请求」。开一轮、建对象、指派、委托的参数里放不下引用，没有这个选项。
- **代记**只在承诺、确认（含 Strategy 的确认）、复盘确认上；第三批的其余命令只有本人模式与对话里确认。`cancel` 要写理由是工具加的规矩（服务端里可选）。
- **还没有命令的**：再确认（周期目标、长期目标、Mission、Strategy）、建关系、承接与处置问题。

`gate.py`（#145）由 `tkos-gate` 取代，留在本目录只为照旧的运行记录。它只管 Mission 与周期目标的承诺（必须带候选）与确认，支持 `--token-file`。

## 16. 给协调员用的代录脚本

同事名下的内容（建对象、修订、指派）按本人的书面要求代为录入，由协调员会话做（#156）。`proxy.py` 用写入人（`--as`）的凭证写，写完以代录人（`--operator`）的凭证自动补一条代录说明（写法同第 11 节），写明替谁录（`--for`）。门不在这里：门只能本人记（第 15 节），或天枢按委托代记。

**写入身份**：用一个专用的代录身份，不用任何人的个人凭证（用 CEO 本人的凭证写，记录上就像 CEO 本人做的）。
- 0.2 里建对象、改正式内容要是主干上的责任人；每条主干都走到公司域的 Strategy，所以代录身份只在**公司域持 CEO**，就能在所有单元建对象、修订。
- 非门动作还要求在目标分区持有某个角色，所以在要代录的单元分区各给一个 **VERIFIER**：0.2 的登记里没有任何规则用到它，只为过这一道。
- 这样它做不了指派（Mission Owner 只有周期目标的 DRI 能指派，Task、Activity 只有 Mission Owner 能指派），也做不了单元层的门（确认周期目标、单元长期目标，标记核心战役），因为单元分区里没有 CEO。
- 服务端拦不住的是公司域的 CEO 门（确认、再确认 Strategy 和公司级长期目标，确认复盘），靠规矩不做；脚本里也没有门的动词。「谁负责」会在 Company、Strategy、公司级长期目标上多列这个身份。
- 代录人本人是 DRI 的单元（例如 E&O 之于 E&O DRI），写入人可以就用代录人本人（`--as` 与 `--operator` 相同）。不要在代录人任 DRI 的分区再给 CEO：服务端没有「同一人不能既承诺又确认」的检查，一个人就能承诺并确认那个单元的周期目标。
- 加这个身份：按第 12 节加主体，调整角色按第 14 节。

在仓库检出里用项目的 `.venv` 跑（本地校验要导入 0.2 或 0.3 参数模型）：

```sh
P=".venv/bin/python deploy/world-02/proxy.py https://world.example.com --ids <ids.json> --as <代录身份> --token-file <代录身份.token> --operator eo-dri --note-token-file <eo-dri.token>"
$P version <对象 id>                                                        # 只读：给出该写的引用 <id>@<business.version>
$P create Mission --domain <域键> --payload <载荷.json> --source "<谁 几号几点 哪条飞书消息>" --for <同事>
$P revise <对象 id> --base <版本号> --payload <补丁.json> --source "…" --for <同事>
$P assign <对象 id> --base <版本号> --to <主体键> --source "…" --for <同事>
```

- **凭证**只走文件，两份都必须是 600，不进命令行参数，不打印（写入人就是代录人时，两项给同一个文件）。`--as` 必须是人。`--for` 是提出要求、要本人复核的同事：必须是人，不能是写入人或代录人本人。域、主体按 `ids.json` 的键解析，也可以直接给 id。
- **契约版本**：跟随对象与 scope，只认 `tkos.world/0.2`、`tkos.world/0.3`。`revise`、`assign` 取目标对象绑定的版本；`create` 列一个对象取 scope 的版本（同 `tkos-world` 的 `auto`）。scope 里还没有对象时，`create` 要加 `--contract-version tkos.world/0.2` 或 `--contract-version tkos.world/0.3` 显式给出，不给就停；给了而与探到的版本不一致，也停。代录说明取主体对象当前绑定的版本，就是主写入的那一版。
- **每次**：本地校验 → prepare → 摘要 → 本人输入 y → 提交 → 自动补代录说明，不再问。
  - 本地校验：按请求的契约版本过 0.2 或 0.3 参数模型，建对象另按类型严格校验；本机包的版本要和 world 的 `/openapi.json` 里的 `info.version` 一致，不一致就停。`--no-local-check` 跳过本地校验，只靠服务端 prepare。
  - 摘要列出动作、对象、块与组件（修订列「当前 / 改成」）、引用及其版本、记在谁名下、代录人、替谁录、来源和代录说明全文。
- **针对哪一版**：`revise`、`assign` 的 `--base` 是载荷针对的 `business.version`；对象现在不是这一版就本地拒绝，不发请求。指派也会让 Mission、Task 出新版本。引用一律写 `business.version`，不写 `object_version`（#149）；钉在旧版本的引用只提示。
- **代录说明**：category `other`，主体是本次的对象（钉到写入后的版本）。正文第一行「以下<写入人>名下的记录由<代录人>按<同事>的书面要求于 <日期> 代为录入，待<同事>本人复核：」；写入人就是代录人时写「以下记录由<代录人>按<同事>的书面要求于 <日期> 代为录入，待<同事>本人复核：」。然后逐条列事件 id 与动作，另起一行「来源：<--source>」；`content.refs` 是这些事件；发生时刻取回执的记录时刻。`<写入人>` 按回执里实际的记录者写，和 `--as` 不符会提示。
- **幂等与状态**：幂等键由动作、对象与 `--base`（建对象是类型与域）和参数摘要生成。重跑同一条命令拿回原回执，接着补代录说明，不会重复写。状态文件默认当前目录的 `world-02-proxy-state.json`（600）：提交前先记下请求，中断后原样重发；重发被拒（4xx）就重新校验、重新 prepare，服务端错误（5xx）留着稍后重跑。状态文件记下 scope，另一个 scope 的不认。
- **Mission Owner**：只有所属周期目标的 DRI（在该域持 DOMAIN_DRI 的人）能指派。`assign` 一个 Mission 时，脚本先读周期目标的责任人：写入人不在其中，摘要提示会被拒（10/12 实测，只持 CEO、不是该单元 DRI 的人在 Method 域被拒 403）；在其中，摘要提示这是本人作为 DRI 的事，要有本人的书面要求。服务端拒绝时说明原因。
- **模板**在 `proxy-templates/`：Mission 建对象、周期目标改组件和标题、Mission 改挂 `goal_ref`、Task 全景、长期目标改版。每份写明块、组件 id 规则和建完以后本人还要做的门；占位写成 `<填：…>`，没换掉就拒绝。

## 17. scope 升级到 0.3

world 的五个 scope 2026-10-15 已按下面的做法原地升级（ADR-0011，契约 0.3 第 1.1、1.6 节，记录见文末）。以后再有按 0.2 供给的 scope 要升级，照同样的步骤；按 0.3 新建的 scope 不用升级（第 4–5 节）。

**升级之前**：

- 切换时间与天枢、协调员对齐（10/15 那次是用户定的升完再告知）。天枢要拿到 0.3 接口变化清单（`docs/world-v03-tianshu-interface-changes.md`）与实测示例（`docs/world-v03-tianshu-examples.md`，第 7.5 节）。
- 同事的客户端先装上支持 0.3 的版本（`tkos-world update`），`TKOS_WORLD_CONTRACT_VERSION=auto`（`docs/world-cli.md` 的「更新本机」一节与 `docs/world-mcp-codex.md` 的 `auto` 一节）。
- 主机 `$SRC/deploy/world-02/` 的脚本换成含 #178 的（本节末），否则升级之后加域会装上 0.2 的策略。
- 升级不可逆：有了 0.3 的行以后，0.2 解释不了它们，不能再绑回 0.2。回退只能整库恢复，连带同一实例的全部 scope，要另行批准。

**步骤**。下面的 `SRC` 是要换上的那一版的源码目录（例如 `$APP/releases/v0.7.0`），`OLD` 是现在跑的那一版的。

1. **整库备份**（同文末 2026-10-12、10-15 换镜像前的那份）：放在 `$APP/backups/world-02-<UTC 时刻>`，导出前后指纹一致，本机另存一份。在 postgres 容器里导出，用容器自己的管理员身份，口令不上主机的命令行：

   ```bash
   dc() { docker compose --env-file $LAB/.env -f $OLD/deploy/offline-release/compose.yaml "$@"; }
   B=$APP/backups/world-02-$(date -u +%Y%m%dT%H%M%SZ) && mkdir -m 700 -p $B
   fp() { echo "SELECT string_agg(format('%s:%s', tablename, (xpath('/row/c/text()', query_to_xml(format('SELECT count(*) AS c FROM public.%I', tablename), false, true, '')))[1]::text), ',' ORDER BY tablename) FROM pg_tables WHERE schemaname='public';" |
          dc exec -T postgres sh -c 'exec psql -X -A -t -U "$POSTGRES_USER" -d "$POSTGRES_DB"'; }
   fp > $B/fingerprint-before.txt
   dc exec -T postgres sh -c 'exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > $B/world-02.dump
   fp > $B/fingerprint-after.txt && cmp $B/fingerprint-before.txt $B/fingerprint-after.txt && ls -l $B
   ```

   指纹是每张表的行数，导出期间有写入就会对不上，那就再导一次。导出文件含全部 scope 的数据，放在 700 的目录里，本机另存一份，不进仓库。

2. **换到带 0041 的版本**（v0.7.0 起）：做法同文末 2026-10-12 的原地换镜像（离线包解在 `$LAB`、`verify_bundle.py --load`，源码解到 `releases/<版本>`，`.env` 五个镜像标签改掉、改前备份 `.env.bak-<日期>`，`private/` 带属主复制，再用新目录的 `start-offline.sh`）。不同的是这一版带迁移：`start-offline.sh` 先 migrate 补上 0040、0041。换前换后用 Agent 凭证读一遍各 scope 的全部对象与事件，比对摘要一致；各 scope 的 `--probe-only` 照跑。
   - 迁移跑过之后，旧版的 migrate 见到它没有的已应用迁移会拒绝启动（「已应用的迁移文件不见了：0040_credential_access_level.sql, 0041_world_v03.sql」），「`.env.bak` 拷回 + 旧目录 `start-offline.sh`」的回滚不再成立，只能整库恢复第 1 步那份。

3. **每个 scope 干跑**。控制面在一次性的 migrate 容器里跑：migrate 服务的 `DATABASE_URL` 就是 owner 连接串（`compose.yaml`），在容器里转成 `MIGRATION_DATABASE_URL`，口令只在容器环境里，不进主机上的命令行（第 4–5 节脚本里的 `ctl` 是把它放在 `-e` 里，这里不用那种写法）：

   ```bash
   cd $SRC/deploy/offline-release
   ctl() { docker compose --env-file $LAB/.env -f compose.yaml run -T --rm --no-deps --entrypoint sh migrate \
             -c 'MIGRATION_DATABASE_URL="$DATABASE_URL" exec tkos-governed-control "$@"' ctl "$@" </dev/null; }
   S=$(python3 -c "import json; print(json.load(open('$LAB/out/ids.json'))['scope_id'])")    # 每个 scope 的输出目录各取一次
   ctl upgrade-world --scope $S --to tkos.world/0.3 --dry-run > $LAB/upgrade-<scope 名>-dry.json
   ```

   核对干跑的输出：`objects` 是要升级的对象数，与列对象的数目一致；`states` 是每种类型的（0.2 状态 → 0.3 状态，个数），已交付、调整中会被映射（契约 0.3 第 1.3 节）；`open_rounds` 带过去的一轮、`formation_candidates` 形成期带候选的承诺；`not_rebound` 是 0.1 与已在 0.3 的对象，应为 0；`mapping` 列每个对象会成什么。干跑不写库，结果交天枢核对。

4. **升级前再备份**：同第 1 步，`dc` 里的 `$OLD` 换成 `$SRC`（10/15 的第二份是 `backups/world-02-20261015T022310Z`）。

5. **真升级**，一个 scope 一个事务，失败全回滚。每个 scope 先再干跑一次，与看过的那份比（`objects`、`states`、`open_rounds`、`formation_candidates`、`not_rebound` 都一致），再真跑：

   ```bash
   ctl upgrade-world --scope $S --to tkos.world/0.3 > $LAB/upgrade-<scope 名>.json
   ```

   真跑的计数要与干跑一致，输出带 `control_event_id`（控制面事件 `upgrade_world`）。同一个 scope 再跑是 `WORLD_ALREADY_UPGRADED`，什么都不写。升级期间这个 scope 的请求排队，等太久收到可重试的 503。

6. **核对**：
   - 列对象翻完、逐个取对象：列表头的 `contract_version` 与取对象的 `protocol.contract_version` 都是 `tkos.world/0.3`；生命周期与干跑的映射一致，被映射的（已交付、调整中）带 `upgraded_from`（0.2 的状态与推出它的事件）。
   - 按 0.2 prepare 一条外部事件得 409 `PROTOCOL_WRITE_DISABLED`，按 0.3 prepare 得 200（prepare 不写库）。
   - `ctl status --scope-id $S`：创建策略默认 0.3，0.3 的支持登记可写，0.2 的写开关关了，各域的激活策略是 0.3 的一版（写明 `contract_version`）。

7. **冒烟**：每个 scope 跑 `smoke.py … --probe-only`；冒烟 scope 在本机仓库检出里跑完整冒烟（按 0.3 走）与命令行、MCP（`auto`）：`uv run python deploy/world-02/smoke.py https://world.example.com <out-smoke> --mcp-cli`。还没有对象的 scope（10/15 时的集团正式 scope）列对象认不出版本，只做探活；往里写的工具要写明 `tkos.world/0.3`（各脚本的 `--contract-version`）。

8. **通知**：天枢（已切换，清单与示例）；同事（`tkos-world update`、`TKOS_WORLD_CONTRACT_VERSION=auto`，空 scope 写死 `tkos.world/0.3`）；协调员（主检出同步到最新的 main，`.venv` 同步到服务端的版本：代录脚本的本地校验要求同版本）。给同事的消息交协调员会话发。

**升级之后**：第 4–5 节的脚本对升级过的 scope 拒绝重跑第 5 步（版本护栏）；第 13 节加域给新域装 0.3 的策略；冒烟、示例、播种、门脚本与代录脚本都跟随 scope 的版本。

**主机上要换的脚本**：`$SRC` 里是建实例或换镜像时解开的那一版，#178 之前的供给、加域与冒烟按 0.2 写。换成含 #178 的（脚本挂进 migrate 容器或在主机上直接跑，不用重建镜像），改前备份原来的：

```bash
scp deploy/world-02/{provision.py,add_domains.py,provision-and-install.sh,add-domains.sh,smoke.py} prod-host:$SRC/deploy/world-02/
```

`add_principals.py`、`change_roles.py` 也从同目录加载 `provision.py`，它们用到的函数没变，v0.7.0 里的那两份照用。`examples.py`、`seed_eo.py`、`gate.py`、`proxy.py` 在本机仓库检出里跑，不用拷。

## 18. 已知代录记录（不回头改）

这一节是产品标准 P6、P7（`docs/product-standards.md`）的分母。

- **为什么要列**：下面这些写入，在服务端看，记录者就是那个主体本人，`on_behalf_of` 是空的；实际是 E&O DRI 拿该主体的凭证代为录入。服务端字段上，它们和本人亲手记的完全一样，只能靠这张清单与台账区分。
- **代录说明**：每次代录都附了一条，由 E&O DRI 以本人身份记，正文写明替谁录、待谁复核。
- **不回头改**（2026-10-09 定）：本人以后复核或重记，另记新事件，不改这些。

首批 8 条，都在实验 scope（`a92430fd`）。2026-10-20 用 E&O DRI 的 Agent 身份只读核过，时间是北京时间：

| 事件 | 时间 | 对象 | 服务端记录者 | 实际操作 | 代录说明 |
|-|-|-|-|-|-|
| `2a4eefc1-e0f2-4c97-b369-7edb3a48a8db` 确认 | 2026-09-30 20:01 | 长期目标 `a20c5c86`「春节前核心业务第一次被真实证明」 | CEO | E&O DRI 用 CEO 的凭证代录（十月起点播种） | `653f721f` |
| `de7666fc-14cf-4e3f-aad1-71f1612ad167` 确认 | 2026-09-30 20:01 | 长期目标 `832a4a99`「E&O 六个月目标」 | CEO | 同上 | `653f721f` |
| `1bc680df-0b40-4574-91c2-29186396217a` 登记委托 | 2026-09-30 20:01 | Company `0ee4d398`：CEO → 天枢服务主体；门、指派、生命周期、议题；公司域与 E&O；到 2026-10-31 23:59:59 | CEO | 同上 | `653f721f` |
| `62547934-b46a-4074-8118-30f16729f90a` 登记委托 | 2026-09-30 20:01 | Company `0ee4d398`：E&O 另一位 DRI → 天枢服务主体；E&O | E&O 另一位 DRI | E&O DRI 用他的凭证代录 | `55a87e8f` |
| `857a8108-3dd4-46f3-8113-a8aeb5addeaa` 确认 | 2026-10-09 10:08 | 长期目标 `0c0097d6`「Agents 六个月目标」 | CEO | E&O DRI 用 CEO 的凭证代录（照 10 月战场图录入） | `0e8bc5fb` |
| `f0baea1f-86e1-4046-b854-a68351738b87` 确认 | 2026-10-09 10:08 | 长期目标 `de6e68b3`「Method 六个月目标」 | CEO | 同上 | `0e8bc5fb` |
| `99fb5abb-688d-4e8f-870b-8a887175bc9a` 修订 | 2026-10-09 11:34 | Agents 10 月 Mission 之一 `134b653f`（改到 v3） | Agents 的一位 Mission Owner | E&O DRI 照他的书面要求、用他的凭证代录 | `bc49d7e5` |
| `4bb5b66b-7c35-4631-b156-f7b07abe642f` 修订 | 2026-10-09 11:34 | Agents 10 月 Mission 之二 `21ac1687`（改到 v3） | 同上 | 同上 | `bc49d7e5` |

- **怎么计入**：4 条确认是门，算 P6 的分母；2 条委托登记是记录事件，和 2 条修订一起归 P7。
- **不能当代记依据**：`1bc680df`、`62547934` 不能当作天枢代记的依据（2026-10-19 定）。天枢代记只认委托人本人登记的委托。`1bc680df` 到 10/31 自动到期，不撤。
- **待核，没列**：2026-10-13 10:29 CEO 名下的 6 条修订，研究员没核。
- **首批没列的**：同期用 CEO 凭证代录的建对象、指派与修订（9/30 十月起点播种，10/9–10/10 照 10 月战场图录入）都附有代录说明，但首批没有逐条列入。所以按这张表算，P7 会偏低。

## 19. 远程 MCP 与登录（0.9.0 起，ADR-0017）

- env（`$LAB/.env`）加两行：`TKOS_WORLD_PUBLIC_URL=https://world.example.com`、`WORLD_MCP_HTTP_PORT=8051`。有了前者，`start-offline.sh` 多起一个 `world-mcp` 容器（API 镜像跑 `tkos-world-mcp-remote`，不连库），API 挂登录页与 OAuth 授权服务。
- nginx 按 `nginx/world-02.conf` 更新 `world.example.com` 一段：`= /mcp` 与 `/.well-known/oauth-protected-resource` 转 8051，其余照旧转 8050。`world-02.example.com` 不开远程 MCP（它只认对外地址的 Host）。
- 给同事签设密码用的码见 `credential-operations.md`「远程 MCP 的登录账号」。远程 MCP 的运行日志在命名卷 `tkos-world-02_world-mcp-runs`，保留 30 天。

### 19.1 工具调用的追踪（Langfuse，默认关）

world-mcp 每次工具调用发一个 trace 到 app-host-2 的 Langfuse（`src/tkos_world_mcp/tracing.py`）：工具的参数与交给 Agent 的返回全文（读、写一样）、转发跳只记方法、路径与状态码、来源工具不分入口只记投影，凭证一类的值先抹掉，单个 input、output 截到 64 KiB（取上下文两个工具的 output 截到 2 MiB）；另带两项规则分 `tool_ok`、`latency_ok`。工具根节点的 metadata 另记 `principal_name`（调用主体的显示名，Agent 主体照记；`userId` 照旧是 `<scope>/<主体 id>`，名字不进 tags；用途约定：不用来按人考核）。节点的 `service.name` 是 `world-mcp`，容器环境里显式设了 `OTEL_SERVICE_NAME` 的照它的（compose 默认不传）。Langfuse 不可达只丢 trace，工具调用照旧。只有带 `tracing` extra 的镜像才有（Dockerfile 装 `[s3,mcp,tracing]`）。外接版（固定部署目录）开启：

- Langfuse 侧先有项目和一对 key。私钥写成固定目录的 `secrets/langfuse-secret-key`（属主 10001:0、权限 440），不进 `.env`、不进命令行。
- `.env` 填四行：`WORLD_MCP_TRACING=langfuse`、`LANGFUSE_BASE_URL=http://192.0.2.65:3000`、`LANGFUSE_PUBLIC_KEY=<公钥>`、`LANGFUSE_SECRET_KEY_FILE=./secrets/langfuse-secret-key`（`LANGFUSE_ENVIRONMENT` 示例里是 `production`）。
- 只重建 world-mcp（写法同 `external-swap/h6-swap.sh`）：`docker compose --project-directory … -p tkos-prod-world-ontology -f compose.yaml --env-file .env --profile remote-mcp up -d --no-deps --no-build --pull never --wait world-mcp`。启动日志有一行 `tracing tool calls to Langfuse at …`；少一项或私钥读不了是 `tracing is off: …`，服务照常。
- 关掉：`WORLD_MCP_TRACING=` 空着再重建 world-mcp。开着时运行日志每行另记 `trace_id`，和 Langfuse 里的 trace 对得上。
- 用自己的一对钥匙（可选，2026-11-19 起）：上面 `LANGFUSE_PUBLIC_KEY`、`LANGFUSE_SECRET_KEY_FILE` 是 world-mcp 和 runtime-api 共用的那对。Langfuse 的钥匙不分读写、不记最后使用时间，要分得出是谁在用、能单独收回，就给每个服务另建一对：私钥写成 `secrets/world-mcp-langfuse-secret-key`（属主 10001:0、权限 440），`.env` 填 `WORLD_MCP_LANGFUSE_PUBLIC_KEY=<公钥>`、`WORLD_MCP_LANGFUSE_SECRET_KEY_FILE=./secrets/world-mcp-langfuse-secret-key`，两行一起给，再重建 world-mcp。空着的那一项退回共用的那一项；两行都空就是共用的那对，和没有这两行时一样。容器里还是 `/run/secrets/langfuse-secret-key`，程序不用改。
- 开着时 world-mcp 转给 runtime-api 的请求带 `X-Request-ID`（就是这次的 trace id）和 W3C `traceparent`（父节点是这次的 tool observation），runtime-api 的 `http_request`、`governed_transaction` 两行日志用它当 `request_id`。trace 带 `path:plugin` 这个 tag。

runtime-api 另有自己的追踪（`src/memory_service_runtime/tracing.py`，A23，默认关，和 world-mcp 分开开）：出了回执的、事务失败的治理事务各发一棵树（请求节点名字是路由模板，metadata 是请求编号、状态码、耗时、回执 id、等锁等；input、output 是请求与答复的正文，凭证抹掉、截到 64 KiB（取上下文两条路由的答复截到 2 MiB），来源与服务候选路由只记编号，凭证、whoami 与 OAuth 路由不记；挂在 world-mcp 工具节点下面、答复状态小于 400 的请求只记两边正文的字节数与 sha256 前 16 位（`bytes`、`sha256_16`），正文在工具节点上已有一份；事务节点另记要做的动作、结局与读写了哪些表；失败的记错误码、level 为 ERROR；池满的 `SERVICE_BUSY`、库连不上的 `EVIDENCE_UNAVAILABLE` 没拿到连接也各发一条，只有错误码和等连接耗时）。成功的 `GET /v1/whoami` 不出 trace（远程 MCP 每个 HTTP 请求都用它认一次凭证），失败的照记。直调的（没有上游工具节点，Nexus、天枢一类）请求节点 metadata 另记 `client`（User-Agent，截到 120 字）与 `principal_name`（主体显示名，`userId` 不变、不进 tags、不用来按人考核），成功的读另记返回了哪些对象与事件 `read_refs`、`read_event_ids`（与 world-mcp 工具节点上的同名同义，各至多 50 个，超出另有 `*_truncated`）。节点的 `service.name` 是 `runtime-api`，`OTEL_SERVICE_NAME` 同上可覆盖。读（请求里的事务都成功、没出回执）一个请求至多一条：返回为空的（2xx 的 JSON 答复顶层 `items`、`events`、`children` 是空数组，或取状态的 `snapshot` 是 null）、超过 world-mcp `latency_ok` 预算的（取上下文 8 秒、其余读 3 秒）全发，其余按请求编号抽样（`RUNTIME_API_TRACING_READ_SAMPLE_RATE`，空着 0.02），metadata 另有返回条数 `returned` 与 `empty`、`slow`、`sampled`、`sample_rate`；看空读率、耗时分布按 `sampled=true` 筛；事务都提交了、答复却是 4xx、5xx 的（提交之后才出错）按失败全记，错误码取答复的 `error.code`，取不到记 `HTTP_<状态码>`。trace id 就是请求编号（调用方带来的 32 位十六进制 `X-Request-ID`），所以插件、Nexus 那一路的 span 落在它们自己那条 trace 里。调用方另带了一个合格的 W3C `traceparent` 的，span 挂在它指的上游 span 下面，trace 名还是调用方的；没带或不合格的，这条 span 就是 trace 的开头，trace 名是路由模板。`traceparent` 只该来自把 span 发进同一个 Langfuse 项目的调用方（眼下只有 world-mcp）：父节点不在 world 项目里的话，world 这条会成没有根的子节点，trace 列表里没有名字。所以代码只认 trace id 等于 `X-Request-ID` 的，`RUNTIME_API_TRACING_CALLERS` 里登记的服务主体带来的一律不认（Nexus、天枢的 trace 记在它们自己的项目里，HTTP 客户端开了 OTel 自动注入也会带这个头），都照没带的规则记。因此 Nexus、天枢的服务主体都要配进对照表。tags 只有 `caller:<名字>`：`RUNTIME_API_TRACING_CALLERS` 里的服务主体用表里的名字，其余 Agent 是 `agent`，人是 `human`。开启：

- `.env` 加 `RUNTIME_API_TRACING=langfuse`，按需填 `RUNTIME_API_TRACING_CALLERS=<Nexus 的主体 id>=nexus,<天枢的主体 id>=tianshu`、`RUNTIME_API_TRACING_READ_SAMPLE_RATE`（空着 0.02）；地址就是上面那一行；钥匙默认用共用的那对，用自己的一对时私钥写成 `secrets/runtime-api-langfuse-secret-key`（属主 10001:0、权限 440），`.env` 填 `RUNTIME_API_LANGFUSE_PUBLIC_KEY`、`RUNTIME_API_LANGFUSE_SECRET_KEY_FILE`，规则同上一节。两个服务可以一个一个切；都切过去以后，共用的两行可以清空。
- 只重建 runtime-api：同上一条的写法，最后的服务名换成 `runtime-api`（不带 `--profile remote-mcp`）。启动日志有一行 `{"event":"tracing_on",…}`；少一项或私钥读不了是 `tracing_off`，服务照常。Langfuse 连不上时只记一行 `tracing_skipped`，之后不再提示。
- 关掉：`RUNTIME_API_TRACING=` 空着再重建 runtime-api。

### 19.2 runtime-api 的结构化日志（A7）

runtime-api 每行 JSON 日志（`http_request`、`governed_transaction` 等）除了写 stderr，外接版 compose 还让它另写一份到命名卷 `tkos-prod-world-ontology_runtime-api-logs`（容器里 `/var/log/tkos-runtime/runtime-api.jsonl`，设了 `TKOS_RUNTIME_LOG_DIR` 才写）。按 50 MiB 轮转，最多 10 个文件，约 500 MiB 封顶。换版、重建容器不丢；`docker logs` 那份照旧随容器删除，h2 照旧先导出。带这项的镜像换上以后卷才开始有内容，之前的日志只在 h2 导出的备份目录里。

- 读：`docker compose --project-directory … -p tkos-prod-world-ontology -f compose.yaml --env-file .env exec -T runtime-api tail -n 200 /var/log/tkos-runtime/runtime-api.jsonl`；轮转下来的是同目录的 `runtime-api.jsonl.1` 到 `.9`，`.9` 最旧。
- 容器没在跑时，用同一个镜像只读挂这个卷来读：`docker run --rm -v tkos-prod-world-ontology_runtime-api-logs:/l:ro --entrypoint cat <API 镜像> /l/runtime-api.jsonl`。
- 只给 runtime-api 设：轮转只在单进程里安全，Worker 不写这份。

## 已核与未验证

已核（2026-09-28 本机）：用 `build_images.py` 对 49abd15 构建 amd64 与 arm64、对 7c58d9e（合入 #57）构建 arm64，镜像内 0.2 安装材料与提交源码一致、协议支持集合含 0.2，镜像包 `docker load` 可加载。本机预演（项目 `tkos-world-02-rehearsal`、端口 8051、7c58d9e 的 arm64 镜像、同一份 compose 与本目录的脚本，`spec-smoke.json` 用第 2 步那行命令生成）：第 3 步；第 4–5 步两个 scope 各两遍（第一遍各装 profile、策略、登记与三个域的激活策略、签 9 枚凭证；第二遍供给与凭证跳过、profile 报已安装）；实验 scope 的 `--probe-only` 13 项全过，对它跑完整冒烟在建任何对象之前 FAIL；冒烟 scope 的完整冒烟两遍（94 项、92 项全过），第二遍沿用骨架并带 `--mcp-cli`（CLI 三项、MCP 四项与两条事件的 HTTP 读回全过）。收尾时库里两个 scope，实验 scope 的对象、事件、回执都是 0，冒烟 scope 18 个对象、62 条事件、62 张回执。预演栈已 `down -v`。

主机（2026-09-29，会话代跑）：先按 88d765e 走完第 1–8 步，#63 合入后按第 9.5 节换到 c003b03 重建，再按第 10 节归档（tkos-secrets 998d0d0）。c003b03 上：两个 scope 各签 9 枚凭证（90 天）；实验 scope 的 `--probe-only` 在本机口与域名都过；冒烟 scope 的完整冒烟本机口 94 项、域名 83 项全过（第二遍沿用骨架）；本机仓库检出对域名跑 `--mcp-cli` 92 项全过（CLI 三项、MCP 四项，工具清单十个）；库里有 `ix_gov_world_external_refs`，列对象经域名返回 200、未知参数 422。证书 webroot、ecdsa，到期 2026-12-27，续期演练成功。world-lab 全程 200。

2026-09-29 P2 全部合入后按第 9.5 节换到 f7afcb2 重建（#65 的 8f4bdc1 只加验收代码，镜像不变）：冒烟本机口 94 项、域名 83 项、本机 `--mcp-cli` 92 项全过（MCP 工具清单十三个），归档见第 10 节。

第 11 节的本机预演（2026-09-29，#69 合入之后）：`build_images.py` 对 15f6ff8（a66f9c9 加上第 11 节的名单与播种）构建 arm64，项目 `tkos-world-02-rehearsal`、端口 8051，迁移到重写后的 0039。实验 scope 按 `spec.eo.example.json` 供给、签 6 枚凭证；九段按 ceo → eo-dri → ceo → eo-dri → ceo → eo-dri → eo-owner → eo-dri → eo-owner 跑完（CEO 与 Owner 各段代录、operator eo-dri，DRI 本人），33 步全部提交，每段的「下一步」都对，最后「全部完成」；代录说明 5 条（CEO 4、2、2 条，Owner 3、9 条）。读回：两个长期目标与十月周期目标已确认，三个 Mission 已成立、Owner 是 eo-owner，8 个 Task 按 3、3、2 挂在各自的 Mission 下、未指派，Strategy 仍是草稿，三条委托在 E&O 域生效（CEO 那条另覆盖公司域）；33 条事件的记录者都是本人的主体，代录的门事件带代录句；每条代录说明由 eo-dri 记，refs 与主体正好覆盖那一段的事件与对象，不是迟记。九段整体重跑一步不做、不补记，库里仍是 17 个对象、38 条事件、38 张回执；删掉状态文件再跑前三段，建对象与代录说明拿回原回执，第一个门步骤在 prepare 被拒（INVALID_STATE），库里没多一条。之后 `smoke.py --probe-only` 对实验 scope 10 项全过（6 个主体），对它跑完整冒烟在读凭证之前 FAIL；另供给冒烟 scope 跑完整冒烟两遍都过，实验 scope 的计数不变。预演栈已 `down -v`，含密钥的目录已删。

2026-09-29 #69 与第 11 节合入后按第 9.5 节换到 c29e7d5 重建，实验 scope 改按真名名单（6 个主体、公司域与 E&O 域）供给：实验 scope 的 `--probe-only` 本机口与域名都过；冒烟 scope 完整冒烟本机口 94 项、域名 83 项，本机 `--mcp-cli` 92 项全过。随后在本机经域名按九段跑完十月起点播种：33 步全部提交，其中代录 20 步，代录说明 5 条；再跑一段不做任何事。用天枢凭证读回：17 个对象，两个长期目标与十月周期目标已确认，三个 Mission 已成立，8 个 Task 未指派，`period=2026-10` 列出 12 个，周期目标的 `identity.delegations` 有 3 条。归档见第 10 节（含 `seed-eo-state.json`）。

2026-09-29 #66–#68 与 #70 合入后，按第 9.5 节换到 55c46d3 重建（#70 改了契约，默认预算 10 万字符，镜像里契约的 sha256 为 fb260b28…）。同时删掉了对照实验 B 冒烟用的两个输出目录 `out-b-*`。重建后：

- 实验 scope 按真名名单重新供给。本机口与域名的 `--probe-only` 都通过，域名 10 项。
- 冒烟 scope 的完整冒烟：本机口通过，域名 83 项通过；本机 `--mcp-cli` 92 项通过。
- 十月起点经用户同意按九段重播：33 步全部提交，其中代录 20 步，代录说明 5 条；各段重跑都不再做事。
- 读回 17 个对象：8 个 Task 未指派，3 个 Mission 已成立。
- 归档：tkos-secrets 7bb3023，仓库已迁到 example-org/tkos-secrets，旧地址会重定向。
- 旧的 c29e7d5 镜像与发布目录已删。world-lab 全程 200。

2026-09-29 晚，#71、#72、#73 合入后按第 9.5 节换到 24e6202 重建（#71 改了契约与登记，镜像里契约 sha256 9e6d1c6c…、登记 2fc36f4f…）。主机的 `spec.json` 给 E&O DRI 加了 OWNER。重建后：

- 实验 scope 与冒烟 scope 重新供给；实验 scope 的 `--probe-only` 本机口与域名都过（域名 10 项）；冒烟 scope 完整冒烟本机口过、域名 83 项；本机 `--mcp-cli` 92 项全过。
- 十月起点按新计划五段播完（用户同意第三次代录）：17 步，代录 8 步，代录说明 3 条。读回 9 个对象：两个长期目标已确认；周期目标与三个 Mission 是草稿，Owner 分别是 Mission Owner、Mission Owner、E&O DRI；单元带 `capability:05`，按外部引用能查回；三条委托各含四族。
- `examples.py` 在冒烟 scope 上经域名跑完，准备到第 11 步与收尾全部通过（127 项），生成 `docs/world-v02-tianshu-examples.md`。
- 密钥整目录替换，见 tkos-secrets 29002c5；旧的 55c46d3 镜像与发布目录已删。

主机上踩到的坑：经 `ssh … 'bash -s' <<EOS` 远程跑脚本时，`docker compose exec -T` 同样会吃掉 stdin，把后面的脚本当输入读走，要接 `</dev/null`（`run -T` 已在脚本里这样做）；但别给管道的下游加：`gunzip -c … | docker load </dev/null` 会让 `docker load` 读到空输入、什么都不加载，之后 compose 转去 Docker Hub 拉镜像超时。远程脚本里先解到文件再 `docker load -i`。本机对域名跑冒烟时遇到过一次连接超时，重跑即过。

2026-09-30 分支 `world/0.2-pact`（#81，按 Content Pact 替换块与组件，已并入 `world/0.2`，10 月 8 日切换）在本机隔离验收栈上预演，实例没有重建：`acceptance/method_v05/database.py` 新建一个库并升级到本分支源码（含 #79 重钉的 0039），经 owner SQL 与控制面 CLI 供给实验 scope（`spec.eo.example.json`）与冒烟 scope（`spec.example.json`，tenant 以 `-smoke` 结尾），起真 API。十月起点按第 11 节五段播完（CEO 两段与 Owner 一段代录、operator eo-dri）：17 步全部提交，代录 8 步，代录说明 3 条，再跑一段不做事；读回 9 个对象的块与组件与计划一致，两个长期目标已确认，周期目标与三个 Mission 是草稿，Owner 照计划，单元带 `capability:05`。实验 scope 的 `--probe-only` 10 项全过；冒烟 scope 完整冒烟 94 项、第二遍带 `--mcp-cli` 92 项全过；`examples.py` 准备到第 11 步与收尾 129 项全过，重生成 `docs/world-v02-tianshu-examples.md`。

2026-09-30 晚，按 v0.6.0（tkos.world/0.2 锁版）重建，提前于原定的 10 月 8 日。这次不走第 1 节的 `build_images.py`，用 GitHub Release 的 amd64 离线包（`tkos-ontology-runtime-v0.6.0-linux-amd64.tar.gz`，包内源码提交 a38beae，`verify_bundle.py --load` 通过），做法同 `deploy/world-lab/README.md` 第 1 节与 8.5 节：包解在 `$LAB`，源码解到 `releases/v0.6.0`，五个镜像标签都是 `v0.6.0-amd64`（含三个基础镜像，`.env` 里五行一起改，改前备份 `.env.bak-<日期>`）。其余照第 9.5 节：旧目录 `down -v`、删 `out`、`out-smoke`，`private/` 带属主复制过去，`start-offline.sh`，供给沿用主机上的 `spec.json`（真名）与 `spec-smoke.json`。踩到一个坑：`sudo mkdir` 建出的 `private/` 属 root、权限 700，部署用户进不去，`start-offline.sh` 报「missing private secret file」，要 `sudo chown <部署用户> private/`，文件本身仍是 `10001:0`、440。重建后：

- 实验 scope 的 `--probe-only` 本机口与域名都过（10 项）；冒烟 scope 的完整冒烟本机口通过、域名 83 项；本机检出对域名 `--mcp-cli` 92 项全过。
- 十月起点按五段播完（第四次代录，用户同意）：17 步全部提交，代录 8 步，代录说明 3 条；再跑一遍不做事。用天枢凭证读回 9 个对象（Company、Strategy、责任单元、两个长期目标、十月周期目标、三个 Mission）：长期目标已确认，Strategy、周期目标与 Mission 是草稿，责任单元带 `capability:05`，按外部引用能查回。Content Pact 新块与组件因此在主机实例上完成了播种与冒烟。
- `examples.py` 在冒烟 scope 上经域名跑完，准备到第 11 步与收尾全部通过（129 项），重新生成 `docs/world-v02-tianshu-examples.md`。
- 归档：tkos-secrets c8df814。**播种状态文件 `seed-eo-state.json` 没有存档**（推送前误删了本机克隆）：库里的数据完整，但不要用 `seed_eo.py` 重跑这个 scope（会多记代录说明）；下次重建后播种，每段跑完就把状态文件提交进 tkos-secrets。
- world-lab 全程 200；确认不回退后，主机上旧的 `world-02-24e6202-amd64` 两个镜像、`releases/world-02-24e6202`（含旧 `private/` 密钥副本）、旧构建产物目录与 `.env.bak-20260930` 已删，`docker images` 里不再有 24e6202。

2026-10-03，按 v0.6.1（#93 读面补齐：取子对象、取对象的 `referenced_by` 与 `supersedes`、责任人须持角色）**原地换镜像**，没有重建：v0.6.1 没有新迁移，做法同 `deploy/world-lab/README.md` 8.5 节——离线包解在 `$LAB`、`verify_bundle.py --load`，源码解到 `releases/v0.6.1`，`.env` 五个镜像标签改为 `v0.6.1-amd64`（改前备份 `.env.bak-20261003`），`private/` 以部署用户 `mkdir -m 700` 建好后用 `sudo cp -a` 从 `releases/v0.6.0` 复制，再用新目录的 `start-offline.sh`。数据卷、两个 scope、凭证与 `ids.json` 都不变。

- 换前换后用天枢凭证对实验 scope 的 9 个对象逐个读取对象、事件：去掉两个新键后 `business`、`records`、事件数完全一致。
- Company 的取子对象列出 Strategy 与公司级长期目标；三个 Mission 的 `business` 都有 `referenced_by` 与 `supersedes`。
- 实验 scope 的 `--probe-only` 经域名通过；冒烟 scope 完整冒烟经域名 83 项、本机 `--mcp-cli` 92 项全过；`examples.py` 经域名 129 项全过，重新生成 `docs/world-v02-tianshu-examples.md`（构建提交 d4ed957）。
- world-lab 全程 200。tkos-secrets 的 `compose.env` 同步为新镜像标签。

2026-10-08，按第 12 节给实验 scope 加主体（#115），没有重建、没有换镜像：三份文件拷进 `releases/v0.6.1/deploy/world-02/`（与仓库 95d0dd2 逐字节一致，`provision.py` 也一致），追加 `ceo-codex`（CEO 的 Codex，只在公司域持 AGENT）并签 90 天凭证。改前的 `ids.json` 备份为 `$LAB/ids.json.bak-20261008`，输出目录的属主跑完还原。

- `ids.json` 由 6 个主体变为 7 个，原有主体与凭证不变。
- `--probe-only` 本机口 7 枚凭证全过；用新凭证列对象 200，读到实验 scope 的 9 个对象。
- 归档：tkos-secrets ca3a8e7（新的 `ids.json`、`add-20261008.json`、`ceo-codex.token`）。

第 13 节，2026-10-08 本机隔离验收栈（`tests/test_world_02_add_domains.py`）：供给一个随机 scope、给它的两个域装好策略，再按样例加 Agents 与 Method。域与角色入库，`ids.json` 追加，待装清单正好是两个新域，策略与 E&O 的相同；装策略之前 CEO 在新域建对象被拒（FORBIDDEN），装上之后放行；重跑库与 `ids.json` 不变、待装清单为空；新域接着用 `add_principals.py` 加主体可行。主机上的运行见下文 2026-10-09 记录。

第 14 节，2026-10-09 本机隔离验收栈（`tests/test_world_02_change_roles.py`）：供给一个随机 scope 并装好策略，按样例换 E&O 的 DOMAIN_DRI。换之前 `eo-dri` 能承诺周期目标、`eo-owner` 不能，换之后反过来；旧指派停用并记了结束时间、没有删，只多一条新指派，`auth_epoch` 前进 1；重跑库、`auth_epoch` 与 `ids.json` 都不变；`ids.json` 记的指派在库里已停用时整份拒绝。主机上的运行见下文 2026-10-09 记录。

2026-10-09，按第 14、13、12 节在实验 scope 上依次跑了 `change-roles.sh`、`add-domains.sh`、`add-principals.sh`（#117 的工具，ec9c7bd），没有重建、没有换镜像：六份新文件拷进 `releases/v0.6.1/deploy/world-02/`（与仓库逐字节一致，`provision.py` 也一致）；改前的 `ids.json` 与 `spec.json` 备份为 `*.bak-20261009`，输出目录的属主跑完还原。

- 角色：`eo-owner` 在 E&O 加 DOMAIN_DRI，不撤 `eo-dri` 的，两人都持 DOMAIN_DRI、OWNER、IC；主机的 `spec.json` 照改。
- 加域：`agents`、`method` 两个能力域，激活策略各装一版；CEO 在两域持 CEO、在 `agents` 另持 DOMAIN_DRI，天枢两域持 AGENT。
- 加主体：7 个（Method 的 DRI、Agents 的两位 Mission Owner，以及 4 个各在本域持 AGENT 的 Agent），各签 90 天凭证。
- 两个新工具重跑都没有改动、待装策略为空；`--probe-only` 本机口 14 个主体全过。
- 归档：tkos-secrets 3aaa898。

之后经 HTTP 照 10 月战场图录入两个新域的结构：Strategy 责任结构加两个条目、两个责任单元、两个六个月目标并确认、两个 10 月目标（草稿），由 E&O DRI 代 CEO 录入并记代录说明。一次性脚本与状态文件含内部材料，只归档在 tkos-secrets（cc80d52），不进仓库。

未验证：并发写下的外部引用唯一性；大数据量下列对象的性能；天枢凭这三条委托实际代记；换 DRI 后天枢按新 DRI 的委托代记门（第 14 节，推断）。


2026-10-09 下午，按第 12 节再加 1 个 Agent：E&O DRI 的 Claude Code，只在 E&O 域持 AGENT，签 90 天凭证，给每日进展 skill（`skills/tkos-world-daily`）写本人的日进展用。主机上的三份工具与仓库逐字节一致；改前的 `ids.json` 备份为 `$LAB/ids.json.bak-20261009b`，输出目录的属主跑完还原；`--probe-only` 本机口 15 个主体全过。归档：tkos-secrets b476bf9（新的 `ids.json`、追加清单与新凭证）。

2026-10-09 傍晚，按第 13、12 节再加三个能力域与 6 个主体，没有重建、没有换镜像：ModelHub（07）、Talent & Organization（08）、Finance, Compliance & Operations（09），CEO 三域持 CEO、天枢三域持 AGENT；三位域 DRI 各在本域持 DOMAIN_DRI、OWNER、IC，另有 3 个各在本域持 AGENT 的 Agent，各签 90 天凭证。主机上的工具与仓库逐字节一致；改前的 `ids.json` 备份为 `$LAB/ids.json.bak-20261009c`，输出目录的属主跑完还原。

- 第一次跑 `add-domains.sh` 在提交之后失败：`add_domains.py` 写 `activation-pending.txt` 时，上一次运行留下的同名文件属部署用户，一次性容器（uid 10001）覆盖不了。域与角色已提交、`ids.json` 已换，三个新域的激活策略没装。删掉那个空的旧文件后重跑：域跳过，只装了三份策略。以后在这台主机上重跑第 12、13 节的脚本，先 `sudo chown -R 10001 $LAB/out`。
- `--probe-only` 本机口 21 个主体全过；三个新 Agent 写快照只能落在本域的周期目标上（只 prepare：本域 200，别的域 403）。
- 之后经 HTTP 照 10 月战场图录入三个域的结构：Strategy 责任结构加三个条目、三个责任单元（带天枢的能力域编码 07、08、09）、三个六个月目标与三个 10 月目标，都是草稿，由 E&O DRI 代 CEO 录入并记代录说明。门不代做：六个月目标待 CEO 确认，10 月目标待各域 DRI 承诺。一次性脚本与状态文件只归档在 tkos-secrets。
- 归档：tkos-secrets 2740b04（新的 `ids.json`、两份追加清单、6 枚新凭证、录入脚本与状态文件）。

第 15 节，2026-10-12 本机隔离验收栈（#145）：`acceptance/method_v05/database.py` 新建一个库并升级到本分支源码，用 0.2 验收夹具供给 scope 与合成身份（CEO、单元 DRI、Mission Owner、Agent、IC）、装 0.2，起真 API。按 `seed-eo-2026-10.json` 建出与 world 同形的 E&O 主干，周期目标承诺、确认后，Mission 承诺、确认，进入已成立。然后 Agent 写一条带候选的快照（改一条验收标准），`gate.py show` 列出「当前 / 候选」，Mission Owner 用 `gate.py commit --from-snapshot` 开轮，RU DRI 用 `gate.py confirm --accept` 接受，Agent 读到新版本，并能对照旧版本说出改了哪个组件。22 项全过：

- 开轮后正式内容和版本不变、`business.round` 带着候选；快照读回标明未经确认。
- 写回后版本加一，`supersedes` 指向旧修订，生效指针移到新修订；事件依次是 Agent 快照、本人承诺（`content.refs` 指向快照材料块）、RU DRI 确认；取上下文读到新文字。
- 父目标未确认时承诺 Mission，被拒（`INVALID_STATE`）。
- Agent 调门动作、IC 来确认，被拒（`FORBIDDEN`）。
- 一轮没结束又开一轮，被拒（`INVALID_STATE`）。
- 同一幂等键原样重发，拿回原回执、事件不多；换内容重发，被拒（`IDEMPOTENCY_CONFLICT`）。
- 候选针对旧版本，门脚本本地拒绝；旧目标在提交入口被拒（`STALE_DEPENDENCY` / `VERSION_CONFLICT`）。
- 候选带活动块，被拒（`INVALID_REQUEST`）。
- 第二轮由 RU DRI 退回：本轮作废，正式内容不变。

未验证：在 world 上真跑（要等 E&O 10 月目标确认、Mission 成立）；Windows 上运行。

2026-10-12 晚，按 v0.6.3（#150 `tkos-world update`、#148 看板拆除、#149 两个 world skill 写引用取修订序号）**原地换镜像**，没有重建：v0.6.3 没有新迁移，做法同 2026-10-03——离线包解在 `$LAB`、`verify_bundle.py --load`，源码解到 `releases/v0.6.3`，`.env` 五个镜像标签改为 `v0.6.3-amd64`（改前备份 `.env.bak-20261012`），`private/` 以部署用户 `mkdir -m 700` 建好后用 `sudo cp -a` 从 `releases/v0.6.1` 复制，再用新目录的 `start-offline.sh`（19:04:15 开始，19:04:38 四个容器都 healthy）。数据卷、四个 scope、凭证与 `ids.json` 都不变。

- 换前备份 `backups/world-02-20261012T110322Z`（导出前后指纹一致，79 张表），本机另存一份。
- 换前换后用天枢凭证列出实验 scope 的全部 51 个对象，逐个读取对象与事件取摘要：完全一致。
- 实验、冒烟、演示、测试四个 scope 的 `--probe-only` 本机口全过。
- `GET /v1/world/client` 本机口（天枢凭证）与经域名（E&O DRI 的 Claude Code 凭证）都给出 0.6.3 的 wheel，sha256 与 Release 附件一致，wheel 里带两个 skill；不带凭证 401。`/v1/health` 经域名 200。
- 离线包、解包目录与 Release 的 `SHA256SUMS` 留在 `$LAB`；确认不回退后再删它们、`releases/v0.6.1` 与五个 `v0.6.1-amd64` 镜像。回滚：`.env.bak-20261012` 拷回 `.env`，再用 `releases/v0.6.1` 的 `start-offline.sh`（没有迁移，库不用回退）。
- 归档：tkos-secrets 71572b6（`compose.env` 五个镜像标签，与主机 `.env` 逐字节一致；README 的当前版本）。

未验证：同事机器上的第一次升级（`docs/world-onboarding.md` 第十节那一行；Mac 的写法只对本地服务端到端跑过，Windows 没跑过）。

第 14.5 节，2026-10-14 本机隔离验收栈：四个脚本的连库用例（`-m owner`）15 项全过，其中两条是新加的。一条给新主体一个 12 秒后到期的 CEO：到期前鉴权认它，到期后没撤也不再认。另一条用 `change_roles.py` 加带到期的角色：到期后照样能撤，`valid_to` 不动。端到端用真 API，驱动脚本不入库，按需求给 5 分钟后到期的 CEO，17 项全过：
- 用 `add_principals.py` 加三个人：只持到期 CEO 的、到期 CEO 另加不到期 VERIFIER 的、不到期 CEO 的对照。
- 到期前三人都能在公司层建长期目标，「谁负责」列出三人。
- 到期后中间没撤：前两人同一请求在 prepare 与提交都是 FORBIDDEN，业务表不变；「谁负责」不再列出他们；对照照旧能建。只持到期 CEO 的那位读也是 403。
- 到期后用 `change_roles.py` 撤得掉，标「已到期」；重跑原来的追加清单整份拒绝。

没在主机上跑。

2026-10-15 上午，按 v0.7.0（tkos.world/0.3 锁版、#160 角色到期、#162 只读凭证与 whoami）**原地换镜像**，并把五个 scope 原地升级到 0.3（用户 10/15 定：升全部，天枢升完再告知）。主机脚本与清单不入库。

- 换前备份 `backups/world-02-20261015T021217Z`（导出前后指纹一致，79 张表），本机另存一份。
- 换镜像做法同 2026-10-12：离线包解在 `$LAB`、`verify_bundle.py --load`，源码解到 `releases/v0.7.0`，`.env` 五个镜像标签改为 `v0.7.0-amd64`（改前备份 `.env.bak-20261015`），`private/` 从 `releases/v0.6.3` 带属主复制，再用新目录的 `start-offline.sh`。不同的是这版带两条迁移：`start-offline.sh` 先 migrate 补 0040、0041，10:19:28 开始，10:19:51 四个容器都 healthy。
- 换前换后用 Agent 凭证读五个 scope 的全部对象（实验 102、冒烟 58、测试 3、演示 13、正式 0），逐个取对象与事件的摘要：完全一致。迁移 35 个（head 0041），51 张 gov 表都是 ENABLE+FORCE RLS；五个 scope 的 `--probe-only` 全过；客户端接口给出 0.7.0 的 wheel，sha256 与 Release 附件一致，不带凭证 401；`/v1/whoami` 200；经域名 `openapi.json` 是 0.7.0、`/v1/health` 200。
- 升级：再备份 `backups/world-02-20261015T022310Z` 后，用 `tkos-governed-control upgrade-world` 依次升测试、演示、正式、冒烟、实验（10:25:15–10:25:25，一个 scope 一个事务）。每个先干跑，真跑前再干跑一次、与看过的比，真跑的计数与干跑一致。五个 scope 都没有对象改变状态，没有进行中的一轮与形成期候选，`not_rebound` 都是 0。控制面在一次性的 migrate 容器里跑，owner 口令只在容器环境里，不进主机上的命令行。
- 升级后：每个对象列对象与取对象都是 0.3，生命周期与干跑映射一致；冒烟 scope 按 0.2 prepare 记外部事件得 409 `PROTOCOL_WRITE_DISABLED`，按 0.3 prepare 得 200（prepare 不写库）。
- 回滚边界：迁移跑过之后，v0.6.3 的 migrate 见到它不认识的已应用迁移会拒绝启动，以前「`.env.bak` 拷回 + 旧目录 `start-offline.sh`」的回滚不再成立；scope 升级也不可逆。出问题只能先停写，再整库恢复上面两份备份之一：连带全部 scope，要另行批准，没演练过。
- 主机上留着：v0.7.0 的包与解包目录、`SHA256SUMS-v0.7.0`、`.env.bak-20261015`、`releases/v0.6.3` 与五个 `v0.6.3-amd64` 镜像、会话目录 `host-session-20261015-v070`。确认不回退后再删，删前问用户。
- 门脚本与代录脚本已随 #182 跟随对象与 scope 的版本，升级后照常用；协调员的主检出要同步到含 #182 的 main，`.venv` 同步到 0.7.0（代录脚本的本地校验要求与服务端同版本）。

#178（部署工具认 0.3），2026-10-15 本机隔离验收栈，API 用 v0.7.0 的服务源码（与 27ed031 的 `src/` 相同），供给与安装照第 4–5 节（`provision.py` 加控制面同样的几条命令），驱动脚本不入库：

- 冒烟：按 0.2 供给的冒烟 scope 完整冒烟 95 项全过，第二遍带 `--mcp-cli`（`auto` 认出 0.2）94 项全过；照第 17 节干跑、真跑（18 个对象，计数一致），升级后按 0.3 完整冒烟带 `--mcp-cli` 92 项全过（沿用 0.2 建的骨架）。直接按 0.3 供给的冒烟 scope 完整冒烟带 `--mcp-cli` 102 项全过。给的 `--contract-version` 与 scope 不一致时在写入之前 FAIL。
- 示例：升级后的冒烟 scope 上 0.3 的十三步与准备、收尾全过（151 项），生成 `docs/world-v03-tianshu-examples.md`；直接按 0.3 供给的 scope 上同样全过；按 0.2 供给的 scope 上 0.2 的示例全过，文档的标题、各节说明与请求行和 `docs/world-v02-tianshu-examples.md` 逐行相同，只差提交、运行标记与时刻。
- 播种：直接按 0.3 供给的实验形态 scope 上按第 11 节五段播完十月起点（第一段 scope 里还没有对象，取 `ids.json` 记的 0.3，之后取对象绑定的版本）：17 步、代录 8 步、代录说明 3 条，再跑一遍不做事，同 0.2。
- 加域：连库用例（`-m owner`）8 项全过，其中 3 条是新加的：升级过的 scope 加域，新域的策略与升级命令给 E&O 装的同形（只有 notes 不同）、写明 0.3，装上之前新域什么都不放行，装上之后 CEO 能记确认完成、不能记验收通过，`ids.json` 记的版本不变；直接按 0.3 供给的 scope 与升级过的 scope 比，创建策略（除 notes）、0.3 支持登记、各域激活策略（除 notes）与 0.3 的 profile 都相同；0.2 的 scope 加域，策略文件与供给时给 E&O 的逐字节相同（只换域键）。
- 两个脚本用假的 docker 跑（`tests/test_world_02_deploy.py`）：按 0.3 装的是 0.3 的 profile、契约、登记与支持登记；`ids.json` 记的版本或库里的默认契约与这次要装的不一致都停下，一条安装都不发；按 0.2 重跑时发出的命令与以前逐条相同，只在第 5 步开头多一次 `status`。加域按策略文件里的版本写原因。
- 第 17 节演练：新建一个库（`acceptance/method_v05/database.py`），用 v0.6.3（9f55eb7）的迁移、工具与 API 供给两个 scope（一个空的实验形态、一个冒烟形态），冒烟 scope 跑完 0.2 完整冒烟，再推出三个会被映射的状态（Task 已交付、Task 调整中、Agent 交付待验收的 Activity），共 15 个对象。然后：第 1 步整库备份，导出前后指纹一致（80 张表）；第 2 步只演练了迁移：本分支的 migrate 补上 0040、0041、按发布规则收紧授权，v0.6.3 的 migrate 随即拒绝启动（「已应用的迁移文件不见了：0040_credential_access_level.sql, 0041_world_v03.sql」）；第 3 步两个 scope 干跑（空的 0 个对象；冒烟的 15 个，映射 3 个）；第 4 步再备份；第 5 步再干跑与看过的一致，真跑计数与干跑一致；第 6 步 15 个对象逐个都是 0.3、生命周期与映射一致、3 个带 `upgraded_from`，按 0.2 prepare 409 `PROTOCOL_WRITE_DISABLED`、按 0.3 prepare 200；第 7 步空 scope 探活、冒烟 scope 完整冒烟带 `--mcp-cli` 92 项全过。另把第二份备份 `pg_restore` 进一个新库，内容指纹与备份前相同。
- 第 17 节的 `ctl()` 用假的 docker 核过参数原样传进容器、`MIGRATION_DATABASE_URL` 在容器里取自 `DATABASE_URL`。

未验证：主机上没跑，主机的脚本还没换；第 1 步的命令在本机是对隔离栈的 postgres 容器用 `docker exec` 跑的（与 `docker compose exec` 同一件事），第 2 步的换镜像本身（离线包、`start-offline.sh`）与第 3、5 步的 `docker compose run` 没跑，控制面命令是在本机直接调的；整库恢复只恢复进同一个实例里的另一个库，没有演练恢复到 compose 的卷、也没有演练恢复后服务起来。

2026-10-15 上午，按第 14.6 节把拆解产品身份 `m2-product`（实验 scope）换成只读凭证：用控制面另签一枚 90 天只读凭证（`issue-credential … --read-only`，到 2027-01-13），原来那枚完整权限的凭证从没交付过，11:50 吊销。主机 `out/m2-product.token` 换成新的，旧文件加后缀 `.revoked-20261015` 留着；`ids.json` 不变。归档：tkos-secrets cc74356。

2026-10-15 中午，按第 17 节末把主机 `releases/v0.7.0/deploy/world-02/` 下的 `provision.py`、`add_domains.py`、`provision-and-install.sh`、`add-domains.sh`、`smoke.py` 换成含 #178 的版本（1f9f8c5），原文件留作 `.bak-20261015`。核对：

- 与仓库的哈希一致；v0.7.0 的容器里能导入，0.3 的激活策略与 `upgrade-world` 装的相同。
- 版本护栏读到五个 scope 的默认契约都是 0.3。`ids.json` 记的是供给时的 0.2，所以在这五个 scope 上重跑第 5 步会被拦下。
- 五个 scope 探活通过。`add_principals.py`、`change_roles.py` 没变，没换。

2026-10-15 傍晚，按第 13、12 节与第 14.6 节在实验 scope 上开一个只读服务身份，给 Nexus（Co-Agent 机器人）读取用，没有换镜像：

- 先备份 `backups/world-02-20261015T104856Z`，指纹一致。
- 加读取专用域 `nexus-read`（不放对象，策略按 0.3 装），加主体 `nexus-reader`（agent，只在 `nexus-read` 持 AGENT，清单标 `read_only`）。v0.7.0 的 `add-principals.sh` 直接签 90 天只读凭证（到 2027-01-13），没有签过完整权限的凭证。
- 核对：主机本地与经域名各一次，whoami 是本主体、只读，列对象 200，prepare 403 `READ_ONLY_CREDENTIAL`；探活通过。按分区限读要等 #163，现在拿到这枚凭证就能读整个实验 scope。
- 归档：tkos-secrets b963a78。

2026-10-19 傍晚，按第 6.5 节加不带版本号的地址 `world.example.com`，没有重启容器：

- DNS 的 A 记录由用户在火山 DNS 加，公共 DNS（223.5.5.5、8.8.8.8）与权威服务器都返回 203.0.113.10。
- 预检：`nginx -t` 通过；主机上的 `world-02.conf` 与仓库一致（sha256 `3e407893…`）；新名字原来没配过；certbot 的定时器与 webroot 都在。
- 换配置：备份为 `sites-available/world-02.conf.bak-20261019`；先装只多新名字 80 段的那一版，新名字的 80 端口随即改为 301 到 https；签证书，演练后真签，ecdsa，到期 2027-01-17；再装带 443 段的这一版，即本目录的 `nginx/world-02.conf`（sha256 `95f49167…`）。两次都是 `nginx -t` 过了才 reload。
- 核对：两个名字各自的证书对，`/v1/health` 200，同一枚凭证 `/v1/whoami` 得到同一个主体，空请求体的 prepare 得 422（POST 直达服务，没有跳转）；不钉 IP、经系统 DNS 访问新地址也是 200。新证书续期演练成功；world 的证书到期日不变（2026-12-27）。

2026-10-19 晚，按第 14.6 节把天枢读取身份 `tianshu-reader`（实验 scope）换成只读凭证，没有换镜像：

- 先备份 `backups/world-02-20261019T113714Z`，指纹一致。
- 用控制面另签一枚 90 天只读凭证（`issue-credential … --read-only`，到 2027-01-17）。核对：whoami 是本主体、只读，列对象 200，prepare 403 `READ_ONLY_CREDENTIAL`。
- 19:37 吊销原来那枚 10/14 签的完整权限凭证，之后用它查 whoami 得 401。
- 主机 `out/tianshu-reader.token` 换成新的，旧文件加后缀 `.revoked-20261019` 留着；`ids.json` 不变。归档：tkos-secrets 4a76b27。
- 天枢 10/20 回报：用新凭证在两个地址查 whoami，都是只读。

2026-10-20 上午，吊销实验 scope 里 `m2-decoding` 的凭证，没有换镜像：

- 这个身份是 10/14 给拆解试用开的。签发时还没有只读凭证，那枚是完整权限。线上拆解产品已改用只读的 `m2-product`，它没人在用。
- 先备份 `backups/world-02-20261020T021809Z`，指纹一致。
- 10:18 用控制面 `revoke-credential` 吊销它唯一的一枚凭证，再列一次核对，没有未吊销的。之后在主机上用 `out/m2-decoding.token` 查 whoami 得 401。
- 旧文件加后缀 `.revoked-20261020` 留着。主体与角色都没动，`ids.json` 不变；这枚凭证从没进过 tkos-secrets。

2026-10-20 上午，按第 12 节与第 14.5 节在正式 scope（tenant `example-world-02-group`，10/14 建，建立记录在 tkos-secrets 的 `formal/`；10/15 升到 0.3 时还没有对象）加一个带到期角色的代录身份，再用它预装第 1 批对象，没有换镜像：

- 先备份 `backups/world-02-20261020T031434Z`，指纹一致（79 张表）。
- 加主体：E&O DRI 本人的代录身份「TK 代录（E&O）」（人），四个分区都持 CEO，都到 2026-10-22 00:00（北京时间）失效，签 90 天凭证。改前的 `ids.json` 备份为 `out-formal/ids.json.bak-20261020T031446Z`。
- 这枚凭证只留在主机 `out-formal/`（600），不进 tkos-secrets：它在四个分区持 CEO，而 tkos-secrets 有几位同事能读；角色失效后它什么也做不了。角色到期不顺延；第 2 批延后，到时另开临时角色。
- 预装：用一次性脚本（不入库）按对接方给的迁移包（sha256 `43a7450f…`）第 1 批建 13 个对象：Company、Strategy、三个战场单元、三个长期目标、五个周期目标，带门的都是草稿。每个对象补一条代录说明，写明替谁录、待谁复核（都写职责名），来源写迁移包的标题、版本与哈希前缀。门一个不做；包里的第 1b 批（要几位负责人先确认）与第 2 批（要先上传两份材料）没跑。
- 核对：干跑没有阻断，包里写的分区与主体 id 与 `ids.json` 一致；26 个写入（13 个建对象、13 条代录说明）都提交；逐个读回，都是 0.3、版本 1，scope 里正好 13 个对象。
- 副作用（隔离栈演练实测，主机上没另核）：代录身份持 CEO 期间，Company、Strategy、三个长期目标的「谁负责」里会多列出它；角色到期或撤掉后不再列。
- 归档：tkos-secrets 9a86c94（新的 `ids.json` 与追加清单）。

2026-10-20 中午，按第 13、12 节与第 14.6 节在实验 scope 上开一个只读身份，给「产品研究员」会话（E&O DRI 本机的 Claude 会话）读取用，没有换镜像：

- 先备份 `backups/world-02-20261020T044411Z`，指纹一致（79 张表），本机另存一份。
- 加读取专用域 `product-read`（不放对象，策略按 0.3 装），加主体 `product-researcher`（agent，只在 `product-read` 持 AGENT，清单标 `read_only`）。v0.7.0 的 `add-principals.sh` 直接签 90 天只读凭证（到 2027-01-18），没有签过完整权限的凭证。主机 `$SRC` 里的六个脚本与 main（1f9f8c5）逐字相同，没有换。
- 核对：主机本地与经域名各一次，whoami 是本主体、只读；列对象 200，条数（124）与 E&O DRI 的 Agent 身份读到的一致；带合法请求体的 prepare 403 `READ_ONLY_CREDENTIAL`（空请求体先被模式校验拒成 422，只读拒绝在其后）。探活：`smoke.py --probe-only` 对 `out/` 跑会因 10/20 上午吊销的 `m2-decoding` 没有凭证文件而停（它要求 `ids.json` 里每个主体都有凭证文件），改在临时目录里去掉它跑，其余 26 个主体含新主体全部 PASS，临时目录随即删除。
- 凭证放进 E&O DRI 本机的 `~/.tkos-product/`（600），只给那个会话经命令行读，不配进 MCP；归档：tkos-secrets 623222e。主机 `spec.json` 没动。

2026-10-20 下午（14:00–14:04），上主机一趟：只读核限流与本体镜像，再给演示 scope 续签两枚凭证，没有换镜像：

- 先备份 `backups/world-02-20261020T060250Z`，指纹一致（79 张表，51 张治理表都是 RLS 启用并强制）。
- 限流（实测）：world 没有任何限流。主机 Nginx 的 25 个配置文件里只有一个限流区，只用在另外三个站点的 location 里，没有 http 级的 `limit_req`；world 的站点配置里没有 `limit_`，sha256 仍是 `95f49167…`，与本目录一致。防火墙对 80、443 是普通放行，fail2ban 只管 SSH；应用侧也没有限流。
- 镜像（实测）：world 用的是五个 `v0.7.0-amd64`；postgres、minio、minio-mc 各是一个镜像挂着 v0.3.0–v0.7.0 五个标签，删旧标签不省空间。world-lab 10/8 停了，四个容器还在（已停），runtime、worker 用 v0.5.0，所以 v0.5.0 仍算在用；world-lab 先不动（用户定）。`releases/` 下有 v0.6.1、v0.6.3、v0.7.0 三个目录。
- 空间：数据盘 `/srv/app` 用了 14G/196G。但这台主机的 Docker 用 containerd 存镜像，镜像在系统盘 `/var/lib/containerd`（据主机共用方说，没核），看镜像占用要看系统盘。
- 续签：演示 scope 的 `demo-tianshu`、`demo-ceo` 各用控制面另签一枚 90 天完整权限凭证（`issue-credential`，到 2027-01-18 14:03）。签之前先用 `demo-tianshu` 的旧凭证查 whoami，在线核到它在五个分区都持 AGENT。旧凭证不吊销，10/31 17:46 照常到期；主机 `out-demo/` 里的两个文件换成新的，旧的加后缀 `.until-20261031` 留着。演示 scope 其余四枚没续，仍是 10/31 到期。
- 核对：每个键两枚未吊销；探活通过；本机经域名查 whoami，两枚新凭证都是完整权限、到期在 89 天以后、角色都在，列对象 200。
- 归档：tkos-secrets b8de0a1。
- 14:15 主机共用方按标签删了一批没有容器在用的镜像，其中有 runtime、worker 的 v0.6.3、v0.6.1 与 9/7 的旧生产版（用户定不回退到 v0.6.3）；offline 三个镜像的全部标签与 v0.5.0、v0.7.0 没动。这不是我们的操作，删后没上主机核容器（用户定不核），14:17 经域名的健康检查通过。上面 10/12、10/15 两条记录里「确认不回退后再删」的 runtime、worker 镜像由此已经没了。

2026-10-20 下午，在演示 scope 登记一条演示用的委托，在本机经域名写入，不是主机操作：

- 委托人演示 CEO（`demo-ceo`，用当天续签的新凭证），受托方天枢服务主体（`demo-tianshu`）；族 gate、issue，不含 lifecycle；五个分区；到 2026-11-30 23:59（北京时间）。三位分区负责人没有登：代记时按委托人本人判权，只能代演示 CEO 本人能做的事。
- 先预检、给用户看过再登记：委托事件 `749d1a19…`，回执 `7d2ad057…`；读回 Company 上当前有效的委托就是这一条。

同日下午，按第 7.5 节在冒烟 scope 经域名跑 `examples.py`（scope 是 0.3）：

- 150 项检查全过（准备、第 1–13 节、收尾）；本次登记的四条委托末尾都撤了；骨架记录 `smoke-world-02.json` 没变，不用推回 tkos-secrets。
- 和仓库里那份（10/15 本机隔离栈）比：两份都是 57 个请求，请求行、返回码、返回体的键全部相同；列 Mission 多出冒烟 scope 以前留下的三个，是数据不同。接口没变，所以 `docs/world-v03-tianshu-examples.md` 不更新，这次生成的文档只交天枢。

2026-10-20 下午（16:05–16:06），再上主机一趟，用上午加的代录身份在正式 scope 预装第 2 批，没有换镜像：

- 来由：上午装第 1 批时，第 2 批要等对接方先上传两份材料，原说到时另开临时角色。对接方 15:29 说材料已经上传，请在代录身份失效前装上；所以就用这个身份装了，没有另开角色。
- 装之前核过：
  - 对接方 15:44 发来的四条完整 sha256，与迁移包（sha256 `43a7450f…`，第 1 批用的同一份）材料清单里的逐字相同；第 2 批引用的四个材料地址，`#sha256=` 后面也是这四个值。
  - 对接方 11:31 另发过一版包，与这一份只差第 1 批的 `load_state`（他回填的 13 个对象 id 与我们记的一致），第 2 批三步逐字相同。主机上的状态文件钉的是原来那份，照它装。
- 先备份 `backups/world-02-20261020T080540Z`，指纹一致（79 张表，51 张治理表都是 RLS 启用并强制）。
- 写入：用一次性脚本（不入库）照迁移包第 2 批写三步，主体都是同一个战场单元 `e4eb5e85`：
  - 会议事件 `72b22a9e…`：该单元 7/12 的业务战略与产品部署讨论会。纪要只有日期，发生时刻取 2026-07-12 00:00（北京时间）。带两个材料地址。
  - 复盘事件 `5f65184c…`（类别 review）：该单元的 9 月复盘，发生时刻 2026-10-08 13:59。带两个材料地址。
  - 单元快照 `cfdd91f5…`：unit_state，period 2026-09，as_of 2026-10-09 22:14:36，来源是上面那条复盘事件，未经确认。
  - 每步补一条代录说明（`5c1cf217…`、`32d80155…`、`19775740…`），写明替该单元负责人录、由其复核。
  - 纪要里的决定、行动项、待决问题已经写在会议事件的正文里。包里另附的结构化副本只供核对，没有另外写入。
- 脚本写之前先核：跑的是 v0.7.0；有比脚本新的备份；凭证与第 1 批状态文件都在，脚本与包的哈希对得上；第 1 批状态 13/13；whoami 是代录身份、完整权限，它在该单元分区的 CEO 离失效还有 1 天 7 小时 53 分。写之前该单元上有 2 条事件，没有快照。装之前在隔离栈演练过，10 项全过。
- 核对（代录身份只读）：两条事件的类别、发生时刻、正文、材料引用都与包一致；快照是该单元当前最新的一张；单元上的事件从 2 条变成 8 条（3 条写入、3 条代录说明）。两条事件读回标「迟记」：它们的发生时刻（7/12、10/8）比单元上已有的第 1 批代录说明早，属正常。
- 没做的：门一个不做；第 1b 批仍没跑；容器、Nginx、主体与角色都没动。包里的 `load_state` 留给对接方回填。
- 归档：tkos-secrets 不改，`ids.json` 没变；状态文件同第 1 批，只留在 E&O DRI 本机。代录身份的四条 CEO 照旧 10/22 00:00 失效，以后不再用它。

2026-10-20 下午（16:36），在演示 scope 再登一条修订委托，本机经域名写入，不是主机操作：

- 来由：对接方 16:26 要演练「一号位确认后，天枢按委托代修草稿期目标」，请演示 CEO 再登一条修订族的委托给天枢，范围、到期同下午那条（`749d1a19…`）。
- 委托人演示 CEO（`demo-ceo`），受托方天枢服务主体（`demo-tianshu`）；族只有 revise；五个分区；到 2026-11-30 23:59（北京时间）。先预检、给用户看过再登记：委托事件 `a1e2b879…`，回执 `5b75f8a6…`。
- 读回：Company 上当前有效的委托两条，`749d1a19…`（gate、issue）仍在，另一条是新登的 `a1e2b879…`（revise）。委托按族与分区取并集，新登的不顶掉旧的；代记时取覆盖该族与该域的最早一条，回执的 `on_behalf_of.delegation_event_id` 写明用的是哪一条。
- 「只管草稿期修订」是用法上的约定，委托写不进去：revise 族覆盖委托人在这五个分区能做的全部修订，按委托人的角色判权；有了正式内容的有门对象只能走门，这条照旧由服务端管。

2026-10-20 傍晚，按 v0.7.1（补丁版：MCP 兼容把参数写成字符串的客户端 #194、Windows 上 `update` 先查 exe #186、两个 skill 的调整）**原地换镜像**，没有迁移，scope 不动（用户 10/20 定「今天发，今晚就换」）。主机脚本与清单不入库。

- 换前备份 `backups/world-02-20261020T093139Z`（导出前后指纹一致，79 张表），本机另存一份。
- 换镜像做法同 2026-10-15：离线包解在 `$LAB`、`verify_bundle.py --load`（10 个文件、五个镜像），源码解到 `releases/v0.7.1`，`.env` 五个镜像标签改为 `v0.7.1-amd64`（改前备份 `.env.bak-20261020`），`private/` 从 `releases/v0.7.0` 带属主复制，再用新目录的 `start-offline.sh`。这版没有迁移要应用：17:57:39 开始，17:58:04 四个容器都 healthy。
- 换前换后用 Agent 凭证读五个 scope 的全部对象（实验 124、冒烟 65、测试 3、演示 13、正式 14），逐个取对象与事件的摘要：完全一致。迁移仍是 35 个（head 0041），51 张 gov 表都是 ENABLE+FORCE RLS；五个 scope 的 `--probe-only` 全过（51 个主体；实验 scope 的 `m2-decoding` 凭证已吊销、文件改了名，不探）；客户端接口给出 0.7.1 的 wheel，sha256 与 Release 附件一致（`bb6fd19e…`），不带凭证 401；`/v1/whoami` 200；两个域名的 `openapi.json` 都是 0.7.1、`/v1/health` 200。
- 回滚：这版没有迁移，把 `.env.bak-20261020` 拷回 `.env`，再用 `releases/v0.7.0` 的 `start-offline.sh` 即可；发版的升级验收实测过这条回退。
- 主机上留着：v0.7.1 的包与解包目录、`SHA256SUMS-v0.7.1`、`.env.bak-20261020`、会话目录 `host-session-20261020-v071`，以及回退要用的 `releases/v0.7.0` 与五个 `v0.7.0-amd64` 镜像。确认不回退后再删，删前问用户。
- 归档：tkos-secrets 9d184c6（`compose.env` 五个镜像标签、README 当前版本）。

2026-10-20 晚（20:40），按第 12 节在实验 scope 再加 1 个 Agent：Agents 一位 Mission Owner 的 Claude Code，没有换镜像：

- 来由：这位 Mission Owner 的日进展要从 Codex 换到 Claude Code 跑。两个客户端原来共用 Codex 身份的那枚凭证，换过去以后本体里的记录人会对不上，所以给 Claude Code 单签一枚。
- 先备份 `backups/world-02-20261020T124012Z`，指纹一致（79 张表，51 张治理表都是 RLS 启用并强制），本机另存一份。
- 加主体：只在 `agents` 域持 AGENT，与这位 Mission Owner 已有的 Codex 身份同形（脚本动手前先核过 Codex 身份确实只持这一项）。用 `releases/v0.7.1` 里的 `add-principals.sh`，签 90 天完整权限凭证（与 Codex 那枚同级），到 2027-01-18 20:40（北京时间）。改前的 `ids.json` 在 `$LAB` 留了备份，输出目录的属主跑完还原。主机脚本与清单不入库。
- 核对：主体从 27 个变成 28 个，`ids.json` 只多这一项；新凭证查 whoami 是 Agent、完整权限、只在 `agents` 持 AGENT；列对象 200。
- 没动：Codex 那枚凭证（由这位 Mission Owner 自己停掉 Codex 上的日进展）、profile 与策略、容器、Nginx。
- 归档：tkos-secrets d29cb01（新的 `ids.json`、追加清单与新凭证）。

2026-10-21 上午，按 v0.8.0（锁版契约之外的两个读接口：事件检索 #201、等我记的门 #204；人用的门命令 `tkos-gate` #218）**原地换镜像**，没有迁移，scope 不动。主机脚本与清单不入库。

- 换前备份 `backups/world-02-20261021T032815Z`（导出前后指纹一致，79 张表），本机另存一份。
- 换镜像做法同 2026-10-20：
  - 源码解到 `releases/v0.8.0`；
  - `.env` 五个镜像标签改为 `v0.8.0-amd64`，改前备份 `.env.bak-20261021`；
  - `private/` 从 `releases/v0.7.1` 带属主复制，再用新目录的 `start-offline.sh`。
  - 没有迁移要应用：11:29:01 开始，11:29:26 四个容器都 healthy。
- 核对：
  - 换前换后读五个 scope 的全部对象（实验 160、冒烟 65、测试 3、演示 13、正式 14），逐个比摘要：完全一致；
  - 迁移仍是 35 个（head 0041），51 张 gov 表都是 ENABLE+FORCE RLS；
  - 五个 scope 的 `--probe-only` 全过（实验 scope 已吊销的 `m2-decoding` 不探）；
  - 客户端接口给出 0.8.0 的 wheel，sha256 与 Release 附件一致（`ef8d6904…`），不带凭证 401；`/v1/whoami` 200。
- 回滚：把 `.env.bak-20261021` 拷回 `.env`，再用 `releases/v0.7.1` 的 `start-offline.sh`。
- 归档：tkos-secrets 8f18671（`compose.env` 五个镜像标签、README 当前版本）。

2026-10-21 傍晚（17:47–18:02），按 v0.8.2（一人一枚人凭证，ADR-0016）**原地换镜像，并重签实验 scope 里 CEO 以外 9 个人主体的人凭证**（用户定「换镜像，加重签 9 个」；CEO 的凭证另一趟重签）。主机脚本与清单不入库。

- 换前备份 `backups/world-02-20261021T095631Z`（指纹一致，79 张表），本机另存一份。
- 换镜像做法同上午：
  - 源码解到 `releases/v0.8.2`；
  - `.env` 改前备份为 `.env.bak-20261021-v080`。上午那份 `.env.bak-20261021` 是回 v0.7.1 用的，不覆盖；
  - `private/` 从 `releases/v0.8.0` 复制。
  - 17:57:11 开始，17:57:35 四个容器都 healthy。
- 核对：
  - 五个 scope 换前换后逐对象一致（163、65、3、13、14）；
  - 迁移 35 个，51 张表都是 RLS 强制；
  - 探活全过；
  - 客户端 0.8.2，wheel 与 Release 附件一致（`1cdc3ea2…`），不带凭证 401，whoami 200；
  - 两个域名的 `openapi.json` 都是 0.8.2。
- 重签前再备份 `backups/world-02-20261021T095924Z`（指纹一致），本机另存一份。
- 重签（17:59:43–18:00:47）：
  - 9 个人主体各签一枚完整权限、90 天的新人凭证，到 2027-01-19 18:00（北京时间）。逐个核过 whoami 是本人、人主体、完整权限，列对象 200。
  - 再吊销他们原有的全部人凭证：旧文件查 whoami 都是 401，改名为 `<键>.token.revoked-20261021` 留着。
  - 最后列凭证，每人未吊销的正好一枚；探活通过。
  - Agent 凭证、委托、角色都没动。
- 新凭证的去向：
  - 先拉回 E&O DRI 本机的交接目录（700/600），哈希与主机一致；随后删掉主机上的副本（用户点头）。18:02 关 SSH。
  - 七位同事的那枚，由用户以文件经飞书单聊发给本人，对方存好后撤回（10/21 定的发法）。
  - E&O DRI 与代录身份的两枚，换进协调员的代录目录。
- 归档：tkos-secrets ee147ff：
  - `compose.env` 五个镜像标签，与主机 `.env` 逐字节一致；
  - 删掉这 9 个人的旧凭证文件，删前逐个核过 401；`ceo.token` 留着；
  - 另记一份不含凭证的清单 `reissue-humans-20261021.json`；
  - README 当前版本。
- 回滚（只回镜像）：把 `.env.bak-20261021-v080` 拷回 `.env`，再用 `releases/v0.8.0` 的 `start-offline.sh`。吊销不可撤回；凭证在库里，回到哪一版都认。

2026-10-21 晚（19:32–19:34），按 v0.8.3（只改客户端：MCP 修订说明写清谁能改、`update` 碰到 401 换下一枚凭证，#234）**原地换镜像**，没有迁移，没动凭证（用户定「发完就换」）。主机脚本与清单不入库。

- 换前备份 `backups/world-02-20261021T113228Z`（指纹一致，79 张表）。本机另存一份，按它自带的 `SHA256SUMS` 核过。
- 换镜像：
  - 源码解到 `releases/v0.8.3`；
  - `.env` 改前备份为 `.env.bak-20261021-v082`；
  - `private/` 从 `releases/v0.8.2` 复制。
  - 19:33:05 开始，19:33:30 四个容器都 healthy。
- 核对：
  - 五个 scope 换前换后逐对象一致（170、65、3、13、14）；
  - 迁移 35 个，51 张表都是 RLS 强制；
  - 探活全过。实验 scope 里没有凭证文件的 10 个主体不探：上一趟重签的 9 个人，以及已吊销的 `m2-decoding`；
  - 客户端 0.8.3，wheel 与 Release 附件一致（`66250904…`），不带凭证 401，whoami 200；
  - 两个域名的 `openapi.json` 都是 0.8.3，`/v1/health` 200。
- 回滚：把 `.env.bak-20261021-v082` 拷回 `.env`，再用 `releases/v0.8.2` 的 `start-offline.sh`。发版的升级验收实测过这条回退。
- 主机上留着：
  - 这几趟的包与解包目录、`SHA256SUMS-*`、三份 `.env.bak-20261021*`、会话目录；
  - 回退要用的 `releases/v0.8.2` 与五个 `v0.8.2-amd64` 镜像。
  - 确认不回退后再删，删前问用户。
- 归档：tkos-secrets 1f5a67d（`compose.env` 五个镜像标签与主机 `.env` 逐字节一致，README 当前版本）。

2026-10-22 下午（15:28–15:33），上主机一趟：给 #245 取证（只读），再按第 13、12 节与第 14.6 节在实验 scope 上给「本体管家」会话开一个只读身份，没有换镜像：

- 取证（只读）：
  - 访问日志：Nginx 全局 `access_log /var/log/nginx/access.log`，没有 `log_format`，即默认 combined（不记 Host 与请求体）；logrotate 按天轮转、留 14 份，覆盖 10/08 到 10/22。日志是 `www-data:adm` 640，经 `sudo -n` 读，只出按路径前缀与状态码段的汇总。
  - 库：在 postgres 容器里用它自己的管理员身份跑只读 SQL（会话与事务都只读），回执按写入时刻生效的协议绑定分，world 事件按契约版本分。
  - 结果贴在 #245：五个 scope 的写入全是 world；legacy 0.2、Contract-A、A2、A3、Method 零写入。读取里 Method、叙述、Clark 适配零次；通用读面、看板、工作台只有 10/10 前后零星几次；Workspace 的 `/v1/identity` 到 10/21 还有 50 次。
- 先备份 `backups/world-02-20261022T072924Z`，指纹一致（80 张表），本机另存一份。10/20 那份表清单是 79 张，差的是 `runtime_worker_heartbeats`，这张表 0015 就有。
- 加读取专用域 `steward-read`（不放对象，策略按 0.3 装），加主体 `ontology-steward`（agent，只在 `steward-read` 持 AGENT，清单标 `read_only`）。v0.8.3 的 `add-principals.sh` 直接签 90 天只读凭证（凭证 7f872098…，到 2027-01-20），没有签过完整权限的凭证。主机 `$SRC`（`releases/v0.8.3`）里的六个脚本与 main 逐字相同，没有换。
- 核对：
  - 主机本地与经域名各一次：whoami 是本主体、只读；列对象 200，条数（177）与 E&O DRI 的 Agent 身份读到的一致；带合法请求体的 prepare 403 `READ_ONLY_CREDENTIAL`。空请求体照旧先被模式校验拒成 422。
  - 探活：`smoke.py --probe-only` 对 `out/` 全过；没有凭证文件的 9 个人主体与已吊销的 `m2-decoding` 跳过。
- 凭证放进 E&O DRI 本机的 `~/.tkos-steward/steward.token`（600），只给「本体管家」会话经命令行读，不配进 MCP。归档：tkos-secrets 5fbd074。主机 `spec.json` 没动；`~/h-20261022/` 里的脚本留着。

2026-10-23，接管测试治理身份（创建由评估会话完成；开发主体未重复创建）：

- 用户要求在同事当前共用的 world 建测试角色、具备一位同事在创建时的角色能力，随后明确「好的，请交开发主体处理」。独立 human 主体「测试治理身份」`b7cb1d67-3dc4-4278-b75a-0335ec7e96d3`，位于实验 scope `a92430fd-e1fc-4a42-8a04-bc2faa0a34cc`；11 个域的 CEO，加 agents、lighthouse、tokenops、visionox、rearch 五域的 DOMAIN_DRI，共 16 项，都到 2026-10-31 23:59:59 +08:00。独立凭证 90 天，到 2027-01-21 11:52:19 +08:00。角色到期不随凭证延长。
- 接管时 12:02 用专用入口和 GET 接口核对：whoami 200，human/full、scope 和 16 项到期一致；待办 200，8 道全部 recordable、另有 23 道可选门，响应与交接时相同。创建前后 ids 清单仅新增本身份。未用业务门写入验证权限，未扩权、续期或重签；原有身份、凭据和委托不转移。
- 本机入口 `~/.tkos-world/test-governor list`，使用独立凭据（600）和独立 `test-governor-state.json`。客户端仍是 0.8.3，未包含 #242 的跨身份回执修复，所以接管时将入口的默认共享缓存改为专用缓存，并补退出码传递；离线探针与只读 list 均通过，默认 `gate-state.json` 前后字节相同。列表里的通用 `tkos-gate` 命令须换成此专用前缀。
- 到期自动失去这 16 项业务权限；提前停止时由维护人按本次用户指示吊销专属凭证并撤掉角色；续期须另定期限，先撤旧角色、再单独授予有期限的新角色，不建第二个主体。撤销清单已离线核对，只撤本身份的 16 项，本次未执行。
- 这是共用本体的真实授权：测试身份过门仍会真实生效，历史确认不会因角色到期而回滚；每道门须用户看清对象与版本后分别决定。创建与复核不等于批准待办。身份元数据、追加清单与接管说明已归档 tkos-secrets `d17533a` 并逐文件读回；不含本身份的凭据正文，既有主体不变。
- 交接：`tkos-coord/handoff/to-kaifa-1023-1158-test-governor-handoff.md`。本机证据与维护说明：`artifacts/test-governor-20261023/README.md`、`receiver-verification.json`、`entrypoint-verification.json`（均不入源码库）；主机保留创建清单、ids 备份和日志于 `host-session-20261023-test-governor/`。本次接管没有上主机或部署代码。

2026-10-27 下午（15:48–15:58），按 v0.8.4（带迁移 0042 凭证使用采样 #255、0043 一次性邀请码 #256，另有 Task 写回接口与质量检查 #257、#258，以及一批客户端改动）**原地换版**，没动凭证，没签邀请码（用户定「先发版部署」）。换版前请协调员暂停代录，核完恢复。主机脚本与清单不入库。

- 换前只读核对：四个容器在 v0.8.3 上 healthy，迁移 35 个，库 58 MB，五个 scope 最近 2 小时没有写入。根分区 `/` 已用 98%（剩 2.1 GB）；Docker 数据目录、包与备份都在 `/srv/app`（剩 166 GB），这次不受影响。
- 换前备份 `backups/world-02-20261027T074933Z`（指纹一致，79 张表，12 MB）。本机另存一份，按它自带的 `SHA256SUMS` 核过。
- 换版：
  - 源码解到 `releases/v0.8.4`；
  - `.env` 改前备份为 `.env.bak-20261027-v083`；
  - `private/` 从 `releases/v0.8.3` 复制；
  - 换前读五个 scope，记一份快照（迁移行、逐表摘要、`gov_credentials` 去掉新列后的摘要）；
  - 15:54:51 开始，15:55:16 `start-offline.sh` 完成（migrate 应用 0042、0043，再 `db-admin grants` 与 `verify`），四个容器都 healthy；随即记换后快照。
- 核对：
  - 迁移 37 个，原 35 行不变；52 张 gov 表都是 RLS 强制；`db-admin verify` 82 表、52 张强制；应用角色能执行领取函数，PUBLIC 不能；
  - 换前换后快照：除迁移表、`gov_credentials` 与两张新表外，77 张表逐行不变；`gov_credentials` 69 行，去掉新列后逐行不变，`issued_to`、`purpose` 全空；两张新表为空；两份快照之间没有新回执；
  - 五个 scope 换前换后逐对象一致（219、65、3、15、14）；
  - 客户端 0.8.4，wheel 与 Release 附件一致（`cbaf75b0…`），不带凭证 401，whoami 200 且带使用采样；openapi 0.8.4，带四条 Task 写回路径与 `/v1/credentials/claim`；实验 scope 里一个 0.3 Task 的写回读取 200（规则集 `task-quality/0.1`）；读过之后 44 枚凭证记了使用采样；
  - 两个域名的 `openapi.json` 都是 0.8.4；
  - 探活只有一项不过：集团 scope（`out-formal`）的代录身份「TK 代录（E&O）」读什么都 403。它的四个 CEO 角色 10/22 00:00（北京时间）到期，凭证本身还有效。与换版无关：角色指派表换前换后逐行相同，10/21 那趟还能通过。其余全过；实验 scope 里没有凭证文件的 10 个主体不探。
- 回滚：迁移跑过之后只能整库恢复（v0.8.3 的 migrate 拒绝带 0042、0043 的库）。停 API 与 Worker，删库，用上面的备份 `pg_restore --create`，把 `.env.bak-20261027-v083` 拷回 `.env`，再用 `releases/v0.8.3` 的 `start-offline.sh`。这会连带全部 scope、丢掉备份之后的写入，要用户另行批准。发版的升级验收演练过这条路，world 上没演练过。
- 主机上留着：
  - 这趟的包与解包目录、`SHA256SUMS-v0.8.4`、`.env.bak-20261027-v083`、会话目录 `host-session-20261027-v084`；
  - 回退要用的 `releases/v0.8.3` 与五个 `v0.8.3-amd64` 镜像。
  - 确认不回退后再删，删前问用户。
- 归档：tkos-secrets 38954ad（`compose.env` 五个镜像标签与主机 `.env` 逐字节一致，README 当前版本）。
- 换完：本机主检出快进到 `4cfcf49`，`.venv` 同步到 0.8.4；本机 `tkos-world update` 到 0.8.4，两份 skill 与源码一致；协调员 16:01 恢复代录。

2026-10-27 傍晚（16:36–16:38），按用户定续集团 scope 代录身份「TK 代录（E&O）」的四个 CEO：不设到期，四个分区照旧（公司域、AIDC、示例公司、房懂懂）。原来四条在 10/22 00:00 到期，10/20 当时定的是到期不顺延，10/27 用户改定续。没签、没吊销凭证（凭证到 2027-01-18），没动主体本身与策略。

- 先备份 `backups/world-02-20261027T083646Z`（指纹一致，81 张表）；`out-formal/ids.json` 另备份为 `ids.json.bak-20261027T083714Z`。
- 按第 14 节跑两次 `change_roles.py`：先撤四条已到期的（停用，保留原到期时间，不删），再加四条不带到期的 CEO。写之前在主机上不连库，把两份清单都演算了一遍。
- 核对：whoami 200、完整权限，四个分区的 CEO 都不到期；集团 scope 探活七枚凭证全过，代录身份恢复成 404。
- 副作用与 10/20 实测相同：代录身份持 CEO 期间，集团的 Company、Strategy 与三个长期目标的「负责人」里会列出「TK 代录（E&O）」。
- 回退：把加角色的清单当撤角色的清单，再跑一次 `change_roles.py`。
- `out-formal/ids.json` 变了；tkos-secrets `formal/` 里的那份还没换。

以下是 10/27 晚到 11/04 的上主机记录，2026-11-04 补记。依据是各趟的交接回执、主机输出（不入库），以及 11/04 在主机上的只读读回。主机脚本与清单照旧不入库。没注明「推断」的都是实测。

2026-10-27 下午 14:50（补记，时间早于上面两条），只读核对天枢服务主体的写入权限后，签一枚生产写凭证。没改角色，旧凭证也没作废。凭证正文按第 8 节交付，不在这里。

2026-10-27 晚（21:45、21:51），按用户定，给三位同事（Agents 域的一位 Mission Owner、Method DRI、E&O Mission Owner）在灯塔域（`lighthouse`）加角色，不到期，只加不撤。没签、没吊销凭证。

- 21:45:17 加 OWNER，之前备份 `backups/world-02-20261027T134454Z`；21:51:24 加 IC，之前备份 `…T135021Z`。两份备份导出前后指纹都一致。
- 走第 14 节 `change-roles.sh`（v0.8.4 源码）。`auth_epoch` 32 → 33 → 34。读回库里的指派与 `ids.json` 一致。
- 回退：把加角色的清单当撤角色的清单，再跑一次。
- 归档：tkos-secrets `d6f3d95`。

2026-10-27 晚（22:45–22:52），**原地换 v0.9.0**：迁移 0044，登录账号，远程 MCP。

- 换前备份 `backups/world-02-20261027T144545Z`；`.env` 改前存为 `.env.bak-20261028-v090`。
- 22:51:17 开始，22:51:49 完成。迁移 37 → 38 行，原来的行不变；81 → 87 张表；`gov_credentials` 69 行不变。
- Nginx 按 `nginx/world-02.conf` 加了远程 MCP 的转发（第 19 节），`nginx -t` 通过。
- 核对 `VERIFY_OK`：客户端 0.9.0 与 Release 附件一致；不带凭证 401，whoami 200；openapi 0.9.0。
- 回滚：只能整库恢复（v0.8.4 的 migrate 拒绝带 0044 的库）。

2026-10-28 上午（10:04–10:16），**原地换 v0.9.1**：授权服务的 issuer 与对外地址逐字一致，没有迁移。

- 换前备份 `backups/world-02-20261028T020446Z`。10:15:09 开始，10:15:45 完成。
- h7 报 `VERIFY_FAILED`，两处差异都查明与换版无关：
  - `gov_credentials` 的整行摘要因使用采样而变，去掉 0042 的四列后相同（脚本漏排除，本机已改）；
  - 一个 Mission 由本人在 10:17 修订，连带一个单元的读取也变了。
- 其余全过：迁移 38 行不变，客户端 0.9.1，对外 issuer 等于 `https://world.example.com`。

2026-10-28 上午 10:33，按协调员转来的要求加 Agent `modelhub-metering`，只在 ModelHub 域持 AGENT，签 90 天凭证。

- 走第 12 节，之前备份 `backups/world-02-20261028T023344Z`。
- 10:46 另签了一枚设密码码，用来试远程 MCP 登录，给的是本人的测试治理身份；签前备份 `…T024624Z`。

2026-10-28 中午（12:16–12:20），**原地换 v0.9.2**：远程 MCP 上报客户端，密码至少 8 位，没有迁移。

- 换前备份 `backups/world-02-20261028T041647Z`。12:18:58 开始，12:19:31 完成。
- 核对 `VERIFY_OK`，客户端 0.9.2。

2026-10-28 下午 14:07，给 8 位同事各签一枚设密码用的码，绑定公司邮箱，24 小时有效。

- 签前备份 `backups/world-02-20261028T060704Z`。
- 码只放在本机私有目录，主机上的副本已删，由协调员转交。名单见 tkos-coord 交接 `from-kaifa-1028-1408-remote-mcp-invites.md`。

2026-10-28 下午 14:18，按用户定作废 `modelhub-metering`。

- 作废前备份 `backups/world-02-20261028T061816Z`。
- 用控制面吊销唯一一枚凭证：吊销前 whoami 200，吊销后 401。
- 主体保留，撤掉它唯一的 AGENT 指派；主机上的凭证文件已销毁。
- 所以它留在 `ids.json` 里、`assignments` 为空；`smoke.py --probe-only` 会因为缺凭证文件报 FAIL，`m2-decoding`（10/20 吊销）也一样（11/04 实测）。

2026-10-29 下午 14:27，按协调员转来的要求，给 Method DRI 重签一枚设密码用的码（上一枚已过期）。签前备份 `backups/world-02-20261029T062740Z`。

2026-10-29 晚（22:30–22:33），**原地换 v0.10.0**：迁移 0045–0057，见 Release 说明。

- 换前备份 `backups/world-02-20261029T143032Z`。
- 停机 22:31:49–22:32:24。迁移 38 → 51 行。
- 核对 `VERIFY_OK`：客户端 0.10.0，openapi 0.10.0。
- 回滚：只能整库恢复。

2026-10-30 上午 10:35，给本人的 E&O DRI 人主体签一枚设密码用的码。本人 10:50 前已设好密码、完成 OAuth（本人回报）。

2026-10-30 下午（13:55 办完），给本体管家建数据库只读角色 `tkos_world02_steward_ro`。

- 只能查结构和权限元数据，读不到业务行，也读不到账号、凭证表的内容；没有 super、createrole、bypassRLS 等任何特权。
- 到期 2027-01-28。
- 经本机 SSH 隧道接入，主机没开新的公网端口。

2026-10-30 下午 16:36，给 6 位同事重签设密码用的码（10/28 那批过期，他们都还没设密码）。

- 签前备份 `backups/world-invites-20261030T083656Z`（部署用户读不了）。
- 码只放在本机私有目录，主机上的副本已删。

2026-11-01 中午（12:48、13:21）有两次改主体，都由本人在 Codex 开发主体会话里明确指示，Codex 开发主体执行。当时的执行回执写在 Codex 的临时 worktree 里，worktree 删掉后回执就没了。下面的依据出自那段 Codex 会话的归档记录，11/05 查到，产品研究员逐条核过本人指示的时刻。结果是 11/04 只读读回的：

- 12:48 前备份 `backups/…-20261101T044821Z`（测试治理身份续期前）。依据：本人 12:41 要求把测试治理身份的权限续期到 12/31，12:42 补充说要覆盖所有执行权，不只两个域。Codex 开发主体 12:44 提出 11 个域 × CEO/DOMAIN_DRI/OWNER/IC 共 44 项。12:49 它报告原有 16 项都已过期、凭证有效到 2027 年 1 月不重签、已做变更前备份；12:54 报告完成，数据库和 HTTP 都读回核对过。之后测试治理身份（10/23 建，见上文）在 11 个域各持 CEO、DOMAIN_DRI、IC、OWNER，共 44 条，都到 2026-12-31 23:59（+08:00）为止；10/27 归档时是 16 条。
- 13:21 前备份 `backups/…-20261101T052123Z`。依据：正式指派 M01 要求被指派人在 Agents 域有 OWNER，`eo-owner` 没有。Codex 开发主体 13:17 问是否只给它加 Agents 域的 OWNER、不设固定到期，本人 13:19 同意。13:22 它报告已加，并用测试治理身份完成了 M01 的正式指派，读回核对通过。之后 `eo-owner` 在 Agents 域多了 OWNER，共 6 条。
- `out/ids.json` 改于 11/01 13:21。这两份备份都没有 `SHA256SUMS`。tkos-secrets 11/04 才补归档（`5612e8d`）。
- 测试治理身份的范围这次不收窄：本人 11/05 定，到 12/31 续期时，按它实际记过门的域收窄。
- 以后改主体、签凭证这类回执，放在不会被清掉的地方，不放在临时 worktree 里。

2026-11-01 深夜 23:59，用 override 把 API 与 world-mcp 换成内部构建 `world-02-f142f48-amd64`。Worker 仍是 v0.10.0，没有迁移。

- 镜像建于 11/01 23:19（北京时间），代码树与 main `01fe71c`（#317）相同。
- 解包目录是 `releases/world-02-f142f48`。
- 执行记录不在本机；版本是 11/02、11/04 读回的。

2026-11-03 中午 12:17，只读核对（换版套件的 h1），没写任何东西。13:47–13:55 生产故障期间只读观察：world 和天枢都返回 502，内存和 IO 压力打满，13:55:07 有人重启了 docker daemon，不是我们做的（见 `nexus-enablement-20261103/PLAN.md`）。17:08 只读盘点容器与镜像：下午有人清过一轮镜像和构建缓存，`offline-minio-mc:v0.10.0` 和 `ontology-runtime:v0.10.0` 也被清掉了。

2026-11-04 中午（12:10–12:48），**原地换到 main `2195811` 的内部构建**：#321、#322、#323，迁移 0058–0060。

- 只读核对 `READONLY_OK`。
- 备份：`backups/world-02-20261104T044511Z`，已拉回本机核过。
  - 这次 h2 要用的两个镜像 11/03 已被清掉，改用环境变量临时指定，脚本本身没改。
  - 前几次不完整或作废的备份，11/04 下午已删。
- 第一次 h6 在 12:30 停在换前读取：`out-test` 三枚凭证 10/31 就过期了。服务和库都没动，`.env` 拷回。读取清单去掉 `out-test` 后重做备份。
- 停机 12:46:09–12:46:44。迁移 51 → 54 行，head `0060`；`db-admin` 核出 97 张表、67 张 FORCE RLS。
- `.env` 只改两个应用镜像标签，不再依赖 11/01 的 override；改前存为 `.env.bak-20261104-f142f48`。
- h7 只有一项不过：`out-demo` 里四枚凭证 10/31 就过期了，换前就认证不了。其余全过：四个 scope 换前换后零差异，新接口和远程 MCP 正常，`/v1/world/company-context` 返回 200。按核对通过处理。
- 回滚：迁移只追加，`f142f48` 在 0060 的库上能跑（本机演练过），所以库不回退；把 `.env` 拷回，用 `releases/v0.10.0` 按 11/01 的 override 起 API、Worker、world-mcp 即可。前提是还没配置服务绑定。
- 归档：tkos-secrets `0c7edc3`（`compose.env` 的两行）。
- 套件和教训见 `artifacts/nexus-enablement-20261103/world-swap-2195811/CHECKLIST.md`（不入库）。

2026-11-04 中午 12:48–12:57，只读：文件与备份盘点、容量实测、#245 取证。

- 读了 API 和 Nginx 的日志与配置。
- 用测试治理身份按 Nexus 的参数读了几轮 company-context：324 个对象分 4 页，一轮 1.7–1.9 秒，超过 1.5 秒的预算。
- 盘点回执在 tkos-coord 交接 `to-kaifa-1103-1700-host-cleanup-inventory.md`。

2026-11-04 下午（14:05–14:13），按用户逐项点名清理，并补回一个镜像：

- 删了 21 项：
  - v0.8.4–v0.9.2 的离线包、解包目录和对应的 `SHA256SUMS-*`；
  - `releases/` 下的 v0.8.4–v0.9.2，以及 `world-02-2195811.aborted-1230`；
  - 今天作废的四份备份。
  - `/srv/app` 已用 61G → 59G。
- 补回镜像：从主机上 v0.10.0 离线包的 `images.tar.gz` 执行 `docker load`，两层哈希都核过。`offline-minio-mc:v0.10.0-amd64` 的 ID 与 `images.json` 一致；`ontology-runtime:v0.10.0-amd64` 也一起回来了。
- `out/ids.json` 补归档到 tkos-secrets `5612e8d`。

2026-11-04 下午 14:30，按用户定接入一位 Agents 域的新同事：加一个人主体（身份键见主机 `ids.json` 与 tkos-secrets），Agents 域 OWNER 与 IC，不到期，和该域另一位 Mission Owner 一样。

- 加前备份 `backups/…-20261104T062958Z`，用 `pg_restore --list` 核过，已拉回本机。
- 走第 12 节，只跑了 `add_principals.py`：用 `add-principals.sh` 会给人签本机凭证，这位同事不用本机凭证。
- 读回：只多了这一个键，其余 31 个主体前后一致。前后两次探活都通过（按名单跳过上面两个已作废的 Agent）。
- 14:37 签了一枚设密码用的码，绑定公司邮箱，一次有效，到 11/05 14:37 为止。签码在 `migrate` 容器里执行控制面的 `issue-invite --email`。码只放在本机私有目录，主机上的副本核过哈希后已删，由协调员转交。

2026-11-11 本机（外接写法，ADR-0019；没上主机，没连 app-host-4、app-host-3）：在隔离验收 PG 里用超级用户建一个属主是迁移身份的一次性库并装 vector，按 `compose.external.yaml` 起一次性项目、用 `world-02-20261109.1-amd64` 镜像，`migrate` 迁到 0062。这次的四个 shell 脚本配 20261109.1 源码里的 `.py`，`APP=` 写法依次跑通：供给 `spec.eo.example.json`（随机 tenant，6 个主体，装 0.2 的 profile、策略、登记与两个域的激活策略，签 6 枚凭证）、`principals-add.example.json`（加 1 个 Agent、签 1 枚）、`domains-add.example.json`（加 2 个域、装 2 份策略）、`roles-change.example.json`（E&O 的 DOMAIN_DRI 换人，旧指派停用）；供给、加人、改角色各重跑一遍：供给与凭证跳过，加人与改角色的每一项都跳过（加域没重跑）。库里读回 7 个主体、4 个域、7 枚凭证。`LAB=` 写法对一个 postgres 没起的项目停下，没起任何容器。一次性库与身份、项目网络、凭证文件随后删掉。
