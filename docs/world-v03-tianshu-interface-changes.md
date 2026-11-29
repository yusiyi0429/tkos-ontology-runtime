# tkos.world/0.3 接口变化清单（给天枢）｜2026-10-15 锁版，同日 world 全部 scope 已切换

对象：天枢服务端接入本体的工程师。用途：天枢原来按 0.2 接入；world 的 scope 已原地升级到 0.3，天枢要按本清单改接入。本清单只写相对 0.2 的变化；0.2 的约定见《tkos.world/0.2 接口变化清单（给天枢）》（`docs/world-v02-tianshu-interface-changes.md`），没提到的沿用。

依据：0.3 契约 `docs/contracts/tkos-world-0.3.md`（2026-10-15 锁版）与登记 `docs/contracts/world-registry-0.3.json`、ADR-0011（存量 scope 原地升级，2026-10-14 已接受）、规格 #129。**0.3 已于 2026-10-15 锁版**，经 #179 合入 main、随 v0.7.0 发布。下文「第 N 节」指 0.3 契约的章节。

**状态说明**：0.3 已锁版，动作名、参数、族 id、错误码与读侧形状以本清单与契约为准。**world 的五个 scope 已于 2026-10-15 10:25（北京时间）切换到 0.3**（实验、演示、测试、冒烟、集团正式），从那一刻起按 0.2 写入一律被拒（第八项）；读照常，形状见第七项。切换没有提前约时间，本清单随切换补发。实测示例见《tkos.world/0.3 给天枢的实测请求与返回示例》（`docs/world-v03-tianshu-examples.md`，#178），请求与返回的完整 JSON 以它为准。示例里的 id 都是占位。

**叫法对照**：0.2 清单里的「Mission Owner」就是方法里的 Mission DRI，「DRI」（Mission 的上一级）就是 RU DRI。本清单一律用方法的叫法：RU DRI、Mission DRI、Task DRI、Activity 责任人。

## 一、版本与切换

| 项 | 0.2 | 0.3 |
|-|-|-|
| 实例 | `https://world.example.com` | 不变。scope 原地升级，不另起实例 |
| scope、对象 id、域 id、principal | 现有那一套 | 不变；升级不改 id，也不改写历史事件 |
| 凭证 | 天枢服务主体 | 不变 |
| 委托 | 已登记的门、指派、生命周期、议题四族 | 照常有效，到期照旧；0.3 新增的两族要另行登记（第五项） |
| 请求信封 | `contract_version: "tkos.world/0.2"` | 这个 scope 切换之后一律 `"tkos.world/0.3"` |
| 写入流程 | prepare 再 commit、幂等键、回执 | 不变 |

- 按 scope 切换，一个事务完成：切换之后这个 scope 的写入都按 0.3 判，没切的客户端写入会被拒（第八项）。
- 切换用控制面命令 `upgrade-world`，先干跑：输出各类型、各 0.2 状态升级后成什么状态、各多少个，有几轮进行中、几个承诺带候选，以及每个对象怎么映射。升级期间这个 scope 的请求排队，等太久收到可重试的 503。
- 2026-10-15 world 的干跑与升级结果：五个 scope 没有一个对象改变状态（没有已交付、调整中的对象），没有进行中的一轮，也没有带候选的承诺，所以读侧不会出现 `upgraded_from`。集团正式 scope 还没有对象，`auto` 一类按对象认版本的做法在那里认不出，请求信封写死 `"tkos.world/0.3"`。
- 升级前记的事件按记录时的 0.2 含义解释，不改写，照样可读。

## 二、完成规则：Task、Mission 由对象 DRI 确认完成；Activity 交付即关闭

第 10.4–10.6 节。0.3 去掉了上一级的默认验收：

| | 0.2 | 0.3 |
|-|-|-|
| Task 完成 | Task DRI 记交付 `world_deliver`（进入已交付），Mission DRI 记验收通过 `world_accept`（进入已关闭）或退回 `world_reject`（进入调整中） | Task DRI 记**确认完成** `world_confirm_completion`（新动作），从进行中直接进入已关闭；必须引用证据，结果含正式验收条件的（客户签收、外部认证等），证据里要有它 |
| Mission 完成 | Mission DRI 记交付，RU DRI 验收通过或退回 | Mission DRI 记确认完成，进入已关闭；同样必须引用证据 |
| Activity 完成 | 责任人记交付进入已交付；Agent 记的交付须由人验收 | 责任人（人或 Agent）记交付 `world_deliver`，**直接进入已关闭**，不再等人验收 |
| 状态 | 有「已交付」「调整中」 | 这两个状态去掉。Task、Activity：未指派、已指派、进行中、已关闭、已取消；Mission：草稿、已承诺、已成立、进行中、已关闭、已取消 |
| 上一级要纠正 | 退回 | 提问题（Issue，带证据与具体差距），或在完成之后重开（第四项） |

