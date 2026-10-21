---
name: tkos-world-daily
description: 把今天的工作进展写进 tkos.world 本体（world-02）。从本机 Codex、Claude Code 今天的会话（可选飞书）整理出今天做了什么，按你负责的 Mission 或目标，各记一条外部事件，再写一条引用它的状态快照；今天开过的会上定下的进展也并进日进展。会议事件由天枢写，这里不记。用于每日定时任务，或用户说「写今天的进展」「把日进展写进本体」「同步今天的进展」「设一个每天写进展的定时任务」时。需要已接好 tkos-world MCP（tkos.world/0.2 或 0.3）。
---

# 每日进展写进本体（tkos-world-daily）

一次运行：收集今天的进展，包括今天开过的会上定下的结论 → 对每个今天有进展的目标对象，先记一条外部事件，再写一条引用它的状态快照 → 汇报写了什么。会议事件由天枢写，本 skill 不记（2026-10-20 定）。写入只用 tkos-world MCP 的 `world_*` 工具，记在你的 Agent 名下，读侧标为未经确认。

载荷模板在 [references/payloads.md](references/payloads.md)，写入前先读它。会议怎么找、会上的结论怎么并进日进展，在 [references/meetings.md](references/meetings.md)。设定时任务看 [references/scheduling.md](references/scheduling.md)。

## 不做的事

- 不碰凭证。凭证只由 MCP 的配置提供：不读取、不打印、不复制 `agent.token`；事件与快照里不出现任何凭证、密码、token。
- 只记外部事件、写状态快照。不做承诺、确认这些门，不指派、不建对象、不修订对象、不记开始与交付、不提出问题。
- 不记确认完成、重开，也不记验收，写进展时也不建议本人去补记这些。scope 升级到 tkos.world/0.3 以后，Task、Mission 的完成只由对象 DRI 本人确认，Activity 交付即关闭，没有「待验收」；进展里照实写事实，例如「交付了什么，待 DRI 确认完成」。
- 不记会议事件（`category: meeting`）。会议事件统一由天枢写：主持人或创建人在天枢整卡确认后，天枢记一条整场会议事件（2026-10-20 定）。会上定下的进展照常写进日进展，见 meetings.md。
- 日进展只写配置里列出的目标对象。只写工作事实。和工作无关的内容不写；不整段照抄会话或聊天原文，长内容给链接；不写别人的私事。
- 不编造。会话和资料里没有的进展不写；拿不准归哪个目标的，不写。

## 配置

`~/.tkos-world/daily.json`（Windows 是 `%USERPROFILE%\.tkos-world\daily.json`）：

```json
{
  "person": {"name": "张三", "principal_id": "<本人的 principal id>"},
  "targets": [
    {"object_id": "<Mission 或目标的对象 id>", "title": "<标题，方便人看>"}
  ],
  "feishu_open_id": "<可选：本人的飞书 open_id，读飞书时用>",
  "extra_sources": ["<可选：别的本地来源，例如「读 ~/日报/今天.md」>"]
}
```

只想收某些目录下的会话，本人可以另加一项 `"session_dirs": ["~/TKOS", "~/work/tkos-*"]`：只收工作目录在这些目录或其子目录下的会话，条目可以用 `*`、`?` 通配；不写就收本机当天的全部会话。收集脚本自己读这一项。建这个文件时不要替本人加它。它在 skill 目录外，`tkos-world update` 换 skill 时不会冲掉；不要改脚本来过滤。

提示里写了「定时运行」就是定时任务在跑，没人可问；否则当作本人在场。

没有这个文件时先建，要和本人确认；定时运行时什么都不写，汇报「缺 ~/.tkos-world/daily.json，请先手动运行一次」。工具读不出「我是谁」：凭证只代表你的 Agent，不说明是哪个人，所以先问。

1. 问一次本人的名字。提示里已经给了名字、要写的对象 id 或 principal id 的，直接用，不再问。
2. 按名字找本人负责的对象，依次找：本月的 Mission（`world_list_objects`，`type` 为 `Mission`，`period` 为本月 `YYYY-MM`），没有就找本月的周期目标（`type` 为 `PeriodGoal`），再没有就找责任单元（`type` 为 `ResponsibilityUnit`）。对候选逐个 `world_get_object`，看 `identity` 里的责任人是不是本人；找到的列给本人，确认写哪几个。
3. 找不到本人负责的对象（例如本人是单元成员、责任人是别人）：直说没找到，请本人给出要写的对象 id 和自己的 principal id（管理员那里有）。不要按会话内容把别人负责的对象推荐给本人。
4. 本人给的对象 id 先 `world_get_object` 核对存在。`person.principal_id` 取责任人里本人的 principal id，本人给了就用给的；`person.name` 用本人的名字。
5. 写好文件，给本人看一眼内容。

