# world 0.3 守卫判定与用例索引

本表对应 #244，以 `5e989be` 的实现为基线，逐条展开 [0.3 登记](world-registry-0.3.json) 的 14 个守卫。它是实现说明与取证索引，登记、[锁版契约](tkos-world-0.3.md)、profile、迁移和运行语义保持原样。每节列出读集、判定、使用它的迁移、拒绝与代记口径，以及 HTTP 用例。

## 共同的准入、错误与代记规则

- [world_v03.py](../../src/memory_service_runtime/governed/world_v03.py) 的 `authorize_gate`、`authorize_responsibility`、`authorize_review` 在同一治理事务中取当前事实；`guard_facts` 计算布尔值。请求不能自行提交守卫事实。
- [world_v03_lifecycle.py](../../src/memory_service_runtime/governed/world_v03_lifecycle.py) 的 `_Replay.choose` 先找状态、动作、outcome、disposition 匹配的转移，再要求该行每个守卫严格为 `True`；至少一行守卫全成立后，才按该行的记录者类别判权。
- 守卫没有成立的行：`Refused(reason="guard")` → HTTP 409 `INVALID_STATE`。消息为 `<动作> needs <未满足守卫> and <未满足守卫>[ or <另一行未满足守卫>].`。`and` 连同一行，`or` 连候选行；只列未满足项。没有独立的结构化守卫 id 字段。
- 找不到匹配转移：HTTP 409 `INVALID_STATE`，例如 `<动作> is not allowed at this stage (<状态>).`。守卫已成立但记录者类别不符：HTTP 403 `FORBIDDEN`。认证、激活策略、协议、参数与引用检查也可能更早拒绝；所以不能把每一个 403/409/422 都归为守卫。
- **代记**：服务先核当前委托是否覆盖动作族、目标域和被代记的人，再由 `judged_as_represented` 临时换成被代记的人的身份与当前指派，完成判权、责任人解析及守卫计算。事件和回执的记录者仍是调用者，另存 `on_behalf_of`；提交前重新核委托与权限。以下各节说的「记录者」在判定期间均指被代记的人。Agent 以自己的身份记门仍被拒绝。
- **重放**：读侧重放既有事件，不拿今天的事实重判过去的门。只有 Strategy 的 Agreement 分支依据事件留存的 `round_complete` 选行；新事件的准入才查当前事实。升级前 0.2 段按冻结的 0.2 引擎解释。

下文 `world_v03.py::方法名` 均在上述执行类文件；`world_v03_readers.py` 指 [读侧文件](../../src/memory_service_runtime/governed/world_v03_readers.py)，`world_v03_strategy.py` 指 [Strategy 轮次文件](../../src/memory_service_runtime/governed/world_v03_strategy.py)。测试写成 `文件::用例名`，可以直接传给 pytest；独立验收的检查名在末节列出。

## `parent_goal_confirmed`

- **读集 / 判定**：`world_v03.py::guard_facts` 从 Mission 最新修订的 `goal_ref.object_id` 找父周期目标，按其全部事件重放生命周期；仅 `status == "confirmed"` 成立。草稿、已承诺、已关闭都不成立。钉住的父目标旧版本或历史上确认过，不等于父目标当前已确认。
- **迁移**：Mission 承诺 `draft → committed`；确认接受 `committed → established`。有正式内容后的一轮重走也按该表判；退回那一行没有此守卫。
- **拒绝 / 代记**：不成立为 `INVALID_STATE`，消息含 `parent_goal_confirmed`；代记读同一个父目标，谁能承诺、确认另按被代记的人判。
- **HTTP 通过与拦住**：`acceptance/world_v03/features.py::guards` 的 `a_mission_is_committed_only_under_a_confirmed_period_goal`，分别在已确认与草稿父目标下承诺。

## `formation_anchors`

- **读集 / 判定**：`world_v03.py::formation_anchors` 先取要形成的载荷：本次承诺带候选时用候选合并后的内容，否则用最新修订。`goal_ref` 所指长期目标的**当前**生命周期须为 `confirmed`，否则立即为假。
- 再判 `review_ref`：进行中的一轮确认时，若没有本次候选，且留存候选含该字段，用候选的值（含显式清空）；否则沿用上述载荷。非空时该快照须已被确认；为空时要求 `confirmed_company_review(...) is None`，即本 scope 没有已确认的公司复盘。引用的快照类型、主体与版本在建对象、修订或候选校验阶段已检查。
- **迁移**：PeriodGoal 承诺 `draft → committed`、确认接受 `committed → confirmed`，含一轮重走；退回不要求它。
- **拒绝 / 代记**：不成立为 `INVALID_STATE`，消息含 `formation_anchors`；锚定事实不因代记改变，记录者权限按被代记的人判。
- **HTTP 通过与拦住**：`tests/test_world_v03_actions_db.py::test_a_company_review_confirmed_before_the_upgrade_anchors_a_period_goal_formed_after_it`，有已确认公司复盘后，不带依据被拒，带已确认依据能承诺。

