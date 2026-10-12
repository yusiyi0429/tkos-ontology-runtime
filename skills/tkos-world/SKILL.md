---
name: tkos-world
description: 用 tkos.world 本体（world-02 业务世界）回答经营问题、查对象、记一件事。用户输入 /tkos-world（Codex 里也可以 $tkos-world）加一句话时使用；也用于问到公司战略、长期目标、本月目标、Mission、Task、谁负责、进展到哪、最近发生了什么、为什么做，或者说「在本体里记一下」时。需要已接好 tkos-world MCP（tkos.world/0.2）。
---

# 用本体回答与记录（tkos-world）

用户输入 `/tkos-world` 加一句话。先判断要的是哪一类，再用 tkos-world MCP 的 `world_*` 工具办。只读不写的问题直接答；要写的先给用户看。

| 用户要的 | 怎么办 |
|-|-|
| 为什么做、做什么、谁负责、现在怎样、发生了什么、凭什么 | 找到对象 → `world_get_context` → 按六问回答，标出处 |
| 列清单：本月有哪些 Mission、某个域的目标 | `world_list_objects` |
| 某个对象现在怎样 | `world_get_object`（生命周期、责任人）+ `world_get_state`（最新快照） |
| 最近发生了什么 | `world_get_events`（`since` 带时区） |
| 记一件事：开会定了什么、评审、交付、验收 | 起草外部事件 → 给用户看 → `world_record_event` |
| 写今天的进展 | 交给 `tkos-world-daily` |
| 承诺、确认、指派、建对象、改正式内容、代记 | 做不了，说明谁能做（见最后一节） |

只有一句「/tkos-world」没带问题时，列出本月的目标和 Mission（标题、所在域、生命周期），问用户想看哪个。

## 找到对象

- 用户给了对象 id，直接用。
- 给了天枢编号（例如 `mission:xxx`、`capability:05`）：`world_list_objects`，`external_system` 为 `tianshu`，`external_id` 为编号。
- 给了名字：`world_list_objects` 按 `type`（`Company`、`Strategy`、`ResponsibilityUnit`、`LongTermGoal`、`PeriodGoal`、`Mission`、`Task`、`Activity`）和 `period`（本月 `YYYY-MM`）筛，再比对标题。多个都像时，列出候选请用户选，不要猜。
- 说「我的」：先确定用户是谁。`~/.tkos-world/daily.json` 里有 `person` 就用它，没有就问一次名字。再对候选逐个 `world_get_object`，看 `identity` 里的责任人。
- 列对象只返回对象头（标题、类型、版本、生命周期、域），要内容再取对象或取上下文。

## 回答

1. 对找到的对象调 `world_get_context`，`question` 填用户的原话。返回的 Markdown 开头是「六问指引」，按问题给了出处；`coverage` 里六问（`why` 为什么、`what` 做什么、`who` 谁负责、`now` 现在怎样、`happened` 发生了什么、`basis` 凭什么）各有 `answered` 与 `gap`。
2. 先一句结论，再列要点。每条要点后面标出处：对象、块、组件写成 `对象@版本#块/组件`，事件写成 `event:<事件 id>`。用户没要时出处可以收在末尾。
3. 用户问的那一问 `answered` 为 `false` 时，直接说「本体里还没有」，并给出 `gap` 的原因，不要用常识或别的资料补。
4. 分清这几种内容，回答里要写明：
   - 经过门确认的正式内容；
   - 还是草稿、待确认的内容；
   - 状态快照：只代表写它的人或 Agent 在 `as_of` 那个时刻的说法，读侧标为未经确认。
5. 时刻换成本地时区（例如 `10/9 16:28`）。
6. 只问一个对象「现在怎样」时，取上下文就够；要列多个对象的状态，逐个 `world_get_object` 看生命周期与 `records.latest_state`。

## 记一件事

只用 `world_record_event`，一次记一件事：

1. 先确定主体：事情关于哪个或哪几个对象，逐个 `world_get_object`，引用写成 `<object_id>@<version>`：`version` 是 `business` 组里的修订序号；同组的 `object_version` 是并发版本，和它不必相等，不能写进引用。
2. 起草给用户看：类别、发生时刻、内容、主体。用户说可以再写，用户改了就按改的写。
3. 写入。参数照下面的模板：

<!-- validate: record_event -->
```json
{
  "category": "meeting",
  "subject_refs": ["78f375bd-2e07-48c4-9107-9420f1ed38c2@3"],
  "occurred_at": "2026-10-09T15:00:00+08:00",
  "content": {
    "text": "与王五、赵六对齐 10 月验收口径：以「真实数据持续写入」为准，样例数据不计。",
    "artifacts": ["https://example.feishu.cn/docx/ExampleDocToken"]
  },
  "declaration": {
    "scene": "78f375bd-2e07-48c4-9107-9420f1ed38c2@3",
    "trigger": "张三要求在本体里记录（tkos-world）",
    "human_acceptance": {"required": false}
  }
}
```

- `category`：`meeting` 会议、`review` 评审、`delivery` 交付、`acceptance` 验收，别的用 `other`。交付与验收类外部事件只作记录，不推动生命周期。
- `occurred_at` 是事情发生的时刻，可以是过去，不能晚于现在；带时区。
- `content` 写事实与结论，不整段照抄聊天；长内容放链接（`artifacts` 只能是 `http://` 或 `https://` 链接）。
- 写入声明三项不能少：`scene` 是主要对象的引用；`trigger` 写谁要求记的；`human_acceptance` 写 `{"required": false}`。
- 写完告诉用户事件 id。不要给 `idempotency_key`；只有返回 `HTTP_UNAVAILABLE` 时，用它交回的键原样重放一次。

记错了不能改，只能再记一条更正，指向原事件：

<!-- validate: record_event -->
```json
{
  "category": "correction",
  "subject_refs": ["78f375bd-2e07-48c4-9107-9420f1ed38c2@3"],
  "occurred_at": "2026-10-09T15:00:00+08:00",
  "content": {"text": "更正：验收口径会议的参会人是王五与李四，不是赵六。"},
  "supersedes_event_id": "e4d458e1-bbf3-4925-9103-0dae07a83f59",
  "declaration": {
    "scene": "78f375bd-2e07-48c4-9107-9420f1ed38c2@3",
    "trigger": "张三要求更正（tkos-world）",
    "human_acceptance": {"required": false}
  }
}
```

## 做不了的事

这个入口用的是 Agent 身份。下面这些 Agent 做不了，不要尝试，也不要换别的凭证去做：

- **承诺、确认**（门）：只能本人经 HTTP 记，或由天枢按本人登记过的委托代记。
- **指派、建对象、建关系**：由主干上的责任人经 HTTP 做。只想把对象建起来的，可以把草稿交给本体管理员代录。
- **改有门对象的正式内容**：要重新过门。Agent 只能改无门对象，以及有门对象的活动块。
- **写状态快照、日进展**：快照只能写到这个 Agent 有 AGENT 角色的域里。写每天的进展用 `tkos-world-daily`。

另外两条：

- 不碰凭证。凭证由 MCP 配置提供，不读取、不打印 `agent.token`，回答与写入里都不出现任何凭证。
- 工具报 401、403、404 时如实告诉用户。401 是凭证无效或过期；403 是这个身份没有权限；404 是对象不存在或看不到。不要换身份重试。
