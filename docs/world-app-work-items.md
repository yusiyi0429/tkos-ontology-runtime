# world 应用：跨 Agent 工作项

对应 #281。本模块持久保存本人已选择同步的必要待处理摘要、准确请求、具体确认关联和回执结果；业务事实仍由既有 world 动作产生。原始聊天、未同步来源草稿和凭证不进入工作项。

源代码支持待处理摘要、#279 的 `TaskRequest`、#280 的 `PersonalRequest`，以及 #278 手动普通事实原命令的 `RecordRequest`。请求由 `interface_version` 严格选择这三个已知模型；Record 只接受 world0.3 的 world_record_event，不接收任意动作 JSON。工程接线和真实客户端验收分别记录。

## 保存与隔离

迁移 `0045_world_app_work_items.sql` 新增追加式工作流历史表；追加的 `0046_world_app_personal_work_items.sql` 扩展个人请求类别，0045 原文件和已有历史保持不变。每次状态变化插入一个新版本，原内容不 UPDATE/DELETE。当前身份重新鉴权并取得 scope 栅栏后才读取或写入，应用角色与迁移所有者分离。

RLS 同时核对公司范围与当前凭证对应的本人。应用查询也显式限制 scope/principal，换人或换公司读不到前人的工作项。每个客户端使用自己的凭证；恢复只按同一主体和公司关联，不保存或复用旧客户端令牌。已有数据库读取角色只得到 SELECT；只有原本具备来源表 INSERT 的角色才得到新表 INSERT。

创建时的 `idempotency_key` 在本人/公司内识别同一保存请求。重试相同内容返回同一事项，换内容仍用旧键则冲突。修改工作项需要当前 `version`，不让旧窗口覆盖新决定；`GET ?version=N` 可查历史。列表游标复用现有工作台编码，绑定端点、本人和范围。

保存键只识别保存操作，不替代或重生成 request 内的业务幂等键。这里的 `expected_version` 是已读取工作项的修订号，不是 Task 或其他业务对象的版本。

## HTTP 接口

前缀 `/v1/world-app/work-items`。所有 POST 都写应用工作流记录，先要求完整凭证；所有 GET 可由当前合法只读凭证读取。普通成员通过插件工具调用，不需要运行这些维护接口或业务 CLI。

| 路径 | 输入与效果 |
| --- | --- |
| `POST ""` | `idempotency_key`、`title`，以及 `pending`、准确 `request` 或原 `record_command` 三选一；保存为 pending 或 prepared |
| `GET ""` | `limit`、`cursor`；列当前本人的事项 |
| `GET /{id}` | 当前版本；可用 `version` 读历史 |
| `POST /{id}/request` | 当前 `expected_version`，以及新 `request` / 原 `record_command` 二选一；回到 prepared，不带旧批准与结果 |
| `POST /{id}/confirm` | 当前版本与完整 `DialogueConfirmation`；核对当前来源/基线，保存准确 submission，不提交业务 |
| `POST /{id}/submit` | 当前版本；Task/Personal 必须本轮具体 confirmation，Record 沿原明确普通记录意图而不加重要事项审批。先持久保存意图，再执行原动作 |
| `GET /{id}/result` | 独立核对已保存 submission 或原普通 record 命令的结果，不改工作项 |
| `POST /{id}/recover` | 当前版本；先查原准确回执、当前字段及来源状态，记录核验结果，不提交业务 |
| `POST /{id}/retry` | 当前版本；先查原回执，只有 submitting 且尚未提交、基线未失效时才原样重试旧 submission |
| `POST /{id}/reject` | 当前版本；理由可选，停止本工作流的后续处理，保留历史，不撤回或改写业务动作 |

MCP 定义在 `tkos_world_mcp/work_items.py`，只做工具参数形状与宿主 JSON 字符串兼容；HTTP 面拥有完整模型与业务校验。各操作字段如下：

| 工具 | 字段 |
| --- | --- |
| world_app_list_work_items | 可选 limit（1–100）、cursor |
| world_app_get_work_item | item_id；可选 version |
| world_app_save_work_item | idempotency_key（16–128字）、title（1–200字）；pending/request/record_command 三选一 |
| world_app_attach_work_request | item_id、expected_version；request/record_command 二选一 |
| world_app_confirm_work_item | item_id、expected_version、confirmation |
| world_app_submit_work_item | item_id、expected_version；confirmation 对 Task/Personal 必填，对 Record 不使用 |
| world_app_get_work_result | item_id |
| world_app_recover_work_item | item_id、expected_version |
| world_app_retry_work_item | item_id、expected_version |
| world_app_reject_work_item | item_id、expected_version；可选 reason（提供时1–2000字） |

confirmation 使用共用 `DialogueConfirmation`：mode 固定为 current_dialogue，decision 固定为 confirm，approved_digest 指向该准确请求，text 保留本人原话，confirmed_at 带时区。request 直接复用准备返回的完整模型：Task 分支为 interface_version/binding/command/digest；个人动作分支另保留 baseline。command 内的原业务请求、来源、版本和键不由工作项工具重新生成。

普通事实传入 `world_prepare_record` 返回的原 command，由服务端按当前本人/公司绑定成 RecordRequest 并生成包装 digest，Agent 不计算摘要。原 command 的 reason、params、幂等键及其他核心字段不添加确认前缀；沿原 ActionRequest 的同一规范化（例如 UTC 时刻及默认空字段），核心规范化哈希与既有 `/v1/actions` 提交保持一致。kind=personal_request 是本人应用请求的存储分组，不能据此认定是重要操作；允许动作及性质按严格 interface_version 模型决定。

