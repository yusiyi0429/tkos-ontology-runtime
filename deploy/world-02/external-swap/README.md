# world 外接版换版套件

库在 app-host-4 的 PostgreSQL、证据在 app-host-3 的 MinIO、服务留在 app-host-1 以后（ADR-0019），换版和外接切换都用这一套。由自带库时期的换版套件（本机 `artifacts/world-swap-20261109.1/host/`）改出，脚本的写法、成功标记和「停下：…」的提示照旧。

## 和自带库时期的不同

| | 自带库时期 | 外接版 |
| --- | --- | --- |
| compose 在哪执行 | 每版 `cd releases/world-02-<发布号>/deploy/offline-release` | 固定目录 `/srv/app/apps/tkos-prod-world-ontology`，`docker compose --project-directory … -p tkos-prod-world-ontology -f compose.yaml --env-file .env` |
| 核哪些容器 | 五个，按容器名 | 三个应用容器，按 compose 标签（不用 `container_name`） |
| 读库 | `docker exec` 进 postgres 容器，用 initdb 超级用户 | 一次性服务 `db-backup`：备份身份（BYPASSRLS、默认只读），连接串拆进 `PG*` 环境变量 |
| 整库导出 | 超级用户 `pg_dump` | 备份身份 `pg_dump -Fc`（`db-backup dump`），前后各取一次指纹（`db-fingerprint`，公式不变） |
| 迁移、授权 | owner 迁移，超级用户 grants、verify | 迁移身份（库属主）跑 migrate、grants、verify |
| 对象存储 | MinIO root 列版本、镜像当前版本 | 桶的只读备份账号只列版本（`object-inventory`）；桶自己的备份归对象存储负责人 |
| MinIO 应用密钥 | 每版 `sudo cp -a` 到新发布目录 | 固定在 `secrets/`，不随版本复制，不再要 sudo |
| 部署文件 | 跟着发布目录 | 固定目录里的 `compose.yaml`、`db_admin.py`、`db_backup.sh`；h6 换之前把现行的留底到换前那一版的发布目录下的 `deployed/` |
| 镜像 | `tkos/ontology-*:world-02-<发布号>-amd64`，`.env` 写标签 | 11/12 起 `tkos/world-ontology-*`，`.env` 按 digest 引用；11/16 起写成 `<仓库>:v<版本>-amd64@sha256:<镜像 id>`；11/17 起 world-mcp 用 API 镜像的另一个名字 `tkos/world-ontology-mcp`（见下文「镜像命名」） |

## 固定目录

```
/srv/app/apps/tkos-prod-world-ontology/
  compose.yaml   db_admin.py   db_backup.sh      ← 来自 deploy/offline-release/（compose.external.yaml 改名）
  fill_env_passwords.py                           ← 同上，第一次填 .env 时用
  .env                                            ← 0600，只用规范名，见 deploy/world-02/tkos-prod-world-ontology.env.example
  secrets/                                        ← 0700：postgres-{app,migration,backup}.password（400，部署用户；
                                                     用 fill_env_passwords.py 填进 .env，compose 不挂它们），
                                                     object-store-access-key、object-store-secret-key（10001:0、440），
                                                     可选 object-store-backup-access-key、-secret-key（同上）、两个 CA 文件（644）
  backups/                                        ← 0700，h2 每次新建一个子目录
  releases/<发布号>/{build,src,deployed}/          ← 上传的构建、解开的源码、换前部署文件的留底；不在这里执行 compose
                                                     （20261111.2 及以前的在 releases/world-02-<发布号>/，留着回滚用，不改名）
  ops/<日期-事由>/                                 ← 每趟上传的套件
```

## 镜像命名（2026-11-12 起，本人定；11/16 起 `.env` 带版本标签）