- **确认完成只由人记**：Agent 不能自己确认 Task、Mission 完成，确认完成不在 Agent 面上。但天枢可以按委托**代记**（生命周期族），按被代记的 DRI 判权。0.2 可代记的生命周期动作没有「只由人记」这一条，这是新组合。
- **怎样算引用了证据**：`content.refs` 里至少一条事件引用或对象（块、组件）引用，或 `content.artifacts` 里至少一条材料链接；问题组件的引用不算完成的证据（重开时算，见第四项）。不带 `content` 是 422；带了但一条证据都没有是 409 `INVALID_STATE`，错误信息点名 `evidence_cited`。证据够不够、正式验收条件在不在里面，由人判断，服务只核引用存在。
- **Task 改动未确认时不能确认完成**：Task 计划确认之后改了工作结果、验收标准，Mission DRI 确认之前（第三项），确认完成是 409 `INVALID_STATE`，错误信息点名 `task_change_confirmed`。
- 0.3 里没有 `world_accept`、`world_reject`，调用会被拒：声明 0.3 调它们，请求不合 0.3 的接口，prepare 就是 422 `INVALID_REQUEST`（实测示例第 11 节）；还声明 0.2 的见第八项。
- **天枢要改**：
  - 0.2 里「执行事项完成」记成 Task 的交付（代执行人记），0.3 改记 Task 的确认完成（代 Task DRI 记）。
  - 0.2 里「验收、打回」两步去掉：打回改为提问题，已经完成的改为重开。
  - 状态展示去掉「待验收」「调整中」。

确认完成的代记请求示例（id 都是占位；先 `POST /v1/actions/prepare`，把返回的 `expected_versions` 原样带进 `POST /v1/actions`）：

```json
{
  "action_type": "world_confirm_completion",
  "contract_version": "tkos.world/0.3",
  "target": {"object_id": "<Task id>", "revision_id": "<当前修订 id>", "expected_version": 3},
  "expected_versions": [],
  "idempotency_key": "tianshu:task-complete:<天枢里这次确认的记录 id>",
  "reason": "天枢：Task DRI 确认完成",
  "params": {
    "content": {
      "text": "验收标准逐条满足：交付记录与客户签收见引用。",
      "refs": ["event:<交付记录事件 id>"],
      "artifacts": ["https://<签收单链接>"]
    },
    "on_behalf_of": {
      "principal_id": "<Task DRI 的 principal id>",
      "external_record_id": "<天枢里这次确认的记录 id>",
      "external_confirmed_at": "2026-11-02T15:30:00+08:00"
    }
  }
}
```

返回：回执，形状同 0.2 的生命周期动作，结果里有事件 id；取对象时生命周期为已关闭。撤回同 0.2：同一动作带 `outcome: "withdrawn"` 与 `supersedes_event_id`，只能撤回推出当前状态的那条。

## 三、新门：确认 Task 计划、再确认 Mission

**确认 Task 计划** `world_confirm_task_plan`（新动作）。第 10.5 节。

- Task DRI 本人确认 Task 计划，钉住当时的修订；Mission DRI 不审批。属门族，天枢可以代记。
- **Task 计划至少确认过一次，Task 才能开始**（`world_start` 的守卫）。没确认就开始返回 `INVALID_STATE`（409，同 0.2 守卫不成立时的错误码）。
- 确认之后 Task DRI 直接修订 Task 计划与 Activity 全景，不重复确认整份计划。两个例外见下：删掉治理点、改判断人；改工作结果、验收标准。
- 升级时已经开始的 Task 不补确认；已指派还没开始的，开始前要先确认。

```json
{
  "action_type": "world_confirm_task_plan",
  "contract_version": "tkos.world/0.3",
  "target": {"object_id": "<Task id>", "revision_id": "<当前修订 id>", "expected_version": 2},
  "expected_versions": [],
  "idempotency_key": "tianshu:task-plan-confirm:<记录 id>",
  "reason": "天枢：Task DRI 确认 Task 计划",
  "params": {
    "content": {"text": "按第 2 版计划执行。"},
    "on_behalf_of": {"principal_id": "<Task DRI>", "external_record_id": "<记录 id>", "external_confirmed_at": "2026-11-01T09:00:00+08:00"}
  }
}
```

**确认治理点变更** `world_confirm_checkpoint_change`（新动作）。第 10.5 节。

- Task 计划确认之后，要删掉某个治理点或改它的判断人（属性 `judge`；从没写到写上、从有到删掉也算），先由有权 DRI 记这一条：
  - 判断人是 Task 之上任一级的责任人（Mission DRI、RU DRI、CEO）的，由 Mission DRI 记。这道门只许 Task DRI 或 Mission DRI 记，判断人在更上层的也交给 Mission DRI，不让 Task DRI 自己撤掉上层设的把关（契约决 0.3-9）。
  - 其余治理点（没写判断人、判断人是 Task DRI 或别的人）由 Task DRI 记。
- 参数：
  - `checkpoint_ref`：治理点的组件引用，钉在请求目标的那一版，指向 Task 计划块 `task_plan` 里的治理点，写作 `<Task id>@<修订序号>#task_plan/<组件 id>`；
  - `explanation`：四项说明，都是非空文字。`purpose` 原始目的、`evidence` 实际证据、`residual_risk` 剩余风险、`fallback` 替代或恢复措施；
  - 可选 `content`、`on_behalf_of`。
