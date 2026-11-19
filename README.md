# TKOS Ontology Runtime

TKOS 的企业经营上下文服务：让公司真实的经营信息持续进入同一个地方，人和 Agent 按权限取到带出处的上下文，改动经有权的人确认后带版本写回，供下一次使用。

底下是同一个治理内核：PostgreSQL 保存权威状态与审计记录，版本化 S3/MinIO 保存原始证据，API 只接受有权限、带版本和幂等键的动作，Worker 执行已授权的外部效果。当前主线协议是 `tkos.world/0.3`（业务世界模型），与 0.2 并存。

## 现有功能

### 业务世界模型（`tkos.world/0.3`、`0.2`）

- **对象**：公司、战略、责任单元、长期目标、周期目标、Mission、Task、Activity，各有责任人和上下级主干；人与 Agent 是由身份和角色指派投影出来的责任主体，不是一类对象。
- **写入**：记事件、写状态快照、建对象与修订、指派、开始与交付、提出并流转问题。承诺、确认等门由有权的人记，也可经委托让 Agent 代记并留下代记标注。每次写入都分准备与提交两段，带乐观并发、幂等键和回执。
- **读取**：取对象、状态与事件，列对象、按外部引用找，名册（域、人与 Agent、角色指派），待办的门。取上下文沿主干组装成按六问组织、带引用的上下文包，每次都留存；另有按公司取全局材料的只读入口，供会议分析。
- **版本**：0.3（2026-10-15 锁版）与 0.2（2026-09-30 锁版）并存，没升级的 scope 照用 0.2；事件按记录时的契约版本解释。契约见 [0.3](docs/contracts/tkos-world-0.3.md)、[0.2](docs/contracts/tkos-world-0.2.md)，登记与 profile 的钉定哈希见[锁版检查点](docs/world-v03-freeze-checkpoint.md)。契约、登记或 profile 再改，都要追加重钉迁移。

### 接入

| 入口 | 给谁用 | 做什么 |
| --- | --- | --- |
| HTTP（`/v1/world/*`、`/v1/actions`、`/v1/objects*`、`/v1/context-packs`） | 天枢、Nexus、脚本 | Bearer 凭证；一人一枚本人凭证，另有只读凭证（只能读、能取上下文）。示例见[给天枢的请求与返回](docs/world-v03-tianshu-examples.md) |
| world 插件（远程 MCP `/app/mcp`） | 成员的 Agent（Codex、Claude Code 等） | 邮箱加密码经 OAuth 登录；对话里准备并核对普通事实、审阅并应用一处 Task 改动、办 26 项有限的个人动作（门、创建、指派、开始、交付、委托的登记与撤销等）；工作项跨 Agent 保存与恢复；获准来源（会议结论、工作交接、本机会话）按增量归位到准确 Task，来源更正与覆盖可查。见[接入包](plugins/world/README.md)、[接入说明](docs/world-onboarding.md) |
| 老入口：远程 MCP `/mcp`、本机 `tkos-world-mcp`、技能 `tkos-world` 与 `tkos-world-daily` | 无（远程 `/mcp` 已下线，其余 11/20 下线） | 远程 `/mcp` 2026-11-18 19:22（UTC+8）提前下线，答 410、进程里也不再挂；本机 `tkos-world-mcp` 的旧凭证与两个老技能 2026-11-20 18:00 下线，老技能已从仓库删掉；本机 `tkos-world-mcp` 的代码还在，另定。本机还留着老连接的删法见[接入说明](docs/world-onboarding.md) |
| 命令行 `tkos-world`、`tkos-gate`、`tkos-task-writeback` | 维护方 | [命令行](docs/world-cli.md)；`tkos-world update` 从服务取它在跑的版本 |
| world-capture 插件（本机采集） | 愿意让本机会话持续进入 world 的人 | 钩子、后台轮与子命令由一个 Go 启动程序跑（[ADR-0026](docs/adr/0026-capture-launcher-in-go.md)）。钩子每轮读本会话新增的记录，攒够后在后台起一轮：先过一道规则（本人开了 `screen_short` 时，用户消息与短答复只当前后文），有要判的候选才读来源选择与所选目标，再按会话分组做不带工具的判断，最后经 world 插件的连接送出；每周另抽已挡下与判成 null 的条目复核（[ADR-0025](docs/adr/0025-capture-judge-by-session.md)）。见 [`plugins/world-capture`](plugins/world-capture/README.md) 与 [ADR-0024](docs/adr/0024-capture-in-world-plugin.md)。原 World Capture 桌面组件 2026-11-18 下线，代码已删 |

面向天枢与 Nexus 的两组应用接口：`/v1/task-writeback/*`（会议结论到 Task 的审阅式写回，[接口](docs/task-writeback-v01.md)）；`/v1/world-service/sources/*` 与 `/v1/world-app/service-candidates`（控制面登记的服务来源，只能写到被限定的目标）。公司全局取材见[说明](docs/world-company-context.md)，来源异常提醒（飞书，需配置，默认关）见[说明](docs/world-source-notifications.md)。