- 新版：仓库 `tkos/world-ontology-runtime`、`tkos/world-ontology-worker`。20261116.1 及以前的构建标签是 `<发布号>-amd64`，包是 `world-ontology-<发布号>-src.tar.gz`、`world-ontology-<发布号>-amd64-images.tar.gz`（`build_images.py` 产出，它拒绝标签里出现 `world-02`、旧仓库名或提交的短 SHA）。
- `.env`（11/16 本人定：`docker ps` 要看得出名字和版本号，标签只带版本号和架构、不带内部构建号）：
  `RUNTIME_API_IMAGE=tkos/world-ontology-runtime:v0.12.0-amd64@sha256:<镜像 id>`（worker 同理）。版本取构建清单的 `version`、架构取 `architecture`、镜像 id 取 `images.*.id`；内容仍按 digest 锁定，标签只管显示。h6 改这两行和下面的 `WORLD_MCP_IMAGE`。
  - 本机 Docker 29.9.3（containerd 镜像库）、compose 5.7.0 实测：容器的 `Config.Image` 原样是这一串；`docker ps` 显示 `<仓库>:v<版本>-amd64`，前提是主机上同仓库还有指向这个镜像的标签（哪个标签都行，一个都没有了就只显示镜像 id）；`docker compose ps` 显示带 digest 的整串。只写 `<仓库>@sha256:<id>`（11/12–11/16）时 `docker ps` 只显示镜像 id。
  - h6 第 1 步加载镜像、核过镜像 id 之后，按镜像 id 执行 `docker tag <镜像 id> <仓库>:v<版本>-amd64`（两个镜像各一次）：`docker images` 看得到版本号，以后删了 `<发布号>-amd64` 标签 `docker ps` 也照样显示名字。已经指向这一版就跳过；同名标签指向别的镜像（例如 GitHub Release 离线包里同版本号、另一次构建的镜像）就改指这一版，那个镜像本身不删。h1 第 2 节先报一次主机上这个标签现在指向哪里。打标签不影响正在跑的容器。
  - 换版前的那一版（回滚用）`.env` 是什么写法就认什么（`image_refs.py prev` 读 `.env`）：11/16 之前换上的 `<仓库>@sha256:<id>`、之后换上的 `<仓库>:v<版本>-amd64@sha256:<id>`、旧名标签都行，但镜像 id 必须是那一版构建清单里的。
  - 11/16 以后的 `build_images.py` 直接打 `v<版本>-amd64` 标签、清单的 `reference` 就是上面那种；`image_refs.py` 两种清单都认，h6 第 1 步遇到这种构建时标签已在、跳过。同一个版本号这次有两份镜像：内部构建 20261116.1 和 GitHub Release 离线包，镜像 id 不同；「一个版本只有一份镜像」下次做。主机镜像库要能按 digest 找 `docker load` 进来的镜像：containerd 镜像库能（本机 11/12 实测），旧的 graphdriver 镜像库不能。h1 用换前那版的镜像先试一次，h6 加载新版后、改 `.env` 前再核一次，找不到就停。
- world-mcp 的名字（11/17 起，本人 11/16 定：`docker ps` 要分得出 runtime-api 和 world-mcp；不重出镜像、不拆镜像）：
  `WORLD_MCP_IMAGE=tkos/world-ontology-mcp:v0.12.2-amd64@sha256:<API 镜像 id>`，只有 world-mcp 用。值是构建清单的 `images.mcp.reference`，镜像 id 与 `images.runtime` 相同。compose 写 `${WORLD_MCP_IMAGE:-${RUNTIME_API_IMAGE}}`，`.env` 没有这一行就用 API 那一行。
  - 本机 Docker 29.9.3、compose 5.7.0 实测（11/17，busybox 打两个仓库名）：两个容器各自的 `Config.Image` 原样保留，`docker ps` 各显示自己的 `<仓库>:<标签>`。主机上 mcp 仓库没有指向这个镜像的标签时，world-mcp 只显示镜像 id；按镜像 id 补打上标签，正在跑的容器马上显示回名字，不用重起。
  - h6 第 1 步按镜像 id 打上 `tkos/world-ontology-mcp:v<版本>-amd64`（规则同上）。第 2 步改三行：换前 `.env` 没有 `WORLD_MCP_IMAGE`（20261116.2 及以前）就补在末尾，行数加一。回退拷回的旧 `.env` 没有这一行，world-mcp 照旧跑 API 那一行。
  - 换前那一版的清单没有 `images.mcp`、或 `.env` 没有（或空着）这一行时，`image_refs.py prev … mcp` 给的是 API 那一个：h1、h6 第 0 步按它核 world-mcp。