## `round_complete`

- **读集 / 判定**：`world_v03.py::designation` → `world_v03_strategy.current_round`、`admission`。按记录顺序重放 Strategy 自己的指定、Agreement、确认与撤回事件；代记 Agreement 的人取 `COALESCE(on_behalf_of, principal_id)`。没有进行中的一轮时为假。
- 有一轮时确定本次同意的内容：草稿取最新修订，此后取本轮指定钉住的修订与候选。只计本轮、未撤回且 `revision_id` 等于本次内容的 Agreement；`set(designated) <= 已同意的人集合 | {本次记录者}` 时为真。重复同意同一内容另被拒，不贡献第二个人。
- **迁移**：Strategy 的 Agreement `draft → agreed`；已生效时的一轮在内部按同一张表推进。
- **拒绝 / 代记**：与 `round_incomplete` 互补；有轮且未齐时走另一行，单独为假不代表整条请求被拒。没开轮时两者都为假，`INVALID_STATE` 同时点名两项。被代记的人必须是本轮被指定的人；不是时由 `designated` 记录者类别拒为 `FORBIDDEN`。
- **HTTP 通过、另一行与无轮拦住**：`tests/test_world_v03_guards_db.py::test_round_complete_and_round_incomplete_require_a_round_and_choose_opposite_transitions`；跨版本补齐另见 `tests/test_world_v03_actions_db.py::test_a_strategy_round_opened_before_the_upgrade_completes_after_it`。

## `round_incomplete`

- **读集 / 判定**：同 `round_complete` 的轮次与内容。有轮时为 `not complete`，即本次同意后仍缺至少一个被指定的人；没有轮时也为假，不是无条件对前者取反。
- **迁移**：Strategy 的 Agreement `draft → draft` 自环，不换生命周期的推出事件；已生效时的一轮同样在内部走该行。
- **拒绝 / 代记**：补齐时它为假、`round_complete` 为真，请求进入已达成判断；未开轮时两项一起拦住。按被代记的人计一份 Agreement。
- **HTTP 通过、另一行与无轮拦住**：`tests/test_world_v03_guards_db.py::test_round_complete_and_round_incomplete_require_a_round_and_choose_opposite_transitions`，第一人同意后仍是草稿，第二人同意后进入 `agreed`。

## `review_of_subject`

- **读集 / 判定**：`world_v03.py::authorize_review` 的目标是快照。服务从该快照不可变的 `subject_ref.object_id` 得到主体，并钉住主体的当前最新修订，作为确认事件 `subject_refs` 的第二项；没有让客户端另填一个待关闭周期目标的参数。对这个主体调用引擎时，传入 `review_of_subject: True`。
- **迁移**：PeriodGoal 复盘确认 `confirmed → closed`，登记 `via: snapshot_subject`。公司复盘走独立分支，赋予已确认复盘效力、不推动生命周期；其他主体无此转移，提前拒绝。
- **拒绝 / 代记**：合法 HTTP 请求无法构造「对周期目标 A 调准入、却拿 B 的快照」的守卫假值。非周期目标、非公司复盘的快照为 `INVALID_STATE`，消息 `Only a company review or a snapshot of a period goal is confirmed as a review.`；这属于主体准入拦截。周期目标尚未已确认时由状态表拒绝。代记须满足 CEO 权限，主体关系保持不变。
- **HTTP 通过**：`tests/test_world_v03_guards_db.py::test_review_of_subject_closes_only_the_period_goal_named_by_the_snapshot`。
- **HTTP 主体拦住**：`tests/test_world_v03_guards_db.py::test_review_of_subject_refuses_a_snapshot_whose_subject_has_no_review_transition`。此负例不声称覆盖引擎收到 `review_of_subject=False` 的不可达分支。

## `once`