- 一条确认放行之后对这个治理点的一次删改：先确认，再修订。改过判断人又要改的，要再确认一次。
- 没有确认在先的修订是 409 `INVALID_STATE`，错误信息点名 `checkpoint_change_confirmed` 与组件 id。谁改都一样，上一级的责任人改也拦。
- 属门族，可以代记，不能撤回。

| 拒绝的情形 | 错误 |
|-|-|
| 记的是另一位有权者（例如判断人在上一级时，Task DRI 来记） | 409 `INVALID_STATE`，点名 `checkpoint_authority` |
| 记的人既不是这个 Task 的 Task DRI，也不是它的 Mission DRI | 403 `FORBIDDEN` |
| Task 计划还没确认过 | 409 `INVALID_STATE`，点名 `task_plan_confirmed` |
| `checkpoint_ref` 不是这个 Task 当前版本 Task 计划里的治理点（`checkpoint_ref` 钉的版本与请求目标的修订不一致时也是这一条，先于过期判断） | 422 `INVALID_REQUEST` |

```json
{
  "action_type": "world_confirm_checkpoint_change",
  "contract_version": "tkos.world/0.3",
  "target": {"object_id": "<Task id>", "revision_id": "<当前修订 id>", "expected_version": 4},
  "expected_versions": [],
  "idempotency_key": "tianshu:checkpoint-change:<记录 id>",
  "reason": "天枢：确认删掉治理点",
  "params": {
    "checkpoint_ref": "<Task id>@<当前修订序号>#task_plan/<治理点组件 id>",
    "explanation": {
      "purpose": "原来要在上线前由客户确认数据口径。",
      "evidence": "客户已在 10/20 的会上书面确认，见会议纪要。",
      "residual_risk": "口径后续变更时没有单独把关。",
      "fallback": "口径变更改走问题上报。"
    },
    "on_behalf_of": {"principal_id": "<Task DRI>", "external_record_id": "<记录 id>", "external_confirmed_at": "2026-11-03T10:00:00+08:00"}
  }
}
```

**Mission DRI 确认 Task 改动** `world_confirm_task_change`（新动作）。第 10.5 节。

- Task 计划确认之后，Task DRI 改了任务定义块里的工作结果或验收标准（组件 `outcome`、`acceptance_criterion`），由 Mission DRI 记一条确认，钉住改后的修订（请求目标取当前修订）。
- 确认之前，读侧 `business.pending_change` 不为空（第七项），Task 不能确认完成；确认之后它回到 `null`。
- 没有待确认的改动时记，是 409 `INVALID_STATE`，点名 `task_change_pending`。
- 请求形状同确认 Task 计划：`params` 只带可选 `content` 与 `on_behalf_of`。属门族，可以代记，不能撤回。

**再确认 Mission** `world_reconfirm_mission`（新动作）。第 10.4 节。

- RU DRI 在已成立、进行中的 Mission 上记，把 Mission 的当前版本（Mission 计划与 Task 全景）定为新基线（第七项的 `baseline`）。不带候选，不出新修订，不改状态，不能撤回（同 0.2 的再确认）。属门族，可以代记。
- 带改动的要走一轮：Mission DRI 带候选承诺，RU DRI 确认接受。0.3 的候选可以带 Mission 计划与 Task 全景（第 10.4 节）。
- 请求形状同上：`params` 只带可选 `content` 与 `on_behalf_of`。

**Mission 计划谁能直接改**（第 3.2、12 节，决 0.3-3）。Mission 的三块：战役定义 `definition`（正式块）、Mission 计划 `mission_plan`（0.3 新的一类「DRI 维护块」，0.2 是正式块）、Task 全景 `execution_plan`（活动块，同 0.2）。

| Mission 所处 | Mission 计划 | Task 全景 |
|-|-|-|
| 草稿 | 同正式块：Mission 或主干上一级的责任人直接修订 | 同 0.2：责任人、下级责任人、有权限的 Agent 直接修订 |
| 已承诺 | 先由确认人（RU DRI）退回承诺；直接修订是 409 `INVALID_STATE` | 同上 |
| 已成立、进行中 | 只有 Mission DRI 本人直接修订，天枢按他的「修订」委托代记算他本人。RU DRI、CEO、下级责任人与 Agent 来改，或代 RU DRI 记，都是 403 `FORBIDDEN` | 同上 |
| 已关闭、已取消 | 不再修订（409 `INVALID_STATE`） | 同左 |

**一轮怎样写回**（第 12 节）：RU DRI 确认接受时写回，写回的那一版成为新基线（第七项的 `baseline`）。
- 候选带了的块，整块取「开轮时所钉的修订合并候选」；
- 候选没带的块，取写回时的当前值。

由此两条，天枢同步 Task 全景时要注意：
- 一轮进行中对 Task 全景的直接修订（例如天枢同步），若候选也带了 Task 全景，写回时会被候选盖掉；
- 一轮进行中删掉的组件，候选里还在的，确认接受时 409。

## 四、重开

| | 0.2 | 0.3 |
|-|-|-|
| Task | Mission DRI 记 | Task DRI 或 Mission DRI 记 |
| Mission | RU DRI 记 | Mission DRI 或 RU DRI 记 |
| Activity | Task DRI 记 | 不变 |
| 条件 | 无 | 必须引用证据或问题（事件、材料，或问题组件） |