- h1、h6 的 swap：新版不是新命名、清单没有合法的 `version`、或没有 `images.mcp` 就停（`image_refs.py new`）；`.env` 改完不是 `<新仓库>:v<版本>-amd64@<这一版的镜像 id>` 也停（`image_refs.py env`）。换前那一版是回滚用的，新旧命名都认（`image_refs.py prev`，读 `kit.env` 的 `PREV_BUILD` 下的构建清单和现在的 `.env`）。h6 第 0 步、h1 核换前的容器，h6 起服务后、h7 核换后的容器，都是核容器跑的是 `.env` 里那一串（`Config.Image` 就是它，或只剩 `<仓库>:<标签>` 而容器的镜像 id 等于那个 digest）；h7 另外核 `docker ps` 显示的名字，对不上只提示。
- db-backup 11/12 起用 API 镜像里的 PG 17 客户端（`compose.external.yaml`），`.env` 不再要 `POSTGRES_CLIENT_IMAGE`。**过渡**：主机现行的部署文件还是旧的，它的 db-backup 用 `POSTGRES_CLIENT_IMAGE`（`tkos/offline-postgres-pgvector:v0.10.0-amd64`），h1 第 6 节和 h2 都靠它，而这个镜像 11/12 10:26 在 app-host-1 上被清理删了。第一次换到带客户端的版本之前，先从主机上 v0.10.0 离线包的 `images.tar.gz` 重新 `docker load` 它（本人 11/12 定）；h1 发现现行 compose 还用它而它不在就报停。h6 装上新部署文件后就不再用它，`.env` 里那一行留着无害，下次整理 `.env` 时删。回滚到 20261111.2 时拷回的旧部署文件又会用它，所以回滚窗口内不要删这个镜像。db-backup 报 `backup_client_missing`（带 `missing` 列出缺的程序）就是它跑的镜像里没有 PG 客户端，通常是新部署文件配了旧 `.env`（只拷回了一半）：照 h6 打印的回退命令把 `.env` 和部署文件一起拷回。

## 怎么用

1. 本机生成这一趟的套件：`bash deploy/world-02/external-swap/prepare-kit.sh <输出目录> <提交>`，改 `<输出目录>/host/kit.env`（模式、发布号、迁移行数与 head、表数等，说明在文件里）。
2. 上传 `host/` 到主机的 `ops/<日期-事由>/`，按顺序跑，每步看最后一行：

| 步骤 | 脚本 | 成功标记 | 会改什么 |
| --- | --- | --- | --- |
| 只读核对 | `h1-readonly.sh` | `READONLY_OK` | 不写库；只在套件目录写预检结果 |
| 整库备份 | `h2-backup.sh` | `BACKUP_DONE <目录>` | 只在 `backups/` 新建目录 |
| 换版 / 切换 | `h6-swap.sh` | `SWAP_DONE` | `.env`（swap）、部署文件、三个应用容器；迁移只追加 |
| （只在 h6 停下以后）清掉上一趟留下的 | `h6-clear-leftovers.sh` | `LEFTOVERS_CLEARED` | 只把 `$SRC`、`$BAK`、`$SNAP` 改名为 `.stopped-<时间>`，不删；不写库、不动服务 |
| 换后核对 | `h7-verify.sh` | `VERIFY_OK` | 不写库 |

### cutover：外接切换当天

前提：app-host-4 上已建好库和三个身份、恢复了最后一次导出，app-host-3 上建好了桶和两个账号（清单在本地 `artifacts/world-migration-20261111/for-infra-owner/`）；固定目录已按上面摆好（套件的 `deploy/` 里有要放进去的 `compose.yaml`、`db_admin.py`、`db_backup.sh`，`.env` 从 `deploy/world-02/tkos-prod-world-ontology.env.example` 拷出来，再用 `python3 deploy/fill_env_passwords.py <固定目录>` 填三个密码），`.env` 的两个应用镜像仍是旧栈那一版（代码版本不变）；`kit.env` 的 `BASELINE_FINGERPRINT` 是导出时在临时副本上取的指纹。

- h1 核新项目没有容器、旧项目 `tkos-world-02` 的容器都没在跑、两个端口空着、备份身份取的指纹等于 `BASELINE_FINGERPRINT`、预检全过、桶的默认保留是 `EXPECT_RETENTION`。
- h2 在新实例上做第一份备份。
- h6 不换镜像、不停服务，只做 预检 → 换前快照 → migrate（应用的应为空）→ grants、verify → 起三个容器 → 探活 → 换后快照。
- h7 核容器、迁移、RLS、入口函数，快照差异，读取全部 200，company-context 的耗时（跨机以后看它，预算 1.5 秒），以及经域名的远程 MCP。

**没有回到旧栈这条路**：旧项目不许起（基础设施负责人 11/11 要求迁移完再起）。起服务前失败什么都没写；起服务后有问题就停新项目的三个容器、报本人；新库一旦有写入，回切按 ADR-0019 第 8 节先冻结、对账，本人另批。

### swap：以后的常规换版

h1 开头先核服务版本（A18，11/12 本人定：服务每次换版都要换版本号）：新包构建清单的 `version` 和线上 API 本机端口上 `/openapi.json` 的 `info.version` 相同、或有一个读不到，h1 打印「停下：…」、退出码 2，后面几节都不核；`kit.env` 的 `OPENAPI_VERSION` 要写新包的版本，不一致 h1 报「不对」。