- **读集 / 判定**：`world_v03.py::guard_facts` 查本 scope 的 `gov_world_events`，`contract_version` 为 0.2 或 0.3、`kind == "core_battle.marked"`、第一主体是该 Mission。不存在这样的行才成立；不只看最新修订的 `core_battle` 属性。
- **迁移**：Mission 的核心战役标记在 `draft`、`committed`、`established`、`in_progress` 各有一条自环，不推动生命周期。
- **拒绝 / 代记**：第二次 `INVALID_STATE`，含 `once`；升级前标记也算。代记按被代记的人的 CEO 权限判，同一 Mission 的次数全 scope 共用。
- **HTTP 通过与拦住**：`tests/test_world_v03_guards_db.py::test_once_allows_the_first_0_3_mark_and_refuses_a_second_one`；跨版本拒绝见 `tests/test_world_v03_actions_db.py::test_a_core_battle_marked_before_the_upgrade_is_not_marked_again`。

## `task_panorama_present`

- **读集 / 判定**：`world_v03.py::task_panorama` 用本次候选合并后的载荷，未带候选则用最新修订。`execution_plan` 块至少一条组件同时满足 `type == "plan_item"`、`text.strip()` 非空、`attributes.responsible` 有值。不是查下级 Task 对象的数量；条目正文就是 Task 名称，组件责任人已在载荷检查中核属于本 scope。
- **迁移**：Mission 承诺 `draft → committed`，含已成立后开一轮的承诺；确认接受那一行不重新查全景。
- **拒绝 / 代记**：`INVALID_STATE`，含 `task_panorama_present`。代记只改变谁有权承诺，所检查的候选和全景不变。
- **HTTP 通过与拦住**：`tests/test_world_v03_actions_db.py::test_a_mission_is_committed_only_with_a_task_panorama`；开轮候选见 `tests/test_world_v03_mission_plan_db.py::test_a_round_carries_the_mission_plan_and_the_task_panorama_and_its_write_back_is_the_new_baseline`。

## `evidence_cited`

- **读集 / 判定**：`world_v03.py::citations` 读事件 `content`。`issues` 是 `refs` 中同时指向 StateSnapshot、且所指组件类型为 `issue` 的引用。`bool(artifacts) or len(refs) > len(issues)` 成立即有证据。
- 引用此前已钉定，不存在的事件、版本、块或组件会先拒绝。单独的问题组件不算证据；普通对象版本、事件、其他块/组件引用可算；材料链接只检查 URL 形状，不下载、不证明材料内容。证据是否充分、是否含正式验收条件由人判断。
- **迁移**：Mission、Task 确认完成 `in_progress → closed`；Task 另要求 `task_change_confirmed`。
- **拒绝 / 代记**：必带的 `content` 缺失先是 422 `INVALID_REQUEST`；带文字但无证据为 `INVALID_STATE`，含 `evidence_cited`。代记仍查本次内容，确认完成权限按被代记的对象 DRI 判。
- **HTTP 通过与拦住**：`tests/test_world_v03_actions_db.py::test_only_the_task_dri_confirms_completion_and_only_with_evidence`。

## `evidence_or_issue_cited`

- **读集 / 判定**：与上一节共用 `citations`；`evidence or bool(issues)`，至少一个证据或问题组件引用即可。纯文字不成立，链接有效性与引用存在性口径同上。
- **迁移**：Activity、Mission、Task 重开 `closed → in_progress`。Activity 由 Task DRI，Mission/Task 由对象 DRI 或上一级；不是由守卫决定谁能记。
- **拒绝 / 代记**：无引用的有效 `content` 为 `INVALID_STATE`，含 `evidence_or_issue_cited`；被代记的人须满足该转移记录者类别。
- **HTTP 通过与拦住**：`tests/test_world_v03_actions_db.py::test_an_activity_closes_on_delivery_and_its_task_dri_reopens_it_with_evidence`；问题引用见 `tests/test_world_v03_actions_db.py::test_the_mission_dri_reopens_a_task_on_an_issue_and_the_task_dri_may_withdraw_it`。

## `task_plan_confirmed`

- **读集 / 判定**：`world_v03_readers.py::task_plan_confirmed` 经 `_gate_events` 查该 Task 的 0.3 `plan.confirmed` 事件，存在至少一条即为真。计划确认是不能撤回的自环；后续改了计划不把这个事实变回假。0.2 没有此种事件。
- **迁移**：Task 开始 `assigned → in_progress`；确认治理点变更在 `assigned`、`in_progress` 的自环。升级前已开始的 Task 确认完成不额外要求重新确认计划。
- **拒绝 / 代记**：没确认过为 `INVALID_STATE`，含 `task_plan_confirmed`；代记查同一个 Task 的事件，确认计划本身按被代记的 Task DRI 判。
- **HTTP 通过与拦住**：`tests/test_world_v03_actions_db.py::test_a_task_starts_only_after_its_task_dri_confirms_the_plan`；治理点确认前置见 `tests/test_world_v03_task_changes_db.py::test_who_confirms_a_checkpoint_change_follows_the_judge_of_the_checkpoint`。