- 重开后由对象 DRI 重新判断、再次确认完成。
- **天枢要改**：重开的 `content.refs` 里带证据或问题的引用（问题组件写作 `<快照 id>@<版本>#issues/<组件 id>`）。

## 五、代记的族

0.2 清单第八项的代记机制不变：登记与撤销委托只能由本人记；代记带 `on_behalf_of`；按被代记的人判权。变化如下：

| 天枢里的人工确认 | 0.2 | 0.3 | 族 |
|-|-|-|-|
| 执行事项开始 | `world_start` | 不变；Task 开始前要先确认过 Task 计划 | 生命周期 |
| 执行事项完成 | `world_deliver`（代执行人） | Task 的 `world_confirm_completion`（代 Task DRI）；Activity 仍是 `world_deliver`，交付即关闭 | 生命周期 |
| 验收、打回 | `world_accept`、`world_reject` | 去掉；打回改为提问题，已完成的改为重开 | — |
| Task 计划确认 | 无 | `world_confirm_task_plan` | 门 |
| Mission 再确认 | 无 | `world_reconfirm_mission` | 门 |
| 删治理点、改判断人前的确认 | 无 | `world_confirm_checkpoint_change` | 门 |
| Task 改了工作结果、验收标准后，Mission DRI 确认 | 无 | `world_confirm_task_change` | 门 |
| 代人建对象 | 不能代记 | 新增「建对象」族：按被代记的人判权，事件记下被代记的人与外部记录；Agent 自己仍不能建对象（#159 R5，族 id `create`） | 建对象 |
| 代人修订 | 不能代记 | 新增「修订」族（#159 R5，族 id `revise`） | 修订 |

- 新增的两族要被代记的人另行登记委托；已有委托的族 id 不变，升级后照常有效。
- 代记建对象时，委托要覆盖新对象要放的域（请求里的 `domain_id`），被代记的人本人要有在那里建这类对象的权限；代记的建对象、修订同其余代记，不带写入声明（带了是 422）。

## 六、结构化字段：都是可选新增

契约第 4 节、第 16 节第 8 条，0.2 写下的内容在 0.3 下照样合法。组件 `attributes` 里的新属性（日期写 `YYYY-MM-DD`）：

| 组件 | 新属性 | 说明 |
|-|-|-|
| 计划条目 `plan_item`（Task 的 Activity 全景、Mission 的 Task 全景） | `start_date` 开始时间、`finish_date` 完成时间、`depends_on` 前置依赖、`handoff` 完成后去向、`type_label` 类型标签 | `depends_on` 是同一块里别的计划条目的组件 id 列表（被指的条目要带 id，不能指自己）；类型标签是文字，例如 Agent Activity、Human Activity、Human Checkpoint。Mission 的 Task 全景条目用开始、完成时间写时间边界 |
| 治理点 `governance_point` | `judge` 判断人、`on_pass` 通过后去向、`on_fail` 不通过去向 | 判断人是本 scope 的主体 id，只作记录 |
| 关键里程碑 `milestone` | `target_date` 目标时间、`window_start` 时间窗口起点 | 只填目标时间是一个时间点，两个都填是时间窗口；关联 Task 用组件的 `refs` |
| 关键约束与依赖 `constraint_dependency` | `committed_by` 资源承诺主体、`commitment` 承诺内容、`commitment_scope` 适用范围、`commitment_due` 重要时间要求 | 带了承诺主体的是资源承诺，否则是资源约束；依据用 `refs` 指向承诺主体记的事件 |
| 新组件：必要业务输入 `business_input`（Activity 的执行目的与要求块） | `authority` 权威来源、`priority` 优先级 | 正文写输入，可带引用 |
| 新组件：自主判断边界 `autonomy_boundary`（同上） | — | 取上下文时与约束同读 |
| 新组件：里程碑判定 `milestone_status`（Mission 执行状态快照的 `milestones` 块） | `milestone` 里程碑（必填）、`achieved` 已成立（必填） | `milestone` 写 Mission 计划块里那条里程碑的组件 id；每条须带 `refs` 或 `artifacts` 作证据，否则 422 |

天枢不用就不用改。

## 七、读侧变化