冷问题回归（`scripts/cold_questions/`，读侧取材层）不并进 h1、h7 的脚本：h1 之前，数据集 `world-cold-questions` 里有题就在本机跑一次 `run.py --label <构建号>-before`；h7 之后再跑一次 `run.py --label <构建号>-after`，两次用 `compare.py` 对比。结果只给人看，不挡换版。

和自带库时期同序：h1 → h2 → h6（核构建 → 加载镜像、打 `v<版本>-amd64` 标签（含 world-mcp 的 `tkos/world-ontology-mcp`）→ `.env` 只改三行（API、Worker、`WORLD_MCP_IMAGE`，都是 `<仓库>:v<版本>-amd64@<镜像 id>`；最后一行换前没有就补上）→ 装部署文件 → 预检 → 换前读取 → 停三个容器 → 快照 → migrate → grants、verify → 起服务 → 探活 → 快照）→ h7。h6 核套件的部署文件和这一版源码里的逐字节相同，所以套件要用这一版的提交生成。回退：拷回 `.env` 和留底的部署文件，在固定目录里重新起三个容器；库不回退。

### h6 停下以后（swap）

h6 停下会打印「停下：…」和当前阶段的回退命令，不自动重试、不自动回滚。这一趟已经新建的东西会留在原地：这一版解出的源码 `$SRC`（`kit.env`）、`.env` 的备份 `$BAK`（`$APP/.env.bak-<当天>-<换前发布号>`）、部署文件的留底 `$SNAP`（换前那一版发布目录下的 `deployed/`）。重跑时 h1 把前两样报成「已存在」，h6 第 0 步遇到前两样、第 3 步遇到 `$SNAP` 都会停。

1. 照 h6 打印的回退命令拷回（停了服务的那几个阶段还要按它重新起三个容器）。
2. `S "bash $H/h6-clear-leftovers.sh"`，看最后一行是 `LEFTOVERS_CLEARED`。它先核，任何一条不对就「停下：…」，什么都不挪：
   - `.env` 和 `$BAK` 逐字节相同（没有 `$BAK` 跳过）；
   - 固定目录里的 `compose.yaml`、`db_admin.py`、`db_backup.sh` 和 `$SNAP` 里的逐字节相同（没有 `$SNAP` 跳过）；
   - `.env` 给三个应用容器的镜像是换前那一版的；三个容器都 healthy、跑的就是它、compose working_dir 是固定目录（h6 第 0 步、h1 第 0 节的核法）；
   - 库没多出迁移：备份身份只读取 `SELECT count(*), max(name) FROM schema_migrations`，要等于 `kit.env` 的 `ROWS_BEFORE`、`HEAD_BEFORE`（h1 第 6 节、h6 第 0 步用的同一句，一次查询、不用快照文件）。不等就是库已经动了，先报本人。

   都对了，把存在的几个各改名为 `<原名>.stopped-<YYYYmmddHHMMSS>`，逐个打印挪了什么、挪到哪；一个都没有就打印「没有上一趟留下的」。`.stopped-*` 不删，人看完再处理。`$BAK` 按当天日期命名，和 h1、h6 找的是同一个名字：前一天留下的 `.env.bak` 不核也不挪（h1、h6 也不会因它停）。
3. 重跑 h1（不再报「已存在」）、h2、h6。

h6 遇到留下的东西照旧停，不会自己调这个脚本。这个脚本只用于 swap；cutover 没有回到旧栈这条路，停下照上一节报本人。

## 读取用的凭证（D2，2026-11-19 起）

各 scope 的读取一律用每个读取目录（`kit.env` 的 `READ_DIRS`）里的只读 Agent `ops-verify`（显示名「world 运维核对（读取）」）：每次用之前先拿它调一次 `GET /v1/whoami`，核答出来的主体是 `ids.json` 里 `ops-verify` 的 `principal_id`、凭证级别是 `read`（`ops_reader.reader`；只看文件名的话，有人把天枢的凭证拷成 `ops-verify.token`，输出照样写 `ops-verify`）。h1 第 7 节、h6 第 4 步核它（`auth_probe.py`），h6 第 4 步（换前）、h7 第 3 步（换后）用它全量读（`reads.py`），h7 第 5 步的 whoami、5b 的公司全局取材也用它。键名写死在 `ops_reader.py`，三处都从它取；要换键名就改代码、走 PR，不放进 `kit.env`。

