# 来源异常飞书提醒（#289）

目标是把已有 Source runs 中持续覆盖故障或需要本人处理的事项，经已核本人飞书绑定送达；正常运行安静，同一来源问题只保留同一告警及恢复更新。运行收到、提醒送达、经营事实完成分别记录。当前工程不配置真实 app secret、不借任何 Agent/CLI 凭据，不进行真实绑定或发送；这些能力需部署配置和逐项真实验收。

## 官方适配与身份

仓内有限 Feishu 适配只访问官方 HTTPS 域名，不接受任意 connector URL，也不要求另建外部权源服务。

- [获取授权码](https://open.feishu.cn/document/authentication-management/access-token/obtain-oauth-code)：`https://accounts.feishu.cn/open-apis/authen/v1/authorize`，client_id、response_type=code、redirect_uri、state；授权码五分钟且一次使用。
- [当前用户 token](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/authentication-management/access-token/get-user-access-token-v3)：`POST https://accounts.feishu.cn/oauth/v3/token`，form-urlencoded 的 authorization_code/client_id/client_secret/code/redirect_uri。confidential app 必须提供 app secret；不请求 offline_access，不保存用户 access/refresh token。
- [获取用户信息](https://open.feishu.cn/document/server-docs/authentication-management/login-state-management/get)：仅以内存中的用户 token 取实际 open_id 与 tenant_key。身份不按名称、邮箱搜索或请求中的 open_id 推断。
- [当前自建应用 token](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/authentication-management/access-token/tenant_access_token)：同 token 端点使用 client_credentials，返回 access_token/expires_in，以应用身份调用消息接口。
- [发送消息](https://open.feishu.cn/document/server-docs/im-v1/message/create) 为 `POST /open-apis/im/v1/messages?receive_id_type=open_id`；[更新消息](https://open.feishu.cn/document/server-docs/im-v1/message/update) 为 `PUT /open-apis/im/v1/messages/{message_id}`。[官方 SDK 的 uuid 说明](https://larksuite.github.io/oapi-sdk-java/com/lark/oapi/service/im/v1/model/CreateMessageReqBody.Builder.html)只承诺一小时去重，不是永久幂等，也不是可按 key 读取回执的证明。

World 本人先创建有时限、随机 state challenge；官方登录回调只核验 provider 身份并关联原 challenge。随后仍须当前同一 World 本人确认具体 app/open_id/tenant 与来源提醒用途，才激活绑定。回调不直接激活、不更换 World 主体、不赋予业务角色。拒绝过期、重用、跨人/公司、app 或 tenant 不符的 proof。数据库只留 state 摘要和必要核验结果，不留 OAuth code 或用户 token。

服务配置是一份明确的 World scope↔Feishu tenant/app 对应关系，不能用两个独立 allowlist 形成任意组合。专用 app 级 secret 沿现有 `NAME`/`NAME_FILE` 读取及固定错误脱敏风格；不搜索本机 Agent/CLI 私有文件。没有配置、有效绑定或相应当前权限时，状态明确为 not_configured/unverified/blocked，不能宣称 connected。

## 状态、去重与维护策略

十五分钟先作为可解释的维护策略常量，不是生产 SLA。基于真实运行原始时点和当前选定版本，保留首次问题时刻；重试不刷新它。旧运行回执不能证明当前覆盖，就按最后已知检查描述“当前覆盖未知”，而不是“当前无工作”或伪造仍在失败。

本人确有待处理事项时可以即时提示；普通暂态故障先合并，持续时才提醒。消息只使用固定的影响、当前处理状态、本人必要动作和本人有权打开的查询引用，不夹带材料原文、凭据或要求普通成员查日志/运行终端。维护方承担诊断。

每个已启用来源维护一个有限 watch 和不可变状态修订，复用 Runtime task queue/Worker 的 claim、lease、失败与恢复。worker 只凭本票实际任务/有效 lease 读取绑定 watch 的必要覆盖元数据，重新核对当前人、权限、来源选择及绑定；不保存个人 token 或给 Worker 通用跨人私密查询权。没有新的观察时仍可查询已有问题和覆盖截止，但不能制造新业务事实。

同一问题 episode 合并，不为每次轮询、重试或相同来源失败创建新消息。恢复后有已知 message_id 才更新同一条消息。覆盖问题按后续合法运行核对；来自当前 Source pending 的必要本人处理，按共享的真实回执、准确目标/字段和当前依据核对解除，`pending_basis=source` 与本机运行报告的 `run` 分开。本人处理解除不冒充来源覆盖已完整，也不表示 Task 正式完成。来源/身份授权撤回后停新派发，保留历史与停止原因。

发送前先持久保留原操作意图、uuid 和固定内容。新发送响应未知、进程在发送边界退出或回执不完整时进入 delivery_unknown，维护方处理，停止盲目生成新消息或假造“按 key 找回”。只有明确未发送的拒绝（例如明确限流）才可重试。已知 message_id 的同内容 PUT 可以原样重试；不以创建新消息替代失败的原消息更新。

## 公共入口与配置

独立个人应用入口提供：配置/绑定状态、开始本人官方登录核验、读待确认核验、确认/撤回绑定、对已有来源启用/停用提醒、查询问题/发送状态、触发一次真实 SourceRun 检查及受限重试。MCP 名均以 `world_app_sources_` 开头，参数与响应日志继承 Source 最小投影；code、token、state 和 provider 全文不进日志。公司没配飞书适配（GET `/connection` 答 not_configured）时 `/app/mcp` 不列这 11 个工具（A29）；配好后至多 10 分钟，新开的连接重新列出，已开着的连接要重连。所有本人写入口拒绝只读凭证；官方 OAuth 回调由一次性 challenge 授权，不能借回调完成绑定或经营写入。

HTTP 根为 `/v1/world-app/source-notifications`：GET `/connection`、`/bindings/challenges/{challenge_id}`、`/watches`、`/selections/{selection_id}`；POST `/bindings/prepare`、`/bindings`、`/bindings/revoke`、`/selections/{selection_id}/{enable,disable,evaluate,retry}`。`enable` 使用当前 selection_version，其余来源控制使用 watch 的 expected_version。七个 POST 都属只读凭证拒绝类；GET `/oauth/callback` 属一次性 provider proof 回调，不是业务写入或绑定激活。回调专有中间件会在访问日志前去掉 query，内部只在本次调用内取回 code/state。

`world_get_connection.capabilities.source_notifications` 每次查询当前专用 HTTP connection，分别给出 not_configured、unverified、identity_verified、unknown 或 human_required。不会仅因工具已安装就给 available，读取失败也不复用先前已核状态。

## Worker 读取闭包与审查依据

共享 `world_app_source_pending.unresolved` 保留原 SourceRun 的当前待办和更正复核语义。人用接口继续按当前凭证与 world readable 约束核对；Worker 另起 app-role、数据库 READ ONLY 事务，用本票实际 task ID/claim lease 推导固定 watch、本人、公司、selection/version，并创建只有 read 级别的新上下文。没有保存或借用人凭证、digest 或旧 AuthContext。

0050 提供有限 SECURITY DEFINER 投影，0051 补齐原 latest_snapshot 的版本化 subject_ref 谓词，0052 仅修正 state 查询别名与回执行变量冲突；已应用迁移不重写。每次投影都重新核对 live lease、最新 watch 指针、启用状态、当前本人/角色、有效绑定与准确来源版本，原始表在 purpose 模式不可直接 SELECT。所有根由服务端 watch→imports 关系得到，调用者不能上传 object、receipt 或 event 根列表。

| 范围 | 必要表、根与投影 |
| --- | --- |
| A 来源工作流 | `gov_world_app_source_selections/imports` 的当前 scope/person/selection/version，及其实际引用的 `gov_world_app_work_items`；只取状态、原因、处理人、准确请求标识和必要复核字段，不取原 quote/value 或确认原话。 |
| B 准确回执 | `gov_action_receipts` 限同本人、managed action key 或根工作项的准确回执 ID；只返回 receipt_id/request_hash/principal_id/action_type/recorded_at/status。误挂另一 Task 或无关操作时不给该 Task 参数载荷，维持目标/字段不符和未核状态。 |
| C 来源更正 | `gov_world_events` 限根 source event 的 supersedes 后继闭包；只取 ID、登记时点和更正/撤回关联，不取事件正文或邻居对象。 |
| D 受影响字段 | `gov_objects/revisions` 限 import 的准确 Task、已存基线版本、准确组件或 state block/refs、depends_on；不读取 backlinks、委托、议题或整 scope 丰富投影。 |
| E 当前解释与权限 | 当前 human/角色与同一 Task 的 protocol binding、profile、support registry，用于保留既有 world/0.3 readable 解释；这些不赋予新角色或 World 写权。 |
| F 资产边界 | 不开放 workspace 私有场景或资产表；只能核对原 Task 字段中的引用。无法取得的资产证据继续未核，提醒不声称已验证资产或正式完成。 |

负例覆盖：无上下文、仅伪造 AuthContext、伪造/过期 lease、混用另一 live watch 的 task/lease、请求内伪造 scope/person/selection、非根 work item/receipt/event/Task、错误目标复核、读取中撤 binding/source/watch/membership，以及数据库 READ ONLY/应用 read 级别拒写。正常人用比较保持一致；当前来源已改但错误目标已完成，仍不消掉原复核待办。

实例仅显式配置一份对应关系：

| 配置 | 含义 |
| --- | --- |
| `TKOS_SOURCE_FEISHU_SCOPE_ID` | 本实例允许提醒的准确 World scope UUID |
| `TKOS_SOURCE_FEISHU_TENANT_KEY` | 与该 World scope 对应的准确 Feishu tenant |
| `TKOS_SOURCE_FEISHU_APP_ID` | 对应企业自建 app ID；open_id 只在该 app 命名空间使用 |
| `TKOS_SOURCE_FEISHU_APP_SECRET` 或 `_FILE` | 服务端 app secret；两者不可并设，不是个人用户 token |
| `TKOS_WORLD_PUBLIC_URL` | HTTPS world 公共根；派生 callback 必须在 Feishu app 的回调白名单内 |

app 需开启机器人能力及官方 `im:message:send_as_bot`、`im:message:update` 权限和相应可用范围；登录仅请求本人身份所需 scope，不请求 offline_access。配置、实际 bot 可达性和一次 provider 接收回执分开；`identity_verified` 只说明核过该身份，不保证未来任何时刻可发送。

watch 复用 Runtime 队列，每五分钟检查已有运行/待处理元数据；不是本机读取或新业务执行器。Source change/end-of-day producer 没有默认十五分钟心跳义务，单纯旧成功/无新活动只显示覆盖截止和未知，不能被当成持续故障。已有明确失败尚无后续合法完整观察，才按维护策略提醒；具体本人待处理项可即时提醒。显式 evaluate/retry 只替换未执行的检查任务，旧任务按精确引用成为 stale/no-op；已经 in_progress 不重建。默认 enqueue hash/即时语义保持，新 delay 在原 INSERT 设置并参与幂等摘要，不放宽原队列 transition。

新发送结果未知时，本票没有“按 key 查询”或猜测 message_id 的接口，也不会停用/启用就忘掉同接收人的未知原意图。真实维护核对与重新授权范围另办。十五分钟策略不是已实现生产 SLA；没有配置默认 not_configured，实际配置、本人绑定和发送仍未在真实账号验收。

## 工程验证

自动化只假官方 Feishu HTTP 边界，核心用真实 HTTP 与隔离 app-role PostgreSQL，owner 仅播种/迁移。覆盖：默认未配置、当前人绑定、OAuth 拒绝/重用/跨人、安静正常、持续故障、同问题合并、恢复更新、原时点不重置、接收超时后未知且不重复骚扰、明确拒绝后的重试、发送前撤权、只读/跨公司隔离；另做 MCP、迁移、包内容与真实导入校验。真实 app 配置、收件人绑定、真实发送及部署均单独留验收边界。


本地工程检查（隔离合成来源与账号，2026-10-29）：

- 通知/受限读取/MCP真实矩阵/SourceRun/迁移重放/发布授权同组：55 项通过；随后补齐的受限读取定向组 14 项通过，其中包含 state/依赖准确复核后竞争变化的两项新增用例。
- app-role Runtime queue/worker 与授权回归：14 项通过；只读分类、remote MCP、工作项、本人动作、Source日志与更正协议：40 项通过。
- 0052 正式应用前，在回滚事务使用真实治理 fixture 与 queue claim 调用 component/state/depends_on/receipt/correction 正反分支；0050–52 正式迁移及空库重放均通过，应用角色非 owner/superuser/bypassrls。
- 最小 ruff、import 分层、diff 检查通过；实际 sdist/wheel 构建并从 wheel 导入七个模块，验证四条通知 SQL、Worker 注册、OpenAPI 和十一个 MCP 工具。
- `artifacts/world-plugin/world-0.9.0.zip` 解压后的三清单版本、技能/MCP路径与无私密文件检查通过；Claude 本地校验无错误/警告。它建议 marketplace 安装行，但仓库尚无获批 marketplace 发布，未编造安装地址。此项不证明 Codex/Claude 真实安装、OAuth 登录或飞书账号可达。


独立规格复审补齐（#289）：权限抑制只改变 suppressed/权限原因，`delivery_unknown` 保留；旧 sending 且没有 message_id 的发送意图在撤权或停用时也保留为未知。真实 Worker 已处理过撤权任务后，同一 app/tenant/open_id 重新核验和启用仍不能再次创建原消息；已知 message_id 的恢复更新继续使用同一消息。此冻结没有一小时到期自动解除的分支，不借平台有限 uuid 去重假装永久幂等。

0054 只收窄 SQL purpose 投影：import pending 只取 code/reason，handler 只取 role/principal_id，work item pending 只取 reason；last_error/result/verification 继续只取既有有限 code/readback/receipt_id，不把 parser message、summary、原 quote/value 交给 Worker。没有有效字段映射的 import 不读取 Task 字段，原待办仍保留，不能据此算完成。人类正常历史和诊断读回不变。

修复证据：先在原实现用真实队列/PG复现两项失败（另一已知消息恢复对照通过），再在回滚事务执行新 SQL 的原组件/state/依赖/回执/更正分支及真实非法日期 sentinel 隐私路径，4 项通过后应用0054。随后综合通知/受限读取/MCP/SourceRun/迁移/授权61项通过；追加的外部send边界退出→真实事务回滚→停用/重启不盲发用例1项通过。静态检查与 import 分层继续通过，旧迁移未改。真实账号发送和部署验收仍不在这组证据内。


账号来回切换也按准确接收人恢复：enable 在核过当前本人、来源版本和当前官方绑定之后，按同一 scope/person/selection 及 app_id/tenant_key/open_id，从原 append-only watch/binding 历史取该接收人的最新提醒状态。历史绑定仅标识消息归属；新 watch 总是绑定本次已核验、确认的当前 binding version。A→B→A 不因最近一次接收人换成 B 就丢弃 A 未核清的原 issue/send_key/首次问题时点；B 有权接收自己的必要提醒，A/B 的已知消息各自更新。

历史检查时点随状态保留，enable 不产生 Source 恢复证明；仍由 Worker 在当前授权下重新核对实际 SourceRun 和待办。真实旧 episode 已核对恢复且原消息已更新后，新的具体待处理问题可以形成新 episode；未知创建仍等待维护核对。三项新增真 HTTP/queue 回归先红后绿，覆盖未向 B 派发、实际向 B 派发、A/B 各自已知消息恢复更新，以及已核清旧问题后的必要新提醒；未增加表、迁移或权限。

该补丁的通知/purpose/MCP/SourceRun/迁移/授权综合65项通过；最小ruff、import分层、diff与sdist/wheel构建通过，实际wheel已核到按准确接收人恢复的查询。真实账号配置、发送和部署仍未执行。