### 治理内核与运维

- **治理**：不可变的对象修订与回执，业务、审计与回执同一个事务；每个 scope 一道授权栅栏，行级安全按 scope 生效；允许谁做哪个动作写在库里的激活策略里。证据（legacy 与 Contract-A）进版本化对象存储，库里只存哈希与版本；存储不可用回 503 `EVIDENCE_UNAVAILABLE`，不降级。
- **忙与不可用分开**：等栅栏超时、语句超时、连接池借满回 503 `SERVICE_BUSY` 并带 `Retry-After`，什么都没提交；调用方照说明重试，写入沿用原幂等键。
- **Worker**：持久任务队列（租约、重试、心跳），任务类型是白名单；外部效果在执行时重新校验当前授权。
- **控制面** `tkos-governed-control`：只认迁移所有者身份，单事务、失败全回滚。装 profile、登记与策略，签发、轮换与吊销凭证和邀请码，停写，把 scope 从 0.2 原地升到 0.3，配置服务来源，以及结构核心的两条命令 `install-structure-policy`、`structure-apply`（名册与域的改动按[结构规则](docs/adr/0022-structure-management-by-authorized-people.md)办，改前改后都留历史；暂不开 HTTP）。
- **追踪**：world-mcp 的每次工具调用可发一条 trace 到 Langfuse，默认关（`TKOS_WORLD_MCP_TRACING=langfuse` 才开，私钥只从文件读）；参数与交给 Agent 的返回都记（来源工具只记投影），凭证先抹、单值截到 64 KiB（取上下文的返回截到 2 MiB）；工具根节点另记调用主体的显示名 `principal_name`。远程入口的 sessionId：客户端带了 `threadId` 就按它分组（只存哈希，不存原值），没带时同一主体、同一客户端 15 分钟内的调用算一组；选面结果按凭证记 10 分钟。runtime-api 另有一个开关 `TKOS_RUNTIME_API_TRACING=langfuse`（默认关）：出了回执或失败的治理事务各记一棵树（请求节点记请求与答复的正文，按路由分全文、编号投影、不记三档；挂在 world-mcp 工具节点下的成功请求只记字节数与指纹，正文看上面那个工具节点；直调的请求节点另记客户端，其中成功的读还记取到的对象与事件编号（各至多 50 个）；成功的 `/v1/whoami` 不记；事务节点记要做的动作、结局与读写了哪些表），trace id 跟着 `X-Request-ID` 走；事务都提交、没出回执的请求算读，一个请求至多一条：答复 4xx、5xx 的不看抽样、按失败全记，空的、慢的全记，其余按请求编号抽样，比例 `TKOS_RUNTIME_API_TRACING_READ_SAMPLE_RATE`（`.env` 里是 `RUNTIME_API_TRACING_READ_SAMPLE_RATE`），空着是 0.02；治理事务没拿到连接的 503（池满 `SERVICE_BUSY`，库连不上或没配库 `EVIDENCE_UNAVAILABLE`）也出 ERROR span，不带 scope 与主体，只多记错误码和等连接耗时；world-mcp 另带 W3C `traceparent`（trace id 与 `X-Request-ID` 相同），span 挂在它那条下面；trace id 对不上的、对照表里登记的服务主体带来的 `traceparent` 不认。两个进程的 `service.name` 分别是 `world-mcp`、`runtime-api`，可以各用自己的一对 Langfuse 钥匙，空着退回共用的那对（[部署文件](deploy/offline-release/compose.external.yaml)）。Langfuse 里的生产数据留 30 天，删之前每天留一行只含计数的汇总（[`scripts/langfuse_daily/`](scripts/langfuse_daily/README.md)）。

### 兼容入口

与 0.3、0.2 并存，各自保留对象含义、角色与生效规则，语义互不改写（[ADR-0001](docs/adr/0001-world-protocol-beside-frozen-method.md)）。

- **legacy v0.2**：DRI 交付闭环（派单、v1、退回、v2、验收），[契约](docs/runtime-v0.2-dri-delivery-contract.md)、[联调报告](docs/clark-v0.2-acceptance-report.md)。
- **Contract-A 的 A1**：协议登记、归属与围栏，[说明](docs/runtime-a1-protocol.md)。
- **Clark 只读接口**：`/api/v1/context/*`、`/api/v1/entities*`，走 `ADAPTER_AUTH`。
- **叙述兼容**：`POST /v1/context-graph/narrative`，默认关闭（`TKOS_NARRATIVE_ENABLED`），只读，不产生业务记录，[契约](docs/narrative-convergence-contract.md)。

### 已退役

`tkos.method/0.1`–`0.5`、Workspace 场景、治理工作台与看板读面、A2 公司组合、A3 执行交接已删除，`tkos.world/0.1` 的写入已撤、只留读历史（#245）；对应的写入与路径一律被拒，对接方的影响见 [v0.11.0 发布说明](docs/releases/v0.11.0.md)。

