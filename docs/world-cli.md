# tkos-world：在命令行里读写业务世界

`tkos-world` 是 tkos.world 的命令行，HTTP 面的薄封装，默认 `auto` 跟随 scope（同远程 MCP），`TKOS_WORLD_CONTRACT_VERSION` 也可以钉死 tkos.world/0.2 或 0.3（见[选 0.2](#选-02)、[选 0.3](#选-03)、[auto](#auto跟随-scope)）。它持一枚凭证，把子命令转发到现有 HTTP 面，返回的 JSON 原样打到标准输出；不连数据库、不判权、不补目标、不重试。它在基础安装里，只依赖 httpx：仓库内 `uv sync --frozen --extra s3` 之后即有 `.venv/bin/tkos-world`，从 wheel 安装 `tkos-memory-service` 也带它。

只做 Agent 面，与选同一版本的 [`tkos-world-mcp`](world-mcp-codex.md) 暴露同样的操作。0.1 是七个：四读（取对象、取上下文、取事件、取状态，另有取子对象）加三写（记外部事件、写状态快照、修订无门对象）。门动作、指派、建关系与建对象不暴露：0.1 的 `act` 只接受 `world_record_event`、`world_refresh_state`、`world_revise_object`，其余动作名在发请求之前就以用法错误拒绝；人记门与指派只走 HTTP：本人用自己的凭证记，0.2 另可经委托代记；本机治理工作台目前不办理 world 的动作。允许的动作之内能做什么仍由凭证的身份决定，由 HTTP 面判权。与 MCP 的差别：CLI 给人和脚本用，不记运行日志，取上下文返回 HTTP 面的完整响应。

## 环境变量

| 变量 | 必填 | 含义 |
|-|-|-|
| `TKOS_WORLD_API_URL` | 是 | HTTP 面的地址，例如 `https://world-lab.example.com` |
| `TKOS_WORLD_TOKEN` | 是 | Bearer 凭证：一人一枚的本人凭证，和 MCP、`tkos-gate` 用同一枚（ADR-0016）。只从环境变量读，不作命令行参数，免得留在 shell 历史与进程列表里 |
| `TKOS_WORLD_CONTRACT_VERSION` | 否 | 契约版本：`auto`（不设或为空时的默认，写入时跟随 scope，见 [auto](#auto跟随-scope)）、`tkos.world/0.3`、`tkos.world/0.2`，或 `tkos.world/0.1`（写入已退役，#245），只认这几个写法；其余取值退出码 2，什么都不发 |

## 命令

下面是 0.1 的命令（显式选 `tkos.world/0.1` 时；读照旧，写入由 HTTP 面答 409 `PROTOCOL_NOT_SUPPORTED`，#245）；0.2 的差别见[选 0.2](#选-02)。

| 命令 | HTTP | 选项 |
|-|-|-|
| `get <id>` | `GET /v1/world/objects/{id}` | `--version N` 取指定修订 |
| `state <id>` | `GET …/state` | `--as-of <带时区的时刻>` |
| `events <id>` | `GET …/events` | `--since <带时区的时刻>` |
| `children <id>` | `GET …/children` | |
| `context <id>` | `POST …/context` | `--question`（必填，只做记录）、`--max-chars`、`--max-events-per-object`、`--recent-days` |
| `act <动作>` | `POST /v1/actions/prepare`，再 `POST /v1/actions` | 动作只限 `world_record_event`、`world_refresh_state`、`world_revise_object`；`--params`、`--reason`（必填）、`--target`、`--idempotency-key`、`--prepare-only` |
| `update` | `GET /v1/world/client`，再 `GET /v1/world/client/wheel` | `--allow-downgrade`；见[更新本机](#更新本机update) |
| `whoami` | `GET /v1/whoami` | 无；看这枚凭证是谁的：主体、访问级别与到期时间、scope、当前生效的角色指派（不含凭证本身） |

对象 id 必须是 UUID，否则不发请求。取上下文每次调用都在 HTTP 面落一行上下文包。

## 写入

`act` 发的是契约里的动作（`contract_version` 是所选的契约版本，`auto` 时是 scope 里对象绑定的版本），参数与目标按契约原样给 JSON：字面量、`@文件`，或 `-` 从标准输入读。先 prepare，拿到 `expected_versions` 后用同一条命令、同一个幂等键 commit；`--prepare-only` 只做 prepare，什么都不提交。幂等键不给则生成一个。

`--target` 取自 `get` 返回的 `object_id`、`revision_id` 与 `object_version`（作 `expected_version`），修订对象时给；写快照与记外部事件不落在对象上，不给。CLI 不在写入时替你重新取目标：那样会绕过版本检查。版本冲突时重新 `get` 再写。

commit 已经发出而 HTTP 面没有答复时，写入可能已经提交：标准错误里会给出这次用的幂等键，带上 `--idempotency-key` 重放同一条命令即可，不会重复写。

## 输出与退出码

HTTP 面的返回（包括拒绝）原样打到标准输出，JSON 缩进打印；状态码为 4xx、5xx 时另在标准错误打一行 `HTTP <状态码>`。

| 退出码 | 含义 |
|-|-|
| 0 | 成功 |
| 1 | HTTP 面拒绝，或不可达（含 `auto` 列对象时被拒） |
| 2 | 用法不对（缺参数、对象 id 不是 UUID、JSON 解析不了、动作或子命令不在所选版本的 Agent 面之内、0.2 与 0.3 下 `--params` 带 `on_behalf_of`），或缺环境变量、契约版本不认识、`auto` 在 scope 里认不出版本 |

## 选 0.2

`TKOS_WORLD_CONTRACT_VERSION=tkos.world/0.2` 时，命令是契约第 9.3 节 Agent 面里已实现的部分：

| 命令 | 与 0.1 的差别 |
|-|-|
| `get <id>`、`state <id>`、`events <id>`、`context <id>` | 端点与选项不变，HTTP 面按对象绑定的契约版本出形状：0.2 对象分 `business`、`identity`、`records` 三组，引用细到组件（`<id>@<版本>#<块>/<组件>`），事件写成 `event:<事件 id>` |
| `children <id>` | 没有：取子对象不在 0.2 的 Agent 面上（契约第 9.3 节、登记 `agent_face`）。HTTP 面对 0.2 对象已支持（`GET /v1/world/objects/{id}/children`，形状同 0.1，引用细到组件形式），要用直接打 HTTP |
| `list` | 新增，列对象（`GET /v1/world/objects`，契约第 15.2 节）：`--unit-id`（责任单元的对象 id，即它所在的域）或 `--domain-id`、`--type`、`--period`（`YYYY-MM`；Mission 按其周期目标，Task、Activity 按其 Mission）、`--external-system` 与 `--external-id`（按外部引用查找，两者都给时至多一项），`--limit`（默认 50，最多 100）、`--cursor`（上一页的 `next_cursor`）；给了的原样作查询参数，返回 `{"items": [对象头…], "next_cursor"}`，字段见《接口变化清单》第十项 |
| `act <动作>` | 动作是 `world_record_event`、`world_refresh_state`、`world_revise_object`、`world_start`、`world_deliver`、`world_raise_issue`、`world_route_issue`、`world_return_issue`；`contract_version` 为 `tkos.world/0.2` |

- 修订、开始、交付要 `--target`，取 `get` 返回的 `business` 组里的 `object_id`、`revision_id` 与 `object_version`（作 `expected_version`）。开始的目标是已成立的 Mission（Agent 作为 Owner 的 Agent，须在它所在的域持 AGENT）或指派给自己的 Activity；交付的目标是自己负责的 Activity。撤回自己记的开始或交付，`--params` 带 `{"outcome": "withdrawn", "supersedes_event_id": …}`。
- 写入声明的 `scene` 可以是任一业务对象；写状态快照的 `payload` 是 0.2 的外壳（`payload_type`、`source_event_refs` 等，见契约第 7 节）。
- 提出问题、路由问题、退回形成（#61，契约第 13 节）不带 `--target`：`--params` 里以 `issue_ref`（问题组件的组件引用 `<快照 id>@<版本>#issues/<组件 id>`）指明问题，路由另带 `to_principal_id`（承接人，须是 scope 内有效的人，不限单元），可选 `content` 写进事件。Agent 作为 MF（在主受影响对象所在域持 AGENT）记这三个动作。
- 门、指派、建关系、建对象、关注标记、问题的承接与处置不在 `act` 的动作里；代记只走 HTTP，`--params` 带 `on_behalf_of` 在发请求之前以用法错误拒绝。

```sh
export TKOS_WORLD_CONTRACT_VERSION=tkos.world/0.2
tkos-world list --unit-id <责任单元 id> --type Mission --period 2026-10
tkos-world list --external-system tianshu --external-id card:123 | jq -r '.items[0].object_id'
TARGET=$(tkos-world get <activity id> | jq -c '.business | {object_id, revision_id, expected_version: .object_version}')
# start.json：{"declaration": {"scene": "<Task id>@<版本>", "trigger": "…", "human_acceptance": {"required": false}}}
tkos-world act world_start --target "$TARGET" --params @start.json --reason "开始执行"
```

## 选 0.3

`TKOS_WORLD_CONTRACT_VERSION=tkos.world/0.3` 时，契约 Agent 面上的命令与选 0.2 完全相同（契约 0.3 第 9.3 节：0.3 的 Agent 面与 0.2 相同），`act` 的 `contract_version` 为 `tkos.world/0.3`；另多两个读命令，都在锁版契约之外：`find-events`（见[事件检索](#事件检索find-events)）与 `gates`（见[等我记的门](#等我记的门gates)）。差别都在 HTTP 面判的规则与读回的形状上：

- 交付即关闭：Agent 记的 Activity 交付直接进入已关闭，不再由人验收；人工把关靠计划内的治理点，Task DRI 要纠正就提问题或重开。
- Task、Mission 的完成由对象 DRI 本人确认完成（`world_confirm_completion`），只由人记、可按委托代记，不在 `act` 的动作里；确认 Task 计划、确认治理点变更、确认 Task 改动、再确认 Mission 是门，重开、取消也不在。0.2 的验收通过、退回在 0.3 里没有了。
- 修订：Agent 碰不到有门对象的正式块与 DRI 维护块（Mission 计划成立后只有 Mission DRI 本人能改）。
- 读：生命周期没有已交付、调整中；scope 升级时停在这两个状态、此后还没有新状态的对象，`records.lifecycle`（列对象是每项的 `lifecycle`）另带 `upgraded_from`：升级前的契约版本、0.2 状态与中文名、推出它的事件。升级过的对象，取事件里升级前的事件照 0.2 的种类给出。
- 只有 scope 已升级到 0.3 时才选它：没升级的 scope 里声明 0.3 的写入会被拒。不想跟着切换改配置，用 `auto`。

### 事件检索：find-events

`find-events` 打 `GET /v1/world/events`（#201，锁版契约之外的读接口，见 [ADR-0012](adr/0012-read-interfaces-beside-locked-contract.md)），跨对象查事件，每条与 `events` 返回的同一个样子：迟记、`corrected_by` 与 `withdrawn_by`、引用它的事件 `cited_by`、代记信息、产生它的动作。选项都可以不给、可以组合（「且」），给了的原样作查询参数：

| 选项 | 含义 |
|-|-|
| `--category` | 外部事件的类别：`meeting`、`review`、`delivery`、`acceptance`、`other`、`correction` |
| `--occurred-from`、`--occurred-to` | 发生时刻的起止，带时区，两端都含 |
| `--subject` | 对象 id：事件挂在这个对象或它的组件上；给了时迟记按这个对象算，结果与 `events <id>` 逐条相同 |
| `--principal` | 记录者的 principal id |
| `--on-behalf-of` | 被代记的人的 principal id |
| `--cites` | 一条事件，写事件 id 或 `event:<事件 id>`。只看一层，取三样：它本身；`content.refs` 引用了它的事件；`supersedes_event_id` 指向它的事件（更正它的外部事件，以及撤回它的门事件、生命周期事件）。一场会连同会后另记的补充与更正一次取全 |
| `--q` | `content.text` 里的子串，原样匹配（区分大小写，中文不分词） |
| `--limit`、`--cursor` | 每页条数（默认 50，最多 100）；上一页的 `next_cursor` |

- 返回 `{"items": [事件…], "next_cursor"}`，按发生时刻、记录时刻、事件 id 升序；`next_cursor` 为 null 即最后一页。游标只对签出它的那组选项、那枚凭证的主体有效。
- 不认识的选项是用法错误（退出码 2，不发请求）；HTTP 面同样拒绝不认识的查询参数（422），不像取事件那样静默忽略。`--subject`、`--cites` 不是本 scope 的对象、事件时 404。
- 不给 `--subject` 时，迟记按事件自己挂的任一对象算：挂了多个对象的事件，可能与按其中某一个取的 `events` 不同。
- 读的是按 0.2、0.3 记下的事件，0.1 的事件不在里面。只在 0.3 与 `auto` 上有（同 MCP），选 0.2 时是用法错误。

```sh
export TKOS_WORLD_CONTRACT_VERSION=auto
# 今天下午的会，按正文关键词
tkos-world find-events --category meeting --occurred-from 2026-10-20T12:00:00+08:00 --q 灯塔
# 一场会连同会后另记的补充与更正
tkos-world find-events --cites <会议事件 id>
# 下一页
tkos-world find-events --cites <会议事件 id> --cursor "<上一页的 next_cursor>"
```

### 等我记的门：gates

`tkos-world gates [--principal <人主体 id>]` 打 `GET /v1/world/gates/pending`（#204，见 [ADR-0013](adr/0013-pending-gates-judged-by-the-commit-path.md)）。选 0.3 与 `auto` 时有，选 0.2 时没有。它是锁版契约之外的读：不在登记的 Agent 面里，只读凭证也能用。

- `--principal` 是要看的那个人的主体 id，原样作查询参数。不给就算凭证本人，凭证要是人的；Agent 的凭证不给是 422。world 读按 scope 全读，可以看任何人的。
- 返回两张表：
  - `gates`：等他记的门，现在能记的，与被守卫拦着的；
  - `optional`：可记但不改状态的再确认与关注标记，只列能记的。
- 每项给：
  - `object`：对象头，同列对象；
  - `gate`：门动作、中文名、登记的谁记；
  - `outcomes`：逐个结果的 `recordable`。被拦的在 `blocked_by` 里写守卫与说明，以及它在等谁的哪道门（`waiting_on`）；
  - `candidate_source`：候选来源，门钉的修订 `pins`、确认接受时写回的候选所在的承诺事件、对象最新的状态快照；
  - `waiting_since`：对象进入当前状态（或开这一轮）的事件与记录时刻，UTC。
- 判定走提交时的判权：清单说能记的，那个人去 prepare 就能过；清单说被拦的，prepare 被同一条守卫拒。只读，什么都不写。
- 指定 Strategy 本轮与确认治理点变更不在清单里。
- 门只由人记：Agent 读到也记不了，只能提醒那个人、告诉他被谁拦着。

```sh
export TKOS_WORLD_CONTRACT_VERSION=auto
tkos-world gates --principal <人主体 id> | jq '.gates[] | {title: .object.title, gate: .gate.display_name, recordable}'
```

### 门的请求（约定）

要某人过一道门，就在本体里记一条「请求」；他记门时回指它，从请求就能查到它换来的门（#208）。这是 0.3 下的约定：服务端不认「请求」这种记录，0.4 的候选见 #203。

- **记请求**：一条外部事件。
  - `category` 写 `other`；正文首行写 `【请求】<门的显示名> <对象 id>@<版本> 截止 <日期>`，下面写请谁、为什么。
  - `subject_refs` 钉那一版；`content.refs` 放会议事件与候选的引用；`artifacts` 放飞书消息或妙记的链接。
  - 人直接记，Agent 带写入声明记，天枢以自己的身份记。
  - 会后的候选先落到本体（草稿对象的修订，或快照材料块里的候选），再记请求。
- **记门时回指**：`tkos-gate … --request <请求事件 id>`，门事件的 `content.refs` 就带上 `event:<请求事件 id>`。天枢按委托代记时，同样把它放进 `content.refs`。
- **查**：`find-events --cites <请求事件 id>` 取请求本身和回应它的门；`find-events --q 【请求】` 列出请求。

```sh
tkos-world act world_record_event --reason "请 RU DRI 确认立项" --params '{"category": "other",
  "subject_refs": ["<Mission id>@<版本>"], "occurred_at": "2026-10-23T10:00:00+08:00",
  "content": {"text": "【请求】确认 Mission（立项） <Mission id>@<版本> 截止 2026-10-24\n请 RU DRI 确认立项。"}}'
```

Agent 记的另带 `declaration`（写入声明三项），同上文的写入。

## auto：跟随 scope

一个 scope 原地升级到 0.3 是一个事务：它的全部 world 对象一起切过去，切换后这个 scope 的写入一律要带 `tkos.world/0.3`，还声明 0.2 的写入被拒（契约 0.3 第 1.1、1.2、1.6 节）。`TKOS_WORLD_CONTRACT_VERSION=auto` 让命令行在切换前后都声明对的版本：

- 命令与选 0.3 时相同（含 `find-events` 与 `gates`）。读不带契约版本（HTTP 面按对象绑定的版本出形状），照常发；`act`（包括 `--prepare-only`）在 prepare 之前先 `GET /v1/world/objects?limit=1`，取第一项的 `contract_version` 声明。
- 只解析成 `tkos.world/0.2` 或 `tkos.world/0.3`：列对象被拒时原样打出、退出码 1；scope 里还没有对象，或第一项是 0.1 的，认不出，退出码 2；两种都什么都不写，这时显式写版本。
- 这一次探测用的是现有的列对象端点，不是新接口；服务端没有「这个 scope 是哪一版」的专门接口。
- 显式写了 `tkos.world/0.2` 或 `tkos.world/0.3` 的不探测，照写的声明。

## 更新本机：update

`tkos-world update` 从 HTTP 面取它正在跑的这个包（命令行与 MCP 在一个 wheel 里；wheel 里还带两个老 skill，但不再装），两个选版本都有：

- 凭证依次取 `TKOS_WORLD_TOKEN`、`TKOS_WORLD_AGENT_TOKEN`、`~/.tkos-world/agent.token`，只用于这两次读，碰到 401 换下一枚并说出哪一处被拒（0.8.3 起）；scope 内有任一生效指派的主体都能取，没有凭证 401，没有生效指派 403。服务端没放 wheel 时 404。
- 先取清单（`version`、`wheel` 文件名、`sha256`、`size`），本机版本不同才下载并按 sha256 核对，再用当前 Python 的 pip 装上（已装 `mcp` 的带上 `[mcp]`）；相同就不下载，也不调 pip。
- 不降级（#233，0.8.4 起）：清单的版本比本机低时不下载 wheel，什么都不换，给出带 `--allow-downgrade` 的命令（Windows 上是 `python -m tkos_world_cli.cli update --allow-downgrade`）；带上它才装。版本按整数段比。
- 两个老 skill（`tkos-world`、`tkos-world-daily`）已并入 world 插件，`update` 不再把它们装进 `~/.claude/skills/` 与 `~/.agents/skills/`，本机已装的不动不删；结束时提示改装插件，老入口 2026-11-20 18:00（UTC+8）下线。
- 服务端只发与自己同版本的 wheel：镜像在 `/opt/tkos-world-client/` 留着构建时装的那个，`TKOS_WORLD_CLIENT_DIR` 指向它。
- 退出码同上：1 是 HTTP 面拒绝、不可达、wheel 与清单对不上或 pip 没装成；2 是缺地址或凭证，要换版本时当前 Python 里没有 pip，或清单的版本比本机低而没带 `--allow-downgrade`。
- `update` 不改契约版本。装上支持 0.3 的版本以后，scope 升级之前就把 `TKOS_WORLD_CONTRACT_VERSION` 改成 `auto`（shell 配置里一处，MCP 配置里一处，见 [MCP 说明](world-mcp-codex.md#auto跟随-scope)），重启 Codex 与 Claude Code；升级那天就不用改配置了，开着的会话重启一次即可。写死 `tkos.world/0.2` 的，升级那天要改成 `auto` 或 `tkos.world/0.3`，否则写入被拒。旧版本不认 `auto`，要先 `update`。

## 例子

```sh
export TKOS_WORLD_API_URL=https://world-lab.example.com
export TKOS_WORLD_TOKEN="$(cat agent.token)"   # 你的凭证（一人一枚）

tkos-world get <id>
tkos-world events <id> --since 2026-09-01T00:00:00+08:00
tkos-world context <id> --question "这个 Mission 为什么做？" | jq -r .context_pack.markdown

# 修订：目标取自刚读到的版本，补丁从文件读
TARGET=$(tkos-world get <id> | jq -c '{object_id, revision_id, expected_version: .object_version}')
tkos-world act world_revise_object --target "$TARGET" --params @patch.json --reason "补公司身份"

# 写一条状态快照，先看 prepare 的结果，不提交
tkos-world act world_refresh_state --params @snapshot.json --reason "本周进展" --prepare-only
```
