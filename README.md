# TKOS Ontology Runtime

TKOS 的企业经营上下文服务：让公司真实的经营信息持续进入同一个地方，人和 Agent 按权限取到带出处的上下文，改动经有权的人确认后带版本写回，供下一次使用。

当前主线是 `tkos.world/0.2`（业务世界模型，2026-09-30 锁版）：

- **写入**：人、系统与 Agent 在运行中记事件、写状态快照、修订对象、开始与交付、提出和流转问题；承诺、确认等门由有权的人记，或经委托代记并留下代记标注。
- **读取**：取对象、状态、事件与列对象；取上下文沿主干组装成带引用的上下文包，每次都留存。
- **接入**：都经 HTTP 面。天枢（即 Clark）直接调 HTTP；Agent 用 `tkos-world-mcp`，人和脚本用 `tkos-world`，见[接入说明](docs/world-onboarding.md)。

world 插件应用通过独立 `/app/mcp` 提供本人对话操作、跨 Agent 已同步工作恢复及获准来源到 Task 的归位，见[接入包](plugins/world/README.md)和[连接说明](docs/world-plugin-connection.md)。来源读取、必要增量转存和重要业务修改分别授权；源码、接入包与真实安装/业务验收分别留证。

底下是同一个治理内核：PostgreSQL 保存权威状态与审计记录，版本化 S3/MinIO 保存原始证据，API 只接受有权限、带版本和幂等键的动作，Worker 执行已授权的外部效果。

现状：0.2 试用实例已上线，供天枢联调与首批业务试用；正式 profile 尚未放开（[ADR-0008](docs/adr/0008-enterprise-identity-and-formal-profile-path.md)），未做生产部署。

## 当前版本