- 为什么不借天枢的：以前取「第一枚能认证的 Agent 凭证，天枢的排前面」，换版核对的读取就都记在天枢名下。生产 Langfuse 11/12–11/19 `caller:tianshu` 的 5,473 条根节点里，有 5,218 条是三次换版 h7 的逐对象核对。P7 要量的正是这种共用凭证，它也会搅乱天枢自己的健康数据。换前、换后都是 `ops-verify` 读，前后比对的口径不变。
- 不退回借用：哪个目录的 `ids.json` 没有它、没有 `ops-verify.token`、文件是空的、它认证不了，或文件里不是它自己的只读凭证，`auth_probe.py` 在那个目录那一行下面写明目录和补法，h1 第 7 节报「不对」，h6 第 4 步停下（还没停服务），`reads.py` 退出，h7 第 5、5b 步报 `"ok": false`。都不改用别的主体的凭证。
- 新签的不过期（ADR-0028）。11/19 签的那几枚是 90 天，2027-02-17 到期，没用 `set-credential-expiry` 改成不过期之前照旧到期。补法：
  - 没有这个主体、没有凭证文件：照那个目录里 O1 的追加清单（`principals-*-20261119.json`）用 `deploy/world-02/add-principals.sh` 重跑（`deploy/world-02/README.md` 第 12 节；已加过的主体跳过，没有凭证文件的签一枚）。
  - 凭证文件是空的：先删掉它再照上一条重跑。`add-principals.sh` 只跳过非空的文件，控制面签发时又不覆盖已有文件（`TOKEN_FILE_EXISTS`），不删就签不出来。
  - 过期、吊销了，或文件里不是它自己的只读凭证：`tkos-governed-control issue-credential --scope-id <scope> --principal-id <ops-verify 的 principal_id> --read-only --label ops-verify --no-expiry --token-file <新文件> --reason …` 签一枚新的（`deploy/world-02/credential-operations.md`「签发与轮换」），放到 `<目录>/ops-verify.token`（部署用户、0600）。报错里已填好这个目录的 scope 与 principal_id。
  - 还没到期、只想让它不过期：`list-credentials` 查出凭证 id，`set-credential-expiry --scope-id … --credential-id … --no-expiry --reason …`，令牌不变，文件不用动。
  - 还没到期、想换一枚新令牌：`rotate-credential --scope-id … --credential-id … --no-expiry --token-file <新文件> --reason …`。这两条都只认当前有效的凭证，过期或吊销以后用不了。
- 照旧用各自凭证的：`auth_probe.py` 的逐个 whoami、h7 第 4 步的 `smoke.py --probe-only`。这两步就是要核每枚凭证都能认证。

## 没做到的

- 主机上没跑过：本机用隔离 PG、MinIO 和 `world-02-20261109.1-amd64` 镜像按 cutover 跑通过一遍（见 PR），app-host-4、app-host-3 没连过。
- swap 模式只做了语法检查和 cutover 共用部分的实跑，没有在本机做一次真的换镜像。
- `h6-clear-leftovers.sh`（11/19）只在本机用假 docker 跑过（`tests/test_world_swap_clear_leftovers.py`：.env 没拷回、部署文件没拷回、容器不是换前那一版或不 healthy、库多了迁移都停下不挪；都拷回后挪开，h6、h1 不再报「已存在」），没在 app-host-1 上跑过，下次换版真停下时第一次用。
- cutover 模式要求 `.env` 里那一版的 API 镜像带 PG 客户端（新部署文件的 db-backup 用它）；11/11 那次 cutover 的版本没有，不能再用这一版套件重跑。
- 按 digest 引用只在本机 Docker（containerd 镜像库）上实测过；主机 app-host-1 是 containerd 镜像库是推断（11/11 h6 在主机上核加载后的镜像 id 与本机构建的一致），h1 第 2 节会实测一次。
- 自带库时期的 `credentials-rows.sql` 等 SQL 和 `reads.py`、`diffs.py`、`auth_probe.py` 是搬来的（`diffs.py` 的预期改从 `kit.env` 读）；11/19 起 `reads.py`、`auth_probe.py` 的读取凭证改由 `ops_reader.py` 定（见上文「读取用的凭证」）。每趟特有的核对（例如某次登录页改版）不在模板里，按需加到 h7。
- 读取改用 `ops-verify`（11/19）只在本机用桩 API 跑过（`tests/test_world_swap_ops_reader.py`：有天枢也选 `ops-verify`；没有它、没有凭证文件、文件是空的、认证不了、文件里是天枢的或不是只读的凭证都停下，不借别的凭证；h1、h6、h7 照这样报），没在 app-host-1 上跑过，下次换版第一次用。