- **生命周期**：状态集合按第二项。
- **升级前状态的标记**：对象在升级时处在被映射的状态，而且此后还没有 0.3 的事件推出新状态的，生命周期视图多一项 `upgraded_from`：`{contract_version, status, display_name, event_id}`，是 0.2 的状态、中文名与推出它的事件；不是这种情况时为 `null`。这样「升级前已交付、待确认完成」的 Task，和从没交付过的 Task 分得开。取对象的 `records.lifecycle`、列对象每个对象头的 `lifecycle`、取上下文各层表头的 `lifecycle` 都带这一项，取上下文的 Markdown 在「现在怎样」里写出升级前的状态。第 1.3 节。
- **取事件**：升级过的对象，事件跨两个版本；升级前的事件照 0.2 的种类给出（例如 `accept`、`reject`），0.3 的新事件种类见第一项。
- **取对象 `business` 组的三项新字段**（契约第 15.1 节，决 0.3-6）。三项都总在，不适用的类型为 `null`；列对象不给。三项都按对象当前的样子算，取对象时指定了 `version` 也一样。
  - **Task 计划的确认状态** `plan_confirmation`（Task 才有）：`{status, confirmed_event_id, confirmed_version, current_version, changes}`。`status` 为「草稿」（还没确认过）或「已确认」。草稿时 `confirmed_event_id`、`confirmed_version` 为 `null`，`changes` 为空列表。已确认时它们是最近一条 Task 计划确认与它钉住的版本，`changes` 是 Task 计划 `task_plan` 与 Activity 全景 `plan` 相对那一版的变化。
  - **Mission 的基线** `baseline`（Mission 已成立、有正式内容时才有，否则为 `null`）：`{confirmed_event_id, confirmed_version, current_version, changes}`。基线是最近一次立项确认（接受）、再确认 Mission 或一轮写回钉住的版本；升级前 0.2 的立项确认与写回也算。`changes` 是 Mission 计划 `mission_plan` 与 Task 全景 `execution_plan` 相对基线的变化。
  - **Task 改动待确认** `pending_change`（Task 才有）：`{since_version, components}` 或 `null`。Task 计划确认之后，任务定义块里的工作结果、验收标准组件与对照版不同时不为空。对照版是最近一条 Task 改动确认钉住的版本，没有时是第一次 Task 计划确认钉住的版本。`components` 是变了的组件 id。不为空时 Task 不能确认完成（第二项）。
  - `changes` 每项是 `{block, component_id, change}`，`change` 取 `added`、`removed`、`rewritten`（组件有任何不同即改写）。只比组件：块自己的文字、引用、链接改了不列，这时 `confirmed_version` 与 `current_version` 不同、`changes` 却为空。0.2 写下的组件经 0.3 修订重存会多出值为 `null` 的新属性键（第六项的属性），比较时去掉，不算改写。
- **Mission 计划**：谁能直接改见第三项。

升级时对象状态的对照（第 1.3 节）：

| 类型 | 0.2 状态 | 升级后 |
|-|-|-|
| Activity | 已交付 | 已关闭 |
| Activity | 调整中 | 进行中 |
| Task、Mission | 已交付、调整中 | 进行中（由对象 DRI 确认完成） |
| 其余 | — | 同名不变 |

## 八、切换前后：没切的客户端会怎样

切换之后，用 `tkos.world/0.2` 写这个 scope 会被拒。判权在协议检查之前，错误码因路径而异（ADR-0011 决定 4）：

| 写入 | 拒绝 |
|-|-|
| 0.3 已去掉的动作（验收通过、退回） | `FORBIDDEN`（403），判权这一步就拒 |
| 其余有目标的动作（修订、门、指派、生命周期、关注标记） | `PROTOCOL_BINDING_CONFLICT`（409） |
| 建对象、写状态快照 | `PROTOCOL_NOT_SUPPORTED`（409） |
| 记外部事件、登记与撤销委托、问题的各个动作 | `PROTOCOL_WRITE_DISABLED`（409） |

已在隔离栈上实测：升级后用 0.2 记 0.2 登记的全部 32 个动作（#176 的验收矩阵，#174 先测过其中 17 种），各得上表对应的错误码，prepare 与 commit 两个入口上库都一条没多。

- **重试**：升级前已提交、用同一幂等键重试的请求，照样返回原来的回执（200，标重放），包括验收通过、退回：重放按回执里的契约版本判权。例外是代记的回执：委托在升级后已被撤销的，重放是 `FORBIDDEN`。
- **撤回**：升级前记的门事件、生命周期事件，升级后不能撤回；要纠正，用重开或问题。
- **进行中的一轮**：0.2 开的一轮原样延续，候选照旧，由确认人按 0.3 接受或退回。
- **委托**：照常有效。

## 九、天枢要改的，汇总

1. 切换后请求信封带 `tkos.world/0.3`。
2. 「执行事项完成」改记 Task 的确认完成，代 Task DRI 记，引用证据；Activity 的交付即关闭。
3. 去掉验收、打回：打回改为提问题，已完成的改为重开（引用证据或问题）。
4. Task 开始前先确认 Task 计划（代 Task DRI 记，门族）；删治理点、改判断人前先确认治理点变更；Task 改了工作结果、验收标准后由 Mission DRI 确认（都属门族）。
5. 状态展示去掉「待验收」「调整中」；认得 `upgraded_from`。
6. 需要代人建对象、代人修订的，引导本人登记新增的两族。成立后的 Mission 计划只能代 Mission DRI 修订。
7. 按第八项处理切换前后的错误码。
8. 一轮进行中同步 Task 全景时，留意写回会按候选整块盖掉（第三项）；展示计划变化可读第七项的 `baseline`、`plan_confirmation`、`pending_change`。

## 十、可能变的

- 请求与返回的完整 JSON 以实测示例（`docs/world-v03-tianshu-examples.md`）为准。

其余都已锁版：五个新动作的名字与事件种类、新增两族的族 id、读侧三项字段（契约第 19.2 节决 0.3-2、0.3-6），结构化字段的字段名（第六项，#172），判断人在 Task 之上的治理点由 Mission DRI 记（决 0.3-9，用户 2026-10-15 确认）。