## `task_change_confirmed`

- **读集 / 判定**：`world_v03.py::guard_facts` 要求 `world_v03_readers.pending_task_change(...) is None`。没有计划确认事件时直接为 `None`；否则以最近一条 Task 改动确认钉住的修订为基线，没有改动确认时取**第一次**计划确认钉住的修订。
- 比对该版与最新修订 `definition` 块中 `outcome`、`acceptance_criterion` 两类组件，按 id 比整个组件。新增、删除、任一字段改写均算差异；块正文变化、Task 计划其他组件不算。差异列表为空才成立；改回基线内容也会变回成立。
- **迁移**：Task 确认完成 `in_progress → closed`，与 `evidence_cited` 同行。没有要求额外提交「已确认」标志。
- **拒绝 / 代记**：有差异为 `INVALID_STATE`，含 `task_change_confirmed`。代记不改变比对基线；确认完成仍要求被代记的人是 Task DRI。
- **HTTP 通过与拦住**：`tests/test_world_v03_actions_db.py::test_a_changed_outcome_after_the_plan_is_confirmed_holds_completion`；验收标准与委托见 `tests/test_world_v03_task_changes_db.py::test_a_changed_acceptance_criterion_is_confirmed_on_behalf_of_the_mission_dri_and_the_task_completes`。

## `task_change_pending`

- **读集 / 判定**：同上一节，要求 `pending_task_change(...) is not None`：计划确认之后，定义块的工作结果或验收标准相对基线存在差异。它与 `task_change_confirmed` 对同一个待确认差异互补。
- **迁移**：Task 改动确认在 `assigned`、`in_progress` 的自环，由 Mission DRI（`parent`）记；确认后以本次钉住的修订作新基线。
- **拒绝 / 代记**：无待确认差异为 `INVALID_STATE`，含 `task_change_pending`；被代记的人是 Task DRI 而非 Mission DRI 时记录者不符，`FORBIDDEN`。
- **HTTP 通过与拦住**：`tests/test_world_v03_task_changes_db.py::test_a_changed_acceptance_criterion_is_confirmed_on_behalf_of_the_mission_dri_and_the_task_completes`，改前被拒，改后由受托 Agent 代 Mission DRI 确认，之后 Task 完成。

## `checkpoint_authority`

- **读集 / 判定**：`world_v03.py::checkpoint` 先把 `checkpoint_ref` 钉为目标 Task 当前目标修订 `task_plan` 里的 `governance_point`；指别的 Task、旧修订、别类组件或不存在的组件为 422 `INVALID_REQUEST`，先于守卫。事件第二主体钉住治理点，`detail.explanation` 保存四项说明。
- `judged_above` 从 Task 的 Mission 沿主干向上，用当前责任人解析检查 `judge`：若是任何上层责任人（Mission DRI、RU DRI、CEO），有权类别为 `parent`（Mission DRI）；其余（含没写 judge）为 `self`（Task DRI）。`judge` 是记录字段，不能把任意指定的人直接变成动作授权人。
- 有权类别在记录者类别中时返回真，并让 `self_or_parent` 使用该类别的指派；只有另一类时为假；两类都不是时返回真，让后续记录者类别检查拒绝。因此不能把这个布尔值脱离记录者检查理解为「该人已获授权」。
- **迁移**：Task 确认治理点变更在 `assigned`、`in_progress` 自环，与 `task_plan_confirmed` 同行。
- **拒绝 / 代记**：另一类 DRI 来记是 `INVALID_STATE`，含 `checkpoint_authority`；两类都不是时为 `FORBIDDEN`。代记按被代记的人的责任关系选择 `self`/`parent`，事件仍记录实际服务主体。
- **HTTP 通过与拦住**：`tests/test_world_v03_task_changes_db.py::test_who_confirms_a_checkpoint_change_follows_the_judge_of_the_checkpoint`；委托路径见 `tests/test_world_v03_task_changes_db.py::test_a_checkpoint_change_is_recorded_on_behalf_of_its_authorized_dri`。

## `checkpoint_change_confirmed`