## 每次运行

### 0. 定下写哪一天

- 本人指定了日期（「补写 10 月 8 日的进展」），只写那天。
- 否则先补上一个工作日，再写今天。上一个工作日：周二到周五是昨天，周一和周末是最近的那个周五（跳过周末，最多回看 3 个自然日）。
  1. 查上一个工作日写过没有：对第一个目标 `world_get_events`，`since` 为那天 00:00，找 `【日进展】<姓名> <那天日期>`。没写过，就先补写那天；写过了不补。定时任务漏跑、隔天才补跑，或者习惯第二天早上补写，都靠这一条补上；周一补的是上周五，不是周日。
  2. 再写今天。只有现在早于 12:00、而上一个工作日这次要补写（补写时有没有进展都算）时，这次不写今天：今天的事多半还在后头，现在写了，明天再跑时今天已算写过、不会再补，后来的进展就丢了。留给晚上的运行或明天的补写，汇报里说一句。
  3. 只补这一天。连着漏了几天的，更早的请本人点名补写。
- 补写的那天和今天各走一遍第 1 到 3 步，先补写，第 4 步一起汇报、按天分开列；每一天都照旧：没有进展不写，已写过的以「补充」再写，定时运行不问人。下文的「今天」都指正在写的这一天。写的不是今天时：收集会话加 `--date <那天>`，读飞书的 `--start`、`--end` 取那天 00:00 与 23:59，`world_get_state` 带 `as_of` 为那天 21:00，事件与快照的时刻也取那天 21:00。

### 1. 收集今天的进展

- 本机会话（必做）：运行本 skill 目录下的 `scripts/collect_sessions.py`，用 tkos-world 自带的 Python：
  - macOS：`~/.tkos-world/venv/bin/python <skill 目录>/scripts/collect_sessions.py`
  - Windows（PowerShell）：`& "$env:USERPROFILE\.tkos-world\venv\Scripts\python.exe" <skill 目录>\scripts\collect_sessions.py --out "$env:TEMP\tkos-daily.md"`，再读这个文件（直接打印中文可能乱码）。

  `<skill 目录>` 是本 skill 所在的文件夹。输出是这一天（本机时区）每个 Codex、Claude Code 会话的工作目录、你的请求与每轮最后的答复，已截断、疑似密钥已隐去；日进展任务自己的运行（包括这一次）已略去，同一会话里前后的工作照列。
- 配置里的 `extra_sources`。
- 飞书（可选）：本机有 `lark-cli` 并已以用户身份登录、配置里有 `feishu_open_id` 时，读今天你自己发的消息：`lark-cli im +messages-search --as user --sender <feishu_open_id> --start <今天 00:00，带时区> --end <现在，带时区> --page-all --format json --no-reactions`。只取和目标对象有关的事实与文档链接。读不了就跳过，不要为此申请授权或改权限。
- 会议（可选）：本机有 `lark-cli` 并已以用户身份登录时，按 [references/meetings.md](references/meetings.md) 第 1、2 节列出今天开过的会、读妙记摘要。读不了就跳过，不要为此申请授权。
- 有人当面让你写时，最后问一句「还有没在会话里的进展吗？」；定时运行不问。

### 2. 按目标对象整理

对每个目标对象，挑出今天和它有关的**进展和突破**，写成 1 到 3 条，每条一句话，说清「现在多了什么能做的事、或哪个判断被验证 / 推翻」，有链接的带最关键的一个。只记进展和突破，不做流水账，简明扼要，直击要点（2026-10-14 起的写法）。

- 只写结果：做成了、合入了、发布了、定下了、打通了，或推翻了原判断。发了哪条消息、开了哪张票、对了哪份文档、读了什么材料这些动作不写，也不逐条带时间点。
- 尽量落在「项目现在能实现什么」上：写能力的变化（例如「只读凭证可用了」），不写工作量。
- 同类合并；进行中、还没有结果的事不写，除非它是卡点（卡在谁、要谁定）。
- 和哪个目标都对不上的事实不写。所有目标今天都没有进展或突破时，什么都不写，直接汇报「今天没有可写的进展」。