## 十一、时间表

- 0.3 2026-10-15 锁版；同日 10:19 world 换到 v0.7.0，10:25 五个 scope 全部升级到 0.3。
- 集团正式 scope 的预装（10/20–21）、演示 scope 的写回联调（10/22）与 10/29 的切换都按 0.3 做。
- 实测示例 2026-10-15 在本机隔离栈上生成（#178，`docs/world-v03-tianshu-examples.md`）；world 的冒烟 scope 上还没重跑。

## 十二、事件检索（2026-10-20 新增，锁版契约之外，2026-10-21 已上 world）

#201，ADR-0012。给「刚开的那个会」一步定位用：跨对象查事件，不用先知道会挂在哪些对象上。它是读接口，不改任何写入与事件语义，契约与登记都不变（锁版契约之外）；天枢不用它就不用改。

**上线**：随 v0.8.0 发布，2026-10-21 11:29 world 换到 v0.8.0 后可用。

`GET /v1/world/events`，凭证同其余读接口：

| 查询参数 | 含义 |
|-|-|
| `category` | 外部事件的类别：`meeting`、`review`、`delivery`、`acceptance`、`other`、`correction` |
| `occurred_from`、`occurred_to` | 发生时刻的起止，带时区（`+08:00` 在 URL 里写成 `%2B08:00`，或用 `Z`），两端都含；起晚于止是 422 |
| `subject` | 对象 id：`subject_refs` 含这个对象或它的组件 |
| `principal` | 记录者的 principal id，例如天枢服务主体 |
| `on_behalf_of` | 被代记的人的 principal id |
| `cites` | 一条事件，写事件 id 或 `event:<事件 id>`（`event:` 在 URL 里照写）。只看一层，见下 |
| `q` | `content.text` 里的子串，原样匹配：区分大小写，中文不分词 |
| `limit`、`cursor` | 每页条数（默认 50，最多 100）；上一页的 `next_cursor` |

- 都可以不给、可以组合；组合是「且」，`cites` 取到的几条也照样受其余条件筛。
- `cites` 取三样：
  - 这条事件本身；
  - `content.refs` 里引用了它的事件，例如会后另记的补充；
  - `supersedes_event_id` 指向它的事件：更正它的外部事件（`category` 为 `correction`），以及撤回它的门事件、生命周期事件，与取代链一致。

  不另加返回字段：每条事件本来就带 `content.refs` 与 `supersedes_event_id`，看得出是哪种关系。补充的补充、更正的更正不跟。会议条目的确认（飞书管理员提案里的 C4，还没定形）指向会后事件里的条目，不在 `cites` 里，以后另加筛选。
- 返回 `{"items": [事件…], "next_cursor"}`，按发生时刻、记录时刻、事件 id 升序；`next_cursor` 为 `null` 即最后一页。游标只对签出它的那组条件、那个调用者有效，换了条件要从第一页重取。
- 每条事件与取事件（`GET /v1/world/objects/{id}/events`）的形状相同：迟记 `late`、被更正与被撤回 `corrected_by`、`withdrawn_by`、被引用 `cited_by`（第十五项）、代记 `on_behalf_of` 与外部确认、可读正文 `readable_text`（第十四项）、产生它的动作 `action`。
- 迟记：带 `subject` 时按这个对象算，与按它取事件逐条相同；不带时按这条事件挂的任一对象算，所以挂了多个对象的事件可能与按其中某一个取事件不同。
- 不认识的、重复的查询参数一律 422 `INVALID_REQUEST`（取事件对多带的参数静默忽略，这里不同）；`subject`、`cites` 不是本 scope 的对象、事件时 404；scope 内没有生效指派是 403。
- 读的是按 0.2、0.3 记下的事件；world 没有 0.1 的事件。

会议链路的用法：

1. 定位刚开的会：`GET /v1/world/events?category=meeting&occurred_from=2026-10-28T13:00:00%2B08:00&q=灯塔`；知道挂在哪个 Mission 上的，加 `subject=<Mission id>`。
2. 会后修改照现在的写法：另记一条，`content.refs` 引用原会议事件；记错了用更正（`category: correction` 加 `supersedes_event_id`）。读时 `cites=event:<原会议事件 id>` 一次取到原事件、各条补充与更正。补充都引用原事件、不引用别的补充时，一层就取全。
3. 按参会人精确查还不行：要等会议规则定下来、事件有结构化的参会人字段（#201「不在本票」）；在那之前只能按正文里的名字查，可能有重名。

## 十三、等我记的门（2026-10-20 新增，锁版契约之外，2026-10-21 已上 world）

这一项不是 0.3 契约的变化，是锁版契约之外加的读侧接口（ADR-0012 总论，ADR-0013 本接口）。天枢不用就不用改。**已上 world**：随 v0.8.0 发布，2026-10-21 11:29 world 换到 v0.8.0 后可用。

`GET /v1/world/gates/pending?principal=<人主体 id>`：这个人现在等他记的门。