Record 保存/准备不执行业务、不增加重要事项批准。原命令可能已经经 `/v1/actions` 提交，即使应用刚保存、尚无 submission，GET result 和 recover 仍先找原本人、原键、原核心哈希的回执；找到就只报告历史和当前读回，不再写一次。未查到不等于自动取得记录授权，提交仍须沿原明确普通事实记录意图和当前合法来源/目标权限，不能仅因“已保存”或含糊“继续”推造授权。

记录里的显式事件引用用于证据状态判定。更正命令的 supersedes 目标也保留有效性快照，供未提交时的并发检查；它不因被本次成功更正就自动成为新记录的失效证据。

Record 的 subject_refs 钉不可变历史修订，不因对象后来有新 head 就升级引用或禁止合法历史事实。显式引用事件的更正/撤回状态在绑定时记录，未提交请求的该状态变更会失效待重审。已提交请求始终先找原回执，结果分别给出原记录自身是否被更正、显式来源是否已被取代；无显式事件来源时标 not_cited，不宣称外部来源已经核实。普通事件始终是 unconfirmed_fact，不修改 Task 正式字段。

`pending` 只含 `summary`、具体 `reason` 和必要 `source_ref` / `target_ref`。原因可为目标未知、来源不全、待决定、缺当前权限或语义冲突。没有目标不猜测创建对象。两类请求沿各自完整模型保存，确认必须指向同一准确 digest；摘要指纹只保证关联，不是独立人类签名。

## 状态与恢复

| 工作流状态 | 含义 |
| --- | --- |
| pending | 已同步必要缺口，尚无可执行请求 |
| prepared | 保存了准确请求，尚未保存具体批准 |
| confirmed | 保存了本人具体决定，尚未由本工作流开始提交；这不证明其他入口从未执行过同一请求 |
| submitting | 准确 submission 已在业务调用前持久化，当前结果可能未知 |
| committed_unverified | 已知回执，独立字段读回尚未通过 |
| completed | 工作流已独立核验；业务不因此自动完成，实际状态看 `result.status`、`business_state` 或 `current_objects` |
| rejected | 本工作流不继续；不等于撤销已执行业务 |
| stale | 未提交的旧来源或基线已变化，需要重新准备和决定 |
| blocked | 当前提交/核验被拒；是否曾经提交仍以原回执查证，不从拒绝推断“从未执行” |

同人换客户端后先读服务器上的同一事项。prepared/confirmed 不会因“继续”、登录、工具许可或旧批准自动执行；Task/Personal 新提交仍需客户端提交本轮具体确认，普通 Record 沿原明确记录意图。准确请求、原键与已有确认在未知提交恢复时保持不变。

提交响应丢失后先 get/list 获取工作项最新 version，再用它 recover/retry；持久保存 submitting 意图已经使工作项修订前进，不能循环使用提交前的旧 version。只更新调用恢复时的工作项修订号，原业务 request、键与已有 confirmation 完全不变。

结果未知先独立查原回执。找到原提交后报告其历史结果、当前读回与来源状态，不制造第二个动作。未找到且目标/来源已变则失效；未变且确实处于 submitting 才能原样重试。已经明确提交的请求只核对，不因后来读不到记录而另造一次提交。

工作项更新与业务提交各自有事务。业务提交和回执继续沿原治理事务原子提交；应用先保存意图，业务提交后再保存结果。进程在两者之间中断时，下一客户端可凭已存准确 submission 找回原回执，不把应用状态字段当业务成功证据。首次保存时间和首次提交开始时间保留，恢复不重置它们。

本模块没有后台业务执行器，也不扩大角色或来源转存授权。服务重启与跨进程读取使用数据库，不依赖 Agent 聊天或本地状态文件。真实跨客户端安装、本人确认与三人试点仍由 #291 验收；本地合成数据回归不替代该项。

隔离故障回归会在独立子进程中调用真实个人动作提交，得到 committed 后立即退出，让调用方来不及保存工作流结果。另一客户端读到 submitting 后找回原准确回执，并核对核心门事件只产生一次；不使用生产测试开关，也不替换治理业务逻辑。

个人门的核验保留原回执和当前对象投影。门之后新增普通事实或状态快照即使未提高主体版本，也须报告后续知识变化，不能把原门回执说成仍覆盖全部当前事实；后续显示规则复用 #280 的核验实现。

## 主代理接线

独立 router 为 `world_app_requests_routes.router`；须在应用主入口和独立 MCP 应用通道接线，再分发技能。world/0.3 原 Agent 工具面保持原样；远程 `/mcp` 2026-11-18 19:22（UTC+8）起已下线。

MCP 接线只合并 work_items 的 TOOLS/READS/POSTS。三个 GET（列表、当前/历史项、只读结果）属于 READS；其余七个写工作流的操作属于 POSTS，不放到只读工具面。模板 POST 的 item_id 写入路径并从 JSON 体剔除，其他字段原样转发；原静态 POST 行为保持不变。

公共依赖是 `world_app_tasks` 的 TaskRequest/Submission/Verification 与 submit_saved_task/verify_task，以及 `world_app_personal_routes` 的 PersonalRequest/Submission/Verification 与 submit_personal/verify_personal。普通 Record 分支由 world_app_requests_record 绑定原命令，直接调用原 service、回执和事件读侧，不改核心 reason 或另造业务引擎；0045/0046 不变，没有新增迁移。

`tests/test_read_only_credential.py` 的新增非 GET 入口分类全部为 REFUSED：保存、附加请求、确认、提交、恢复记录、原样重试、拒绝。GET 列表、当前/历史项和只读结果核对可读。公共测试名单与 MCP 工具清单由主代理统一更新。