本人在场时，先把每个目标要写的事实和当前状态的一句话列给他看，他说可以再写，他改了就按改的写；定时运行直接写。

### 3. 写入

会议事件不在这里记，由天枢写。会上定下的、算得上进展或突破的结论，已按 [references/meetings.md](references/meetings.md) 第 3 节并进第 2 步的事实。每个有进展的目标对象依次做：

1. `world_get_object`：记下 `business` 组的 `object_id`、`version` 与对象类型。引用写成 `<object_id>@<version>`：`version` 是修订序号；同组的 `object_version` 是并发版本，和它不必相等，不能写进引用。对象已关闭或已取消时跳过它，在汇报里提醒本人更新配置。生命周期带 `upgraded_from`（不为 `null`）的，是 scope 升级到 0.3 时停在「已交付」或「调整中」的对象，快照的当前状态照实写，例如「升级前已交付，待 DRI 确认完成」「升级前被退回在改」。
2. `world_get_events`（`since` 为今天 00:00，带时区）：如果已有内容以 `【日进展】<姓名> <今天日期>`（日期写成 `YYYY-MM-DD`）开头的外部事件，说明今天写过了。没有新事实就跳过这个对象；有新事实就照常再写一组，事件第一行改成 `【日进展·补充】<姓名> <日期>`。
3. `world_get_state`：读最新快照，作为新快照的底稿（没有就从空白开始）。
4. `world_record_event`：按模板第 1 节。记下返回的 `event_id`。
5. `world_refresh_state`：按对象类型选模板，Mission、Task、Activity 用第 2 节 `execution_state`，周期目标与长期目标用第 3 节 `goal_state`，责任单元用第 4 节 `unit_state`。`source_event_refs` 放上一步的 `event:<event_id>`，以及第 2 步读到的、今天这个对象上类别为 `meeting` 的事件（多半是天枢记的）。新快照按第 5 节由上一条合成：别人的组件和问题组件原样带上，只换你自己的进展条目 `daily:<principal_id 前 8 位>`。
6. 记下快照的 `object_id`。

写今天时，`occurred_at` 与 `as_of` 都取现在减一分钟、带本机时区，例如 `2026-10-09T20:29:00+08:00`；补写过去某天按第 0 步取那天 21:00。`period` 取这一天所在的月份 `YYYY-MM`。

### 4. 汇报

逐个目标列出：写了几条事实、事件 id、快照 id；跳过的写明原因（今天已写过且没有新内容、没有进展、对象已关闭、出错）。会议另列：今天参加过的会（主题与妙记链接），以及目标对象上已有的会议事件的 id（见 meetings.md 第 4 节）。本 skill 不记会议事件。配置里的目标都不是本月的时，提醒本人更新配置。定时运行时这就是这次运行的结果。

## 出错怎么办

- `HTTP_UNAVAILABLE`：返回里带着 `idempotency_key`，用同一个键原样重放一次；还不行就停下汇报，不要换新键再写。
- 422 `INVALID_REQUEST`：按报错改载荷，再试一次。常见原因：空块写成了 `{"text": ""}`（应省掉这个块）；照抄的组件多了 `ref` 字段，或 `refs`、`scope` 还是读回的结构而不是字符串；时刻比写入时刻晚。
- 403：这个 Agent 在该对象所在的域没有 AGENT，快照写不了。事件写成了就保留，在汇报里说明，请本人找管理员。
- 404：对象 id 不对或看不到。汇报，请本人检查配置。
- 409 `VERSION_CONFLICT` 或引用被拒：对象刚出了新版本，重新 `world_get_object` 取版本号再写。
- 事件写成、快照失败：不要再记一条事件，修好快照后引用同一个 `event_id` 重写快照。
- 409 `PROTOCOL_BINDING_CONFLICT`、`PROTOCOL_NOT_SUPPORTED` 或 `PROTOCOL_WRITE_DISABLED`：MCP 声明的契约版本和 scope 的对不上，多半是 scope 刚升级到 0.3。停下，不要重试，汇报「scope 的契约版本变了」：MCP 配置里 `TKOS_WORLD_CONTRACT_VERSION` 是 `auto` 的，请本人重启 Codex 或 Claude Code；写死成 `tkos.world/0.2` 的，请本人改成 `auto` 再重启（见 [references/scheduling.md](references/scheduling.md)）。
- 工具不可用、`tkos-world` 连不上或报缺凭证：停下，汇报「tkos-world MCP 不可用」，不要改 MCP 配置。