- **谁能读**：scope 内有生效指派的凭证都能读任何人的，只读凭证也能，不另开权限。天枢的服务主体不是人，必须带 `principal`，不带是 422。`principal` 不是本 scope 有效的人（Agent、不存在、不是 id），以及不认识、重复的查询参数，都是 422。scope 还有对象绑在 0.1、0.2 时是 409 `PROTOCOL_NOT_SUPPORTED`。
- **返回**：`{contract_version, principal, gates, optional}`。
  - `gates` 是等他记的门：现在能记的，与被守卫拦着的。
  - `optional` 是可记但不改状态的再确认与关注标记，只列能记的。确认 Task 计划第一次之前在 `gates` 里，之后在 `optional` 里。
  - 两张表都按等待起算从早到晚排。
- **每项**：
  - `object`：对象头，同列对象；
  - `gate`：`action`、`display_name`、`event_kind`、`recorded_by`；
  - `recordable`：至少一个结果能记；
  - `outcomes`：每个结果一项，`{outcome, recordable, blocked_by}`。没有结果的门，`outcome` 为 `null`。
  - `candidate_source`：候选来源 `{pins, event_id, snapshot}`，分别是门钉的修订、确认接受时写回的候选所在的承诺事件、对象最新的状态快照。不叫 `candidate`：取对象 `business.round.candidate` 是候选内容本身；
  - `waiting_since`：`{event_id, recorded_at}`，对象进入当前状态、开这一轮或 Strategy 指定本轮的那条事件。
- **被拦**：`blocked_by` 每项是 `{guard, description, waiting_on}`。`waiting_on` 每项是 `{object, gate}`：上游对象的简头，与它在等的门 `{action, display_name, recorded_by}`；没有门可等（例如要在周期目标里引用已确认的公司复盘）时 `gate` 为 `null`。在这个人自己手里的守卫（例如承诺 Mission 要带 Task 全景）`waiting_on` 为空。
- **判定**：以那个人的身份走一遍提交时的判权，只读、不提交。清单说能记的，他去 prepare 就能过；清单说被拦的，prepare 被同一条守卫拒。判定按对象当前最新修订、不带候选：带候选的承诺按候选判。指定 Strategy 本轮与确认治理点变更不在清单里。
- **门只由人记**：天枢读到某人能记的门，可以提醒他、生成请求消息（#197），不能替他记；代记仍要他本人登记的委托。
- 服务主体按委托覆盖的人第二版再做，候选到期见 #203。

## 十四、事件的可读正文 `readable_text`（2026-11-13 新增，锁版契约之外，未发版）

这一项不是 0.3 契约的变化，是读侧多给的一项（需求 A15），写入不变。天枢不用就不用改。

- 取事件、事件检索（第十二项）、取上下文、公司上下文里的每条事件多一项 `readable_text`。与 `late` 一样由读侧算出，不是事件里存的字段。
- World Capture 与服务来源写入的事件，`content.text` 是 `world-source-evidence/0.1` 的 JSON，键按码点排序，结论 `value` 排在最后，截前几百字就丢。这类事件的 `readable_text` 第一行是「类别：结论」（类别为事实、决定、建议、问题、待定，`value` 是数组时用「；」连起来），原话 `quote` 与结论不同时另起一行「原话：…」；没有 `value` 时第一行用原话。
- 别的事件为 `null`，照读 `content.text`。

## 十五、事件的被引用 `cited_by`（2026-11-13 新增，锁版契约之外，未发版）

这一项不是 0.3 契约的变化，是读侧多给的一项（需求 A15），写入不变。天枢不用就不用改。

- 取事件、事件检索（第十二项）、取上下文、公司上下文里的每条事件多一项 `cited_by`：`content.refs` 引用这条事件的事件，只看一层，按记录时刻、事件 id 升序；没有时为空列表。与 `late` 一样由读侧算出，不是事件里存的字段。
- 每项是 `{event_id, principal, recorded_at, text}`：`principal` 是那条事件的记录者 `{principal_id, principal_type, display_name}`，`text` 是它 `content.text` 的第一行，最多 300 字，没有正文时为 `null`。
- 用途：代录说明（`other` 外部事件，`content.refs` 引用代录的原事件）读原事件时就看得到。服务不从说明里解析替谁录，要看全文按 `event_id` 取那条说明。
- 与事件检索的 `cites` 是同一层关系的两头：`cites=event:<id>` 取到的补充，就是这条事件 `cited_by` 里的那些。

## 十六、取上下文的每对象事件上限（2026-11-19 改，锁版契约之外，未发版）

这一项改的是取上下文的裁剪（第 15.3 节「每个对象的事件条数上限」那一条），请求、返回的形状与裁剪原因都不变，天枢不用改。契约正文没改，这一条以 ADR-0027 为准，0.4 收进正文。它是 0.3 锁版后第一处改契约已定义的行为、不重钉的改动；同样标「锁版契约之外」的第十二至十五项是新加的读接口与字段，不改已有行为。

- 原来：每个对象留最新 10 条事件，不占名额的只有当前对象最近一次指派、推出它当前生命周期的那条。
- 现在另有两类不占名额：
  - 出发对象在近期窗口里的门事件：承诺、确认、再确认、Agreement、复盘确认、Task 计划确认、治理点变更确认、Task 改动确认。被后来的确认盖过的承诺也留在包里，「谁、什么时候过的门」读得到。上溯各层的门事件照旧占名额。
  - 每个对象最新的一条状态刷新事件 `state.refreshed`，每层都这样算。更早的状态刷新事件不论条数都裁掉，`plan.trimmed` 里记 `over_level_cap`。最新快照本来就在「现在怎样」里。
