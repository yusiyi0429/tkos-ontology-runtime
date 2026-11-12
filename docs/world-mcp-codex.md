# tkos-world-mcp：在 Codex CLI 里读写业务世界

> 本机 MCP 和远程 `/mcp` 在 2026-11-20 18:00（UTC+8）下线，成员改用 world 插件（`/app/mcp`），迁法见[接入说明](world-onboarding.md)。本页留作维护参考。

`tkos-world-mcp` 是 tkos.world 的 stdio MCP server，暴露所选契约版本的 Agent 面：默认 `auto` 跟随 scope（同远程 MCP），`TKOS_WORLD_CONTRACT_VERSION` 也可以钉死 tkos.world/0.2 或 0.3（见[选 0.2](#选-02)、[选 0.3](#选-03)、[auto](#auto跟随-scope)）。它持一个 Agent 身份的凭证，把工具调用转发到现有 HTTP 面；不连数据库、不判权、不做事务（ADR-0004）。写入内容与三项声明由 HTTP 面校验，拒绝原样返回。

## 远程 MCP（0.9.0 起）

world 在 `https://world.example.com/mcp` 用 Streamable HTTP 提供同一套工具（`tkos-world-mcp-remote`，ADR-0017）。本机不装、不设环境变量；客户端按 MCP 授权规范自己找到登录页（`/.well-known/oauth-protected-resource/mcp` → `/.well-known/oauth-authorization-server`），在浏览器里用邮箱和密码登录（跳转地址不是本机的 `127.0.0.1`、`[::1]`、`localhost` 的，登录后还要在确认页点「允许」，#311），拿到的令牌就是你本人的一枚 world 凭证（90 天，不替换别的客户端的凭证，同一 client 再登录则上一枚作废；无刷新令牌；可经 `/revoke` 吊销自己这枚）。接法见[接入说明第零节](world-onboarding.md)。

和本机入口的差别：

- 每个会话用你自己的凭证；凭证无效、过期、被吊销是 401，客户端会提示重新登录；world 忙是 503 `SERVICE_BUSY`，带 `Retry-After` 和要等的秒数；world 连不上是 503 `HTTP_UNAVAILABLE`。
- 每个会话按 scope 自动选 0.2 或 0.3 的工具（相当于 `auto`），只读凭证只有读工具；认不出 scope 的版本时没有工具，调用报 `CONTRACT_UNKNOWN`；认的时候 world 正忙，调用报 `SERVICE_BUSY`。认不出不记住，下次调用再认。
- 不做客户端版本比对（服务端和工具同一个版本）。
- 运行日志写在 world 主机上，字段同下文「运行日志」，另记主体，保留 30 天。

## 安装

MCP SDK 在可选依赖组 `mcp` 里，服务本身的安装不带它：

```sh
uv sync --frozen --extra s3 --extra mcp   # 仓库内：在常用的 s3 之外加上 mcp（uv sync 按给出的组精确同步）
pip install 'tkos-memory-service[mcp]'     # 从 wheel 安装
```

开发依赖组已含 mcp，所以只跑测试时照常 `uv sync --frozen --extra s3` 即可。

没装这个组时运行 `tkos-world-mcp` 会直接提示缺少可选依赖。

## 环境变量

| 变量 | 必填 | 含义 |
|-|-|-|
| `TKOS_WORLD_API_URL` | 是 | HTTP 面的地址，例如 `http://127.0.0.1:8010` |
| `TKOS_WORLD_AGENT_TOKEN` | 是 | Agent 身份的 Bearer 凭证；该身份须在 scope 内有生效的角色指派，写快照还须在主体所在域持 AGENT 角色。启动时会核对它是谁的，见[启动自检](#启动自检) |
| `TKOS_WORLD_CONTRACT_VERSION` | 否 | 契约版本：`auto`（不设或为空时的默认，启动时跟随 scope，见 [auto](#auto跟随-scope)）、`tkos.world/0.3`、`tkos.world/0.2`，或 `tkos.world/0.1`（写入已退役，#245），只认这几个写法；其余取值启动即退出（退出码 2） |
| `TKOS_WORLD_MCP_LOG_DIR` | 否 | 运行日志目录，默认 `artifacts/world-mcp-runs`（相对启动目录，本地产物，不入库） |

## 启动自检

启动时先调 `GET /v1/whoami`（ADR-0010），按答复处理：

- 凭证属于人：拒绝启动（退出码 2），提示换成 Agent 自己的凭证；
- 只读凭证：只暴露读工具；
- 凭证无效、过期或已吊销，主体没有生效的角色指派，HTTP 面连不上或答非所问：都拒绝启动；
- 服务端早于 whoami（返回 404）：照常启动，只在 stderr 提示。

这是防配错的护栏，不是安全边界。以前 HTTP 面连不上时也能启动，到调用时才报错；现在启动时就退出。选 `auto` 时，自检之后再列一个对象认 scope 的契约版本，最后才按凭证的访问级别收窄工具（见 [auto](#auto跟随-scope)）。

自检之后还比一次客户端版本（#233，0.8.4 起）：取 `GET /v1/world/client` 的清单，本机装的包和服务端发的那一版不同，就在 stderr 打一句，并附在第一次工具调用的结果后面（另起一条文字，原来的答复照旧是第一条）。本机较旧时叫人跑 `tkos-world update`（Windows 上给 `python -m` 那一行），较新时说不用处理。服务端没提供客户端、拒绝、不可达或清单不成形都不提示，最多等 5 秒，不影响启动。

## Codex CLI 配置

在 `~/.codex/config.toml`（或项目的 `.codex/config.toml`）里加一段。Codex 给 stdio server 只传一小组固定的环境变量，其余要在 `env` 里写明或在 `env_vars` 里点名透传；凭证用 `env_vars` 从启动 Codex 的 shell 透传，不要写进配置文件：

```toml
[mcp_servers.tkos-world]
command = "/path/to/tkos-ontology-runtime/.venv/bin/tkos-world-mcp"
cwd = "/path/to/tkos-ontology-runtime"
env_vars = ["TKOS_WORLD_AGENT_TOKEN"]
tool_timeout_sec = 150   # 写入是 prepare 加 commit 两次请求，每次最长 60 秒

[mcp_servers.tkos-world.env]
TKOS_WORLD_API_URL = "http://127.0.0.1:8010"
TKOS_WORLD_MCP_LOG_DIR = "artifacts/world-mcp-runs"
```

直接指向虚拟环境里的脚本，不经 `uv run`：启动时不会顺带重新同步依赖。启动 Codex 前在 shell 里 `export TKOS_WORLD_AGENT_TOKEN=...`。接 0.2 时在 `[mcp_servers.tkos-world.env]` 里另加 `TKOS_WORLD_CONTRACT_VERSION = "tkos.world/0.2"`（0.3 写 `"tkos.world/0.3"`，跟着 scope 切换写 `"auto"`）；不写即 `auto`。

## 工具

下面是 0.1 的七个工具（显式选 `tkos.world/0.1` 时；读照旧，写入由 HTTP 面答 409 `PROTOCOL_NOT_SUPPORTED`，#245）；选 0.2 时的工具见[选 0.2](#选-02)。名称与参数和 HTTP 面一一对应；门动作（承诺、确认、标核心战役）、指派与建关系不暴露，只走 HTTP（契约第 9 节写的是工作台或 HTTP，但本机治理工作台目前不办理 world 的动作），调用不在清单里的工具在发请求之前就返回 `INVALID_ARGUMENTS`。

| 工具 | HTTP | 参数 |
|-|-|-|
| `world_get_object` | `GET /v1/world/objects/{object_id}` | `object_id`，可选 `version` |
| `world_get_context` | `POST /v1/world/objects/{object_id}/context` | `object_id`、`question`，可选 `budget`（`max_chars`、`max_events_per_object`）、`recent_days` |
| `world_get_events` | `GET /v1/world/objects/{object_id}/events` | `object_id`，可选 `since`（带时区的时刻） |
| `world_get_state` | `GET /v1/world/objects/{object_id}/state` | `object_id`，可选 `as_of`（带时区的时刻） |
| `world_revise_object` | 动作 `world_revise_object` | `target`（`object_id`、`revision_id`、`expected_version`，取自取对象返回的 `object_id`、`revision_id`、`object_version`）、`payload`（合并补丁）、`declaration`，可选 `idempotency_key` |
| `world_refresh_state` | 动作 `world_refresh_state` | `payload`（`title`、`subject_ref`、`as_of`、三块）、`declaration`，可选 `idempotency_key` |
| `world_record_event` | 动作 `world_record_event` | `category`、`subject_refs`、`occurred_at`、`content`，更正另带 `supersedes_event_id`；`declaration`，可选 `idempotency_key` |

取上下文成功时，工具只交给模型四项（实验报告建议 1）：

- `context_pack_id`：这次落表的上下文包；
- `markdown`：渲染后的上下文。开头是六问指引，按问题给出处（引用）；下文沿主干分层列块、单元长期目标经 `goal_ref` 多取一跳的公司级长期目标、最新状态快照与近期事件，事件行写出记录人与被指派者的名字；
- `coverage`：六问覆盖；
- `budget`：预算与用量，另加 `trimmed`，按原因、按类计的裁剪条数，例如 `{"over_budget": {"event": 3}}`，为空即没有裁剪。

分层 JSON、检索计划与钉定信息不交给模型，仍在 HTTP 面的返回与上下文包表里。`question` 只做记录，不影响包的内容，同一问题取一次即可。取上下文失败时与其他工具一样原样返回。

写工具在内部先 `POST /v1/actions/prepare` 再 `POST /v1/actions`，同一条命令、同一个幂等键（不给则每次调用生成一个）；不替调用方补目标、不重试。版本冲突等错误原样返回，调用方重新取对象后再写。HTTP 面不可达时返回 `HTTP_UNAVAILABLE` 并带上这次用的幂等键：写入可能已经提交，用同一个幂等键重放即可，不会重复写。

`declaration` 三项：`scene`（所属 Mission 或 Task 的引用 `<id>@<版本>`）、`trigger`（触发事件的文字）、`human_acceptance`（`{required, acceptor}`，需要人工验收时 `acceptor` 是本 scope 内有效的人）。Agent 写入必须带齐；Agent 的修订只能落在无门类型上，且必须要人工验收并给出验收人。

## 选 0.2

`TKOS_WORLD_CONTRACT_VERSION=tkos.world/0.2` 时，工具是契约第 9.3 节的 Agent 面，五读八写：

| 工具 | HTTP | 参数 |
|-|-|-|
| `world_get_object` | `GET /v1/world/objects/{object_id}` | 同 0.1 |
| `world_get_context` | `POST /v1/world/objects/{object_id}/context` | 同 0.1 |
| `world_get_events` | `GET /v1/world/objects/{object_id}/events` | 同 0.1 |
| `world_get_state` | `GET /v1/world/objects/{object_id}/state` | 同 0.1 |
| `world_list_objects` | `GET /v1/world/objects` | 都可选：`unit_id`（责任单元的对象 id）或 `domain_id`、`type`、`period`（`YYYY-MM`）、`external_system` 与 `external_id`、`limit`（默认 50，最多 100）、`cursor`（上一页的 `next_cursor`） |
| `world_record_event` | 动作 `world_record_event` | `category`、`subject_refs`（对象或组件形式）、`occurred_at`、`content`，更正的 `category` 为 `correction` 并带 `supersedes_event_id`；`declaration`，可选 `idempotency_key` |
| `world_refresh_state` | 动作 `world_refresh_state` | `payload`（外壳：`title`、`subject_ref`、`as_of`、可选 `period`、`payload_type`、`source_event_refs`（`event:<事件 id>`，至少一条）、`blocks`）、`declaration`，可选 `idempotency_key` |
| `world_revise_object` | 动作 `world_revise_object` | `target`、`payload`（合并补丁，组件按 id 合并）、`declaration`，可选 `idempotency_key` |
| `world_start` | 动作 `world_start` | `target`（已成立的 Mission，作为 Owner 的 Agent；或指派给自己的 Activity），可选 `content`；撤回带 `outcome: "withdrawn"` 与 `supersedes_event_id`；`declaration`，可选 `idempotency_key` |
| `world_deliver` | 动作 `world_deliver` | `target`（自己负责的 Activity），其余同 `world_start` |
| `world_raise_issue` | 动作 `world_raise_issue` | `issue_ref`（问题组件的组件引用 `<快照 id>@<版本>#issues/<组件 id>`），可选 `content`；`declaration`，可选 `idempotency_key` |
| `world_route_issue` | 动作 `world_route_issue` | `issue_ref`、`to_principal_id`（承接人，须是 scope 内有效的人，不限单元），其余同 `world_raise_issue` |
| `world_return_issue` | 动作 `world_return_issue` | 同 `world_raise_issue`（作为路由者退回形成，`content` 写要补齐什么） |

与 0.1 的差别：

- 读的端点不变，HTTP 面按对象绑定的契约版本出形状。0.2 对象分三组：`business`（类型、版本与修订 id、`object_version`、属性、关系、块与组件、组件台账、正式内容指针、进行中的一轮）、`identity`（责任人、当前有效的委托）、`records`（生命周期与推出它的事件、最新状态快照、主受影响对象是它且还没处置的问题 `open_issues`）。修订、开始、交付的 `target` 取 `business` 组里的 `object_id`、`revision_id` 与 `object_version`（作 `expected_version`）。
- 写入的 `contract_version` 是 `tkos.world/0.2`；多了开始、交付与问题的提出、路由、退回形成。`declaration` 的 `scene` 可以是任一业务对象（0.1 只认 Mission 或 Task）。Agent 修订有门对象只能改活动块与活动属性；触及正式块或正式属性时，声明必须要求人工验收并给出验收人。Agent 记的 Activity 交付由 Task 的责任人验收。
- 门、指派、建关系、建对象、关注标记、问题的承接与处置、代记一律不暴露：调用这些工具，或给写工具带 `on_behalf_of`，在发请求之前就返回 `INVALID_ARGUMENTS`。代记只走 HTTP（契约第 14 节）。
- 问题（#61，契约第 13 节）：问题是主受影响对象某条状态快照 `issues` 块里的问题组件，身份是（主受影响对象，组件 id），后续快照带同一个 id 是同一个问题。三个问题工具不带 `target`，以 `issue_ref` 指明问题；Agent 作为 MF（在主受影响对象所在域持 AGENT）提出、路由与退回形成。正在处理的问题不能重复提出，已处置的不再提出（复发用新 id 并在 `content` 里引用原问题）；承接与处置由承接人本人经 HTTP 记。
- 多了列对象（#63）：返回 `{"items": [对象头…], "next_cursor"}`，对象头是 id、类型、类别、标题、版本（`version`、`revision_id`、`object_version`）、生命周期、域、外部引用与契约版本，不带块与组件；要内容时再取对象。周期口径、外部引用查找与分页见《接口变化清单》第十项。
- 取上下文照旧只交出 `context_pack_id`、`markdown`、`coverage`、`budget` 四项；Markdown 里的引用细到组件，事件写成 `event:<事件 id>`。
- 运行日志字段不变，引用多识别组件与事件两种形式（见下节）。

## 选 0.3

`TKOS_WORLD_CONTRACT_VERSION=tkos.world/0.3` 时，契约 Agent 面上的工具与选 0.2 完全相同：五读八写，名字与参数一个不差（契约 0.3 第 9.3 节，登记 `agent_face` 两版相同）；另多两个读工具，都在锁版契约之外：事件检索 `world_find_events` 与等我记的门 `world_pending_gates`（见下）。写入的 `contract_version` 是 `tkos.world/0.3`，几个工具的说明按 0.3 改了：

- `world_deliver`：交付即完成，Activity 直接进入已关闭，不再由人验收；人工把关靠计划内的治理点，Task DRI 要纠正就提问题或重开。撤回自己记的交付，Activity 回到进行中。
- `world_get_object`、`world_list_objects`：生命周期没有已交付、调整中；scope 升级时停在这两个状态、此后还没有新状态的对象，生命周期另带 `upgraded_from`（升级前的契约版本、0.2 状态与中文名、推出它的事件），否则为 `null`。`protocol.contract_version`、对象头的 `contract_version` 是对象绑定的版本。
- `world_get_context`：「现在怎样」里，升级时被对照表改过状态的写出升级前的状态。
- `world_get_events`：升级过的对象，事件跨两个版本，升级前的照 0.2 的种类给出（例如 `deliver`、`accept`、`reject`），之后的按 0.3（例如 `complete`、`plan.confirmed`）。
- `world_revise_object`：Agent 碰不到有门对象的正式块与 DRI 维护块（Mission 计划成立后只有 Mission DRI 本人能改）。
- `world_start`：Mission 作为 Mission DRI 的 Agent 开始（0.2 说明里叫 Owner），规则不变。

不在面上的：确认完成（Task、Mission 的完成只由对象 DRI 本人确认，可按委托代记）、确认 Task 计划、确认治理点变更、确认 Task 改动、再确认 Mission、重开、取消，以及 0.2 才有的验收通过与退回；调用它们、或给写工具带 `on_behalf_of`，在发请求之前就返回 `INVALID_ARGUMENTS`。运行日志同 0.2。只有 scope 已升级到 0.3 时才选它；不想跟着切换改配置，用 `auto`。

事件检索 `world_find_events`（#201，锁版契约之外的读接口，见 [ADR-0012](adr/0012-read-interfaces-beside-locked-contract.md)）：

| 工具 | HTTP | 参数 |
|-|-|-|
| `world_find_events` | `GET /v1/world/events` | 都可选：`category`、`occurred_from` 与 `occurred_to`（带时区，两端都含）、`subject`（对象 id，含它的组件）、`principal`（记录者）、`on_behalf_of`（被代记的人）、`cites`（事件 id，或引用形式 `event:<事件 id>`）、`q`（`content.text` 里的子串）、`limit`（默认 50，最多 100）、`cursor`（上一页的 `next_cursor`） |

- 跨对象查事件，每条与 `world_get_events` 同一个样子（迟记、被更正与被撤回关系、代记信息、产生它的动作）；返回 `{"items", "next_cursor"}`，按发生时刻升序。参数原样作查询参数，组合是「且」。
- `cites` 只看一层，取三样：这条事件本身；`content.refs` 引用了它的事件（会后另记的补充）；`supersedes_event_id` 指向它的事件（更正它的外部事件，以及撤回它的门事件、生命周期事件）。一场会连同会后的补充与更正一次取全。会议条目的确认（以后的 C4）不在 `cites` 里。
- `q` 原样匹配，区分大小写，中文不分词。
- 给了 `subject` 时迟记按这个对象算，与 `world_get_events` 逐条相同；不给时按事件自己挂的任一对象算。
- 是读工具：只读凭证也有它，运行日志里检到的事件算读到（进 `read_event_ids`）。不认识的参数在发请求之前就是 `INVALID_ARGUMENTS`；`limit` 传成字符串的照下节解析。0.2 的面上没有它。

等我记的门 `world_pending_gates`（#204，锁版契约之外的读接口，见 [ADR-0013](adr/0013-pending-gates-judged-by-the-commit-path.md)）：0.3 的面（含 `auto` 选了 0.3）才有，不在登记的 `agent_face` 里；是读工具，只读凭证同样有。

| 工具 | HTTP | 参数 |
|-|-|-|
| `world_pending_gates` | `GET /v1/world/gates/pending` | `principal`（必填）：要看的那个人的主体 id |

- MCP 的凭证是 Agent 的，不是人的，所以 `principal` 必填；没给或不是 id，在发请求之前就返回 `INVALID_ARGUMENTS`。world 读按 scope 全读，可以看任何人的。
- 返回原样交出，分两张表：
  - `gates`：等他记的门，现在能记的，与被守卫拦着的；
  - `optional`：再确认与关注标记，只列能记的。
- 每项给对象头、门（动作、中文名、登记的谁记）、逐个结果的 `recordable`、`candidate_source`、`waiting_since`：
  - 被拦的结果在 `blocked_by` 里写守卫、说明，以及它在等谁的哪道门（`waiting_on`）；
  - `candidate_source` 是候选来源：门钉的修订 `pins`、确认接受时写回的候选所在的承诺事件、对象最新的状态快照；
  - `waiting_since` 是对象进入当前状态（或开这一轮）的事件与时刻。
- 判定走提交时的判权：清单说能记的，那个人去 prepare 就能过；清单说被拦的，prepare 被同一条守卫拒。只读，什么都不写。
- 指定 Strategy 本轮与确认治理点变更不在清单里。
- 门只由人记：Agent 只能提醒那个人、告诉他被谁拦着，不能替他记。
- 运行日志：对象头与上游的简头不带内容，不算读到，`read_refs` 为空；门钉的修订进 `refs`，事件 id 进 `event_ids`。

门的请求（#208）：要某人过一道门，用 `world_record_event` 记一条「请求」外部事件，写法见[命令行说明「门的请求」](world-cli.md#门的请求约定)；他用 `tkos-gate … --request <请求事件 id>` 记门时，门事件引用它，`world_find_events` 的 `cites` 填请求事件就能一并取到。

## auto：跟随 scope

一个 scope 原地升级到 0.3 是一个事务：它的全部 world 对象一起切过去，切换后这个 scope 的写入一律要带 `tkos.world/0.3`，还声明 0.2 的写入被拒（契约 0.3 第 1.1、1.2、1.6 节）。`TKOS_WORLD_CONTRACT_VERSION=auto` 时：

- 启动自检（whoami）通过后，`GET /v1/world/objects?limit=1`，取第一项的 `contract_version`：是 `tkos.world/0.2` 就暴露 0.2 的面，是 `tkos.world/0.3` 就暴露 0.3 的面，stderr 打一行选了哪版；然后照常按凭证的访问级别收窄（只读凭证只留读工具）。这一次探测用的是现有的列对象端点，不是新接口。
- 认不出就拒绝启动（退出码 2），不猜、不回退：列对象被拒（例如服务端早于 0.2，没有这个端点）、scope 里还没有对象、第一项是 0.1 的。这时显式写 `tkos.world/0.2` 或 `tkos.world/0.3`。
- 只在启动时选一次，不进运行日志。scope 在进程运行中途升级的，之前起的进程还按 0.2 声明，写入被 HTTP 面拒绝（`PROTOCOL_BINDING_CONFLICT`、`PROTOCOL_NOT_SUPPORTED`、`PROTOCOL_WRITE_DISABLED`，什么都不写），重启后就是 0.3 的面。`codex exec` 与定时任务每次运行通常起新进程。
- 显式写了版本的不探测，照写的版本出面。

scope 升级到 0.3 时同事要做的：

1. 升级之前：`tkos-world update` 装上支持 0.3 的版本（旧版本不认 `auto`，MCP 会起不来），把 MCP 配置里的 `TKOS_WORLD_CONTRACT_VERSION` 改成 `auto`（shell 配置里也设了的一起改），彻底重启 Codex 与 Claude Code。这时 scope 还在 0.2，`auto` 选的是 0.2 的面。
2. 升级那天：不改配置；升级前就开着的会话重启一次。
3. 没改成 `auto`、还写死 `tkos.world/0.2` 的：升级之后每次写入都被拒，改成 `auto`（或 `tkos.world/0.3`）再重启。

## 参数传成 JSON 字符串时

新版 Codex 会把不收字符串的参数当 JSON 字符串传，例如 `"declaration": "{\"scene\": …}"`、`"version": "2"`。tkos-world-mcp 在校验参数之前先把它们解析回来，三个契约版本相同：

- 只看 schema 类型里没有 `string` 的参数：对象（`target`、`payload`、`content`、`budget`）、数组（`subject_refs`）、整数（`version`、`recent_days`、`limit`），以及对象或 null（`declaration`）。类型里有 `string` 的参数一律不动。
- 传来的是字符串，就按严格的 JSON 解析（不认 `NaN`、`Infinity`）；解析出的类型是 schema 允许的才换上，例如 `declaration` 收对象或 null，`"null"` 也会换成 null。解析不了、类型不对的（例如 `"[]"` 给 `declaration`、`"1.5"` 给 `version`）原样交给校验，照旧返回 `INVALID_ARGUMENTS`，报错与以前相同。
- 换上之后按 schema 往下一层同样处理：对象里 schema 写了的字段（`target.expected_version`、`budget.max_chars`）、数组里有 items schema 的元素。外层解析出来、里层不合的，报错说的是解析出来的里层。
- schema 不改，`tools/list` 交给客户端的与以前相同；今天能用的写法一个都不变，因为会被换掉的值原本都过不了校验。换上之后与客户端直接传 JSON 值一样，发到 HTTP 面的请求逐字相同。

为了早发现客户端变了：

- 运行日志每行记 `client` 与 `coerced`（见[运行日志](#运行日志)）。`coerced` 一直为空、某天出现了某个参数，说明客户端改了传法；`client` 的版本变了，对一下前后的 `coerced` 与报错。
- `INVALID_ARGUMENTS` 的报错带 `client`，例如 `{"error": {"code": "INVALID_ARGUMENTS", "message": "'x' is not of type 'integer'", "client": {"name": "codex-mcp-client", "version": "…"}}}`。
- 第一次工具调用时在 stderr 打一行 `tkos-world-mcp: first tool call from <名字> <版本>.`。
- 客户端是握手时 `clientInfo` 报的名字与版本，Codex 报 `codex-mcp-client` 和它自己的版本；没报（mcp 新协议的请求信封里它是可选的）记 `null`。启动自检在握手之前，那时还不知道客户端，所以自检里没有它。

## 运行日志

每个进程一个 JSONL 文件，每次工具调用一行：`at`（UTC）、`session`、`seq`、`tool`、`arguments`（传成 JSON 字符串又解析回来的，记解析之后的）、`coerced`（这次解析回来的参数路径：顶层参数写名字，往下用 `.` 接字段、`[i]` 接下标，例如 `["declaration", "target.expected_version"]`；没有为 `[]`）、`client`（握手时客户端报的 `{"name", "version"}`，没报为 `null`）、`status`（HTTP 状态；没拿到 HTTP 答复为 null）、`error_code`、`refs`（返回里出现的引用 `<id>@<版本>[#块]`）、`event_ids`、`chars`（交给调用方的字符数；取上下文成功时是上面四项的紧凑 JSON）；写入另有 `idempotency_key`；取上下文另有 `context_pack_id` 与 `used_chars`（渲染后 Markdown 的字符数），其 `refs`、`event_ids` 与下面的 `read_refs`、`read_event_ids` 都按 HTTP 面返回的上下文包本身算：交出去的 Markdown 就是这个包渲染的，检索计划里裁掉的条目与主干上钉定的旧版本不计入。四个读工具另有 `read_refs` 与 `read_event_ids`：带着内容回来的对象版本、块与事件，也就是对象视图（取对象，连同它顺带返回的最新快照；取状态的快照；上下文包里一层的对象、状态与多取一跳的对象）、块视图（空块读到的是标准句）与事件视图；块内引用、关系、`referenced_by`、`supersedes`、生命周期里钉的事件只以引用形式出现，只进 `refs` 与 `event_ids`。凭证不进日志；日志写不进去只在 stderr 提示。

选 0.2、0.3 时字段不变，引用按 0.2 的四种业务形式识别（契约第 5 节，0.3 相同）：对象 `<id>@<版本>`、块 `<id>@<版本>#<块>`、组件 `<id>@<版本>#<块>/<组件>` 与事件 `event:<事件 id>`，组件引用整条记下，不截到块；`read_refs` 另含随块带着内容回来的组件（块内与组件里引用的组件只进 `refs`）；推出生命周期的事件、快照的来源事件与委托的登记事件只以引用形式出现：进 `event_ids`，写成 `event:<事件 id>` 的另进 `refs`，不进 `read_event_ids`。列对象返回的对象头不算读到内容：`read_refs`、`read_event_ids` 为空，对象头里推出生命周期的事件只进 `event_ids`。

实验指标（召回、可追溯、预算、确定性）从这里算，「取到」按 `read_refs` 与 `read_event_ids`。`codex exec` 每次运行都会起一个新的 server 进程，所以一次运行对应一个日志文件和一个 `session`。