当前 Release 为 [v0.9.2](https://github.com/example-org/tkos-ontology-runtime/releases/tag/v0.9.2)，是补丁版：远程 MCP 认凭证时报客户端、密码至少 8 个字符（#273），没有迁移，见[发布说明](docs/releases/v0.9.2.md)；v0.9.1 修了授权服务 issuer 的结尾斜杠（#270）。v0.9.0 在 v0.8.4 之上加远程 MCP 与邮箱加密码登录（ADR-0017），带一个追加迁移（迁移头 0043 → 0044）：

- world 在 `/mcp` 用 Streamable HTTP 提供 MCP，同事在 Codex 或 Claude Code 里填地址、在浏览器里用邮箱和密码登录，本机不装客户端；
- world 自己的 OAuth 授权服务，签出的令牌就是本人的一枚 world 凭证；设密码与重设用绑邮箱的一次性邀请码；
- 部署多一个 `world-mcp` 容器（给了对外地址才起），镜像带 mcp 依赖。

冻结的契约、登记与 profile 钉定都没变，`tkos.world/0.3` 仍是 2026-10-15 的锁版。升级会应用 0044，回退要整库恢复。见[发布说明](docs/releases/v0.9.0.md)与[离线验收](docs/releases/v0.9.0-offline-acceptance.md)；Task 写回、邀请码领凭证见 [v0.8.4](docs/releases/v0.8.4.md)，更早的见各版发布说明。tag、包版本、离线包与镜像标签用同一个版本号。仓库是私有的，Release 附件要用登录过的 `gh release download` 下载。

## World 0.2

- **契约**：[tkos-world-0.2.md](docs/contracts/tkos-world-0.2.md)，登记与 profile 见 [world-registry-0.2.json](docs/contracts/world-registry-0.2.json)、[world-profile-0.2.json](docs/contracts/world-profile-0.2.json)，钉定哈希见[锁版检查点](docs/world-v02-freeze-checkpoint.md)。契约、登记或 profile 再改，都要追加重钉迁移。
- **接入**：[接入说明](docs/world-onboarding.md)（Codex、Claude Code 经 `tkos-world-mcp`），[命令行](docs/world-cli.md)，[MCP 与 Codex](docs/world-mcp-codex.md)，给天枢的 [HTTP 请求与返回示例](docs/world-v02-tianshu-examples.md)。
- **试用实例 world**：`https://world.example.com`。部署、加域、加主体与调角色见 [deploy/world-02/](deploy/world-02/README.md)（部署目录沿用原代号 world-02）。
- **独立验收**：[acceptance/world_v02/](acceptance/world_v02/README.md)。决策记录在 [docs/adr/](docs/adr/)。

## 其他协议（兼容与回归）

与 0.2 并存，各自保留对象含义、角色与生效规则，语义互不改写（[ADR-0001](docs/adr/0001-world-protocol-beside-frozen-method.md)）。

| 协议 | 是什么 | 状态 | 文档 |
| --- | --- | --- | --- |
| `tkos.world/0.1` | 0.2 的前一版：九类对象、内容块、状态快照与事件，按主干组装上下文 | v0.5.0；联调实例 world-lab 2026-10-08 起停用 | [契约](docs/contracts/tkos-world-0.1.md)、[验收报告](docs/world-v01-acceptance-report.md) |
| `tkos.method/0.5` | 按本体 v0.7 把 M1 对象落进正式链 | 已冻结 | [契约](docs/contracts/tkos-method-0.5.md)、[状态](docs/method-05-implementation-status.md) |
| `tkos.method/0.4`、`tkos.workspace/0.2` | CEO Agent 立项、Agreement 全体确认、多 PCO 整组激活；无业务锚点的独立来源场景 | v0.4.0，已冻结 | [契约](docs/contracts/tkos-method-0.4.md)、[workspace 0.2](docs/contracts/tkos-workspace-0.2.md)、[验收矩阵](docs/method-04-acceptance-matrix.md) |
| `tkos.method/0.3` | Architecture、Operating State、Problem 移交 M1A | v0.3.0 | [接口包](docs/runtime-anchors-v03-integration.md)、[契约](docs/contracts/tkos-method-0.3.md) |
| `tkos.method/0.1`、0.2 | M1A 战略研究与更新、M1B 经营目标核对与定稿；0.2 生命周期 | 历史基线 | [API](docs/runtime-method-api.md)、[验收报告](docs/runtime-method-acceptance-report.md)、[0.2 对照](docs/runtime-lifecycle-v02-integration.md) |
| `tkos.workspace/0.1` | Clark 月度核对、周进展与会议工作面的场景接口 | v0.3.0 | [伙伴接入契约](docs/clark-workspace-integration.md) |
| Contract-A（A1–A3） | 协议治理、公司组合、DRI–IC 执行交接 | 实验 profile | [A2 API](docs/runtime-a2-api.md)、[A3 API](docs/runtime-a3-api.md)、[A3 验收](docs/runtime-a3-acceptance-report.md) |
| legacy v0.2 | DRI 交付闭环：派单、v1、退回、v2、验收 | Clark 本地联调已通过 | [契约](docs/runtime-v0.2-dri-delivery-contract.md)、[联调报告](docs/clark-v0.2-acceptance-report.md) |

另有一个默认关闭的本机入口：[叙述兼容](docs/narrative-convergence-contract.md)（`POST /v1/context-graph/narrative`，`TKOS_NARRATIVE_ENABLED`）。

## 代码结构

| 目录 | 用途 |
| --- | --- |
| `src/memory_service_runtime/governed/` | 治理内核：对象、动作、授权、证据与回执，各协议的实现 |
| `src/memory_service_runtime/` | 持久队列与 Worker |
| `src/memory_service_app/` | FastAPI、迁移（只追加）与配置 |
| `src/memory_service/` | 更早的 Memory 核心 |
| `src/adapter/` | 保留的 Clark 只读兼容接口 |
| `src/tkos_world_mcp/`、`src/tkos_world_cli/` | `tkos-world-mcp` 与 `tkos-world` |
| `acceptance/` | 各协议的独立验收矩阵，每个目录有自己的 README |
| `experiments/` | world 0.1、0.2 的播种与实验 |
| `skills/` | 给 Codex、Claude Code 装的 skill：`tkos-world` 通用入口，`tkos-world-daily` 把每日进展写进本体 |
| `deploy/` | 离线发布与 world 等实例 |
| `docs/` | 契约、ADR、发布说明与验收报告 |

架构与改代码时的约束见 [CLAUDE.md](CLAUDE.md)，贡献约定见 [AGENTS.md](AGENTS.md)。Python 包名 `tkos-memory-service`、模块名与命令名保持兼容。

## 测试

[CI](.github/workflows/ci.yml) 在每次推送 main 与每个 PR 上跑下面这组检查，本地命令相同：

```bash
uv sync --frozen --extra s3
uv run pytest tests -q -m "not db"          # 无库测试，不需要 DATABASE_URL
uvx ruff@0.16.7 check --select E9,F63,F7,F82 src tests acceptance scripts deploy experiments
python3 acceptance/runtime/infra.py up       # 本机隔离 PostgreSQL＋MinIO；CI 用 attach 接一次性服务容器
python3 acceptance/runtime/infra.py run -- .venv/bin/python -m pytest tests -q -m "db and not owner"
python3 acceptance/runtime/infra.py run --migration -- .venv/bin/python -m pytest tests -q -m owner
uv build
```

要数据库的测试都标了 `db`，没有 `DATABASE_URL` 时直接失败。应用角色那一轮在 RLS 生效下跑全部数据库测试，迁移所有者那一轮只跑标了 `owner` 的。这些测试不代替各协议的独立验收矩阵：矩阵按 `acceptance/` 下各目录的 README 运行，新建隔离库统一用 [`acceptance/method_v05/database.py`](acceptance/method_v05/README.md)，不连 54350/54351 的 Clark 联动栈。本地凭据（`.runtime-acceptance/`）与运行产物（`artifacts/`）不提交。

## 部署与来源

离线包含 Runtime API、Worker、PostgreSQL 17＋pgvector、MinIO Server 与 MinIO Client 五类镜像，Clark 与宿主机 Nginx 不在包内；历史版本的发布说明在 [docs/releases/](docs/releases/)。远程试点还要环境初始化与部署验收，见[部署边界](docs/deployment.md)；根目录没有可直接投产的 Compose。

本仓库以独立源代码快照初始化，来源及基线见 [SOURCE_PROVENANCE.md](SOURCE_PROVENANCE.md)。