- 超预算的裁剪（补 48）不变，不另保护这些事件。默认上限、近期窗口与预算都不变。
- 为什么：11/19 冷问题回归里「某 Mission 承诺了没有」没命中，承诺被确认盖过，又被日进展每天写的外部事件和状态刷新事件挤出了上下文；近 30 天算进上限的事件里约三分之一是状态刷新。

## 十七、读隔离：装了读策略的 scope 上读面收窄（2026-11-29 新增，锁版契约之外，未发版、未开启）

这一项不改契约字节与写入，只在装了读策略的 scope 上生效（ADR-0029）；没装的 scope 每个答复与现在一字不差。读策略先装 shadow：只算、记运行日志，答复仍不变。切到 enforce 之后：

- 看不见的对象（兄弟单元的对象，公司域的快照）取对象、取状态、取事件、取子对象都答 404，与对象不存在的答复相同；公司域不是快照的对象取对象给 formal 视图，取状态、取事件、取子对象 404。
- 取对象的 `business` 多两项：`access`（`full` 或 `formal`）与 `withheld`（扣下的条目 `{kind, count, reason}`，例如看不见的关系对端只计条数）。formal 视图只给表头与已成为正式内容的定义类块，不带快照、复盘、问题、进行中的一轮、委托与投影项；还没确认的只给表头，`withheld` 写 `not_formal_yet`。
- 列对象只列看得见的（快照只列能 full 读的），不给条数；按 `unit_id` 筛看不见的单元答 404。
- 事件检索只列至少一个主体对象能 full 读的事件，`subject`、`cites` 指向看不见的答 404，`q` 只在可见事件里匹配；取事件与事件检索里的 `cited_by` 只留可见的引用事件。
- 等我记的门去掉调用者不能 full 读的对象，多一项 `withheld` 给去掉的条数；留下的门在等的上游，调用者列不出来的也去掉，`withheld` 另记 `waiting_on` 的条数。回执只有原调用者本人，或对回执涉及的每个对象都能 full 读的人取得到。
- formal 视图只读正式内容指针那一修订：`?version=N` 不是它答 404；属性只给正式属性与服务端写的（责任人），还没正式的只给标题与责任人，`withheld` 记 `attributes`。事件检索的 `late` 只比调用者看得见的事件。
- 取上下文：出发对象要能 full 读（从快照出发时它的主体也要），否则 404。公司域的上层只给已成为正式内容的定义类块，尚未正式的只给表头；看不见的上层连同以上各层不给。检索计划 `plan` 多一项 `withheld`（扣下的条目 `{kind, level, count, reason}`，块另带 `ref`，形成时带入另带 `item`），六问缺口写「另有 N 处因权限未取到」；形成周期目标时带入的公司复盘只给持 CEO、DOMAIN_DRI 的人，其余人那一节写「因权限未取到」，不写成没有。跨链关系里只凭 R4c 看见的别的单元的对端，引用另带它已正式的 `title`（还没正式的不带）。
- 公司全局会议取材：只列、只排看得见的对象；formal 级的材料带 `access`、`withheld`，不带事件，`gaps` 多一条 `access_withheld`（带 `withheld_count`）；`retrieval` 多 `inventory_range: visible`，`inventory_complete` 指看得见的范围内完整。
- Task 回写与应用入口 Task 修改的准备、核对，本人动作的核对：调用者要能 full 读那个 Task 或目标，否则 404；本人动作核对的 `current_objects` 只给能 full 读的，另多 `withheld`。
- 写入口（0.3 的动作、准备）：目标或期望版本是调用者看不见的对象而被拒时，答 404，与对象不存在相同；`subject_refs`、`content.refs`、关系等引用指向看不见的对象或事件时，按引用不存在答 422（与引用不存在的答复相同），所以 enforce 下不能引用看不见的对象；期望版本里有看不见的对象答 404；凭还没处置的问题才看得见的历史快照，只能引整条或 `#issues/<那个问题>`，别的块与组件按引用不存在答；外部引用冲突时占着它的对象调用者不能 full 读，消息里不写对象 id。写权不变；正文里写到的 id 不算引用。保证的是答复相同，不保证耗时。
- 列对象、公司取材、等我记的门的上游简头里，只能 formal 读的对象给正式内容指针那一修订的标题与版本，不给 `external_refs`；按 `external_system` 查找只找能 full 读的。
- 被拒的代读也记运行日志（只有 id 与原因）。
- 代读：天枢按当前用户展示时，在上面这些读接口上带 `X-World-Reader: <那个人的 principal id>`。天枢的服务主体要先由控制面签一条 scope 级 `--read-as` 授权；级别取那个人与服务主体中低的一级。没有授权或那个人不是本 scope 有生效指派的人答 403；写入口与名册、whoami 等不经读策略的读带了这个头答 422。取上下文的 `plan` 另记 `read_as`。
- 不认识新键的客户端照常读（ADR-0012 决定四）。