- **读集 / 触发**：`world_v03.py::check_revision_guards` 调 `world_v03_readers.unconfirmed_checkpoint_changes`，按登记 `revision_guards`。Task 计划至少确认过一次后，某次修订从最新载荷 `before` 到合并后的 `after`，删除 `task_plan` 中治理点，或改变其 `judge` 值（含无→有、有→无）触发。只改文字、添加治理点不触发；缺 judge 键与值为 null 都按 `None` 比较。
- **判定 / 在先**：对每个触发组件，取它最近的 `checkpoint_change.confirmed` 事件。没有则缺确认；有则把它钉住修订里的治理点与 `before` 比较，如果判断人已不同，确认已被一次改动用掉。二者相同时可放行本次删改；一条确认不能给其他组件使用，删除后该组件 id 不能复活。没有触发、尚未确认计划、类型不适用时无缺项。
- **适用动作**：Task 修订 `world_revise_object` 的前置检查，不是生命周期转移；由 `authorize_target` 在合并载荷、检查修订权限后调用。主干上级来修订也要过此守卫。
- **拒绝 / 代记**：缺项为 `INVALID_STATE`，消息 `<动作> needs checkpoint_change_confirmed: removing a governance point or changing its judge after the Task plan is confirmed needs a confirmation of that change first (<组件 id 列表>).`。代记修订查同一批确认；此前的治理点确认可以合法代记，权限已由 `checkpoint_authority` 判过。
- **HTTP 通过与拦住**：`tests/test_world_v03_task_changes_db.py::test_removing_a_checkpoint_or_changing_its_judge_needs_one_confirmation_per_change`；跨版本空属性见 `tests/test_world_v03_task_changes_db.py::test_a_task_plan_written_under_0_2_reads_no_false_changes_after_0_3_revisions`。

## 登记描述与代码逐项对照

这里的「省略」指登记的一句话不足以复现实现，未判为锁版契约冲突。以下细节随 #241 的 0.4 登记讨论，0.3 字节保持不动：

| 守卫 | 登记描述省略的判定细节 / 对照结论 |
|---|---|
| `parent_goal_confirmed` | 与代码一致；当前状态要求也排除已关闭的父目标 |
| `formation_anchors` | 省略本次合并候选、留存候选覆盖 `review_ref` 的选择顺序 |
| `round_complete` | 省略已生效后一轮使用指定时钉住的内容、重复与撤回的处理 |
| `round_incomplete` | 省略没开轮时两条守卫同时为假；有轮时与 complete 互补 |
| `review_of_subject` | 关系由快照读取路径构造，HTTP 上没有一个独立的假值入口 |
| `once` | 省略查 0.2 和 0.3 的全部标记事件；不是查一个可重置属性 |
| `task_panorama_present` | 与代码一致；非空名判 `strip()`，条目不等于 Task 对象 |
| `evidence_cited` | 省略排除问题组件的具体条件；材料链接不取回内容验证 |
| `evidence_or_issue_cited` | 与代码一致，复用同一证据/问题分类 |
| `task_plan_confirmed` | 与代码一致；确认过一次即可，后续计划修订不重置它 |
| `task_change_confirmed` | 省略无计划确认时为真、最近改动确认/首次计划确认的基线和全组件比较 |
| `task_change_pending` | 同上；无计划确认时为假，回到基线内容也消除待确认差异 |
| `checkpoint_authority` | 描述的是守卫与记录者检查合起来的授权；布尔函数对两类都不是的人返回真，随后由记录者检查 403 拒绝 |
| `checkpoint_change_confirmed` | 省略仅计划确认后触发、按组件最近一条确认、判断人比对与一次使用的规则 |

这次逐项对照没有认定新的代码与锁版契约正文冲突。`round_complete`/`round_incomplete` 的单项假值通常走另一行，独立矩阵已在 `acceptance/world_v03/matrix.py::NOT_APPLICABLE` 说明；本表用未开轮的双假负例补充。`review_of_subject` 的负例属于 HTTP 主体边界，不能声称是假值注入。

## 验证入口

- 新增 HTTP 边界：`python3 acceptance/runtime/infra.py run --migration -- .venv/bin/python -m pytest tests/test_world_v03_guards_db.py -q`。
- 已有 HTTP 回归：同一入口跑 `tests/test_world_v03_actions_db.py`、`tests/test_world_v03_task_changes_db.py`、`tests/test_world_v03_mission_plan_db.py`。
- 独立 API 进程矩阵：按 [验收说明](../../acceptance/world_v03/README.md) 建全新隔离数据库，运行 `acceptance.world_v03.run`。`features.py::guards` 的具名检查覆盖父目标、全景、证据、重开、待确认改动及复盘主体；`state_cells.py::state_cells` 逐格驱动 0.3 状态表，包括复盘确认、首次标记和 Strategy 两条 Agreement；`plans.py::plan_rules` 驱动治理点与 Task 改动规则。
- 文档完整性：`tests/test_world_v03_guard_docs.py` 核对 14 个守卫各出现一节、上列 HTTP 测试文件与函数存在。逐句判定仍需连同本表的源方法对照审阅；索引测试不替代 HTTP 或独立验收。