## 部署与发布

- **实例**：`https://world.example.com`（试用，部署目录沿用原代号 world-02）。库在外接的 PostgreSQL，证据在外接的 S3 兼容存储（[ADR-0019](docs/adr/0019-world-external-database.md)）；部署、加域、加主体与调角色见 [deploy/world-02/](deploy/world-02/README.md)，换版用[外接版换版套件](deploy/world-02/external-swap/README.md)（`.env` 按 digest 引用镜像，并检查没有回退到旧名）。正式 profile 尚未放开（[ADR-0008](docs/adr/0008-enterprise-identity-and-formal-profile-path.md)）。
- **Release**：当前为 [v0.12.6](https://github.com/example-org/tkos-ontology-runtime/releases/tag/v0.12.6)（[发布说明](docs/releases/v0.12.6.md)，历史版本见 [docs/releases/](docs/releases/)）。每个架构一个离线包，只含两个镜像 `tkos/world-ontology-runtime`、`tkos/world-ontology-worker`（API 镜像自带备份用的 PostgreSQL 17 客户端，另有一个名字 `tkos/world-ontology-mcp` 只给 world-mcp 用）和外接版部署文件；库与对象存储由使用方提供，Clark 与宿主机 Nginx 不在包内。附件还有 wheel、sdist、`SHA256SUMS` 与 manifest。tag、包版本、离线包与镜像标签用同一个版本号；仓库是私有的，附件要用登录过的 `gh release download` 下载。
- **做法**：[离线包](deploy/offline-release/README.md)、[部署边界](docs/deployment.md)。迁移只追加，升级后要跑 `db-admin grants` 与 `verify`；根目录没有可直接投产的 Compose。

## 代码结构

| 目录 | 用途 |
| --- | --- |
| `src/memory_service_runtime/governed/` | 治理内核：对象、动作、授权、证据与回执，world 0.2、0.3 与 legacy、Contract-A 的实现，OAuth 登录 |
| `src/memory_service_runtime/` | 持久队列与 Worker |
| `src/memory_service_app/` | FastAPI、迁移（只追加）与配置 |
| `src/memory_service/` | 更早的 Memory 核心 |
| `src/adapter/` | 保留的 Clark 只读接口 |
| `src/tkos_world_mcp/`、`src/tkos_world_cli/`、`src/tkos_world_gate/` | `tkos-world-mcp`（含远程入口）、`tkos-world`、`tkos-gate` |
| `plugins/world/`、`plugins/world-capture/` | world 插件包；本机采集插件（Go 启动程序的源码在 `launcher/`） |
| `packages/world-capture/` | 本机来源增量库（Node），留作 world-capture 读取的对照基准 |
| `acceptance/` | 各协议的独立验收矩阵，每个目录有自己的 README；退役家族的在 `_retired/`，不再复跑 |
| `experiments/` | world 0.1、0.2 的播种与实验 |
| `deploy/` | 离线发布与 world 等实例 |
| `docs/` | 契约、ADR、发布说明与验收报告 |

架构与改代码时的约束见 [CLAUDE.md](CLAUDE.md)，贡献约定见 [AGENTS.md](AGENTS.md)。Python 包名 `tkos-memory-service`、模块名与命令名保持兼容。

## 测试

[CI](.github/workflows/ci.yml) 在每次推送 main 与每个 PR 上跑下面这组检查，本地命令相同：

```bash
uv sync --frozen --extra s3
uv run pytest tests -q -m "not db"          # 无库测试，不需要 DATABASE_URL
uv run lint-imports                          # governed 的 import 分层
uvx ruff@0.16.7 check --select E9,F63,F7,F82 src tests acceptance scripts deploy experiments
npm --prefix packages/world-capture test     # 本机来源增量库（Node 22）
python3 acceptance/runtime/infra.py up       # 本机隔离 PostgreSQL＋MinIO；CI 用 attach 接一次性服务容器
python3 acceptance/runtime/infra.py run -- .venv/bin/python -m pytest tests -q -m "db and not owner"
python3 acceptance/runtime/infra.py run --migration -- .venv/bin/python -m pytest tests -q -m owner
uv build
```

要数据库的测试都标了 `db`，没有 `DATABASE_URL` 时直接失败。应用角色那一轮在 RLS 生效下跑全部数据库测试，迁移所有者那一轮只跑标了 `owner` 的。这些测试不代替各协议的独立验收矩阵：矩阵按 `acceptance/` 下各目录的 README 运行，新建隔离库统一用 [`acceptance/isolated_db/database.py`](acceptance/isolated_db/README.md)，不连 54350/54351 的 Clark 联动栈。本地凭据（`.runtime-acceptance/`）与运行产物（`artifacts/`）不提交。

本仓库以独立源代码快照初始化，来源及基线见 [SOURCE_PROVENANCE.md](SOURCE_PROVENANCE.md)。
