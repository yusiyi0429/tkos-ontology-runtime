# Runtime A1：方法协议登记与围栏

日期：2026-09-10。本文档描述契约包 A 的 A1 部分在 Runtime 的服务端实现。
范围仅为 A1：Profile 登记、协议归属、全入口围栏、旧程序栅栏、迁移回填、兼容。
公司组合（A2）与 IC 交接（A3）不实现；相关动作名在信封模型层即被拒绝（422）。

## 1. 协议身份与冻结常量

| 项 | 值 |
| --- | --- |
| legacy 协议对 | `world.legacy-governed` / `world.governed/v0.2` |
| Contract-A 协议对 | `world.contract-a` / `world.contract-a/0.1` |
| legacy Profile | `urn:world:legacy:governed-v0.2` rev `0.2.0`，canonical hash `93c5278a…182598` |
| legacy schema_version | `world.legacy-interpretation-record/0.2` |
| ProfileCore schema_version | `world.profile-core/0.1` |
| 主契约字节 SHA256 | `7ac96e6f660da650356a9f880dc5daacca61ddb4464e2a471e061e2246e7c5d2` |
| 冻结 profile-core.json 文件 SHA256 | `166f390707ab687c72554f515440877a724aecdf28fea4b0cc72236a833966df` |
| 写能力 GUC | `app.runtime_write_capability='world-runtime-a1'` |
| 控制面 GUC | `app.gov_control_plane='on'`（且 session_user 必须真是数据库 owner/成员） |

常量集中在 `governed/profile.py`；规范化与摘要（world-json-v1）在 `governed/canon.py`。
字节规则与固定向量见 [world-json-v1 规范](contracts/world-json-v1.md)。
冻结工件（profile-core.json、主契约精确字节）随包携带于
`governed/resources/`，由 `governed/artifacts.py` 装载并在装载时校验钉住 SHA256；
运行时不解析任何 Semantica 目录绝对路径。

## 2. 数据表（migration 0018，全部 ENABLE+FORCE RLS + append-only 触发器）

- `gov_method_profile_revisions`：每 scope 已安装 Profile/解释记录；(scope,profile_id,revision) 唯一，
  同 identity 不同内容由控制面拒绝（PROFILE_CONTENT_CONFLICT）。
- `gov_protocol_policies`：创建归属策略；`domain_id NULL` 表示 scope 默认，域级覆盖（部分唯一索引）。
- `gov_protocol_support_registry`：当前支持矩阵（含 `contract_version` 精确列），按 registry_seq 取最新。
- `gov_protocol_control_events`：控制面审计事件。
- `gov_object_protocol_bindings`：对象协议绑定，PK (scope_id,object_id,binding_version)，
  复合 FK 绑定 profile 三元组，receipt FK DEFERRABLE。

## 3. 服务端归属与门槛（governed/protocol.py）

协议归属只由服务端从绑定/策略/registry 决定，客户端不得自选中。
请求可选字段 `contract_version` 只声明客户端理解的动作格式；缺省/null 不改变
legacy request_hash（`model_dump(exclude_none=True)`，tests/protocol_a1 有 golden）。

门槛顺序：先完成 404/403 认证授权，再返回任何协议错误，协议细节不泄露对象存在性。
prepare 与 execute 共用本模块。

- `gate_target_action`：目标对象绑定存在 → registry 精确版本 + 编译白名单 →
  profile hash + implied 语义匹配 → Contract-A 目标的声明矩阵 → legacy 的
  can_write/actions 校验。
- `resolve_creation`：域策略优先、scope 默认兜底、两者皆无 fail closed；
  policy 的 default_profile_ref 必须语义属于策略协议（implied 匹配）；
  Contract-A 业务创建在 A1 一律 ACTION_NOT_SUPPORTED_FOR_PROTOCOL；
  evidence 上传走 `for_evidence` 分支只看 `evidence_upload`。
- `gate_dependency`：写入拉入的每个非目标对象必须与写入同协议，否则
  PROTOCOL_BINDING_CONFLICT。
- `gate_effect_dispatch`：worker 外发前按**回执不可变 action_type** 逐对象重验当前
  registry（can_write 与 actions 成员）；撤总开关或撤单动作都能挡住已排队任务（B04）。
- 读侧：`read_metadata`/`list_metadata` 只对 registry 精确版本匹配且 can_read +
  readonly_compat 命中的绑定报告解释身份；`require_read_support` 是硬门
  （registration_status 必须 registered 且 interpretation_status ∈
  {legacy_v0_2, contract_a_metadata_read_only}，否则 PROTOCOL_NOT_SUPPORTED 409）。
  未登记对象标记 unregistered/unsupported_unregistered，绝不默认猜成 legacy。

冻结错误矩阵（全部 409）：PROTOCOL_UPGRADE_REQUIRED、PROTOCOL_NOT_SUPPORTED、
METHOD_PROFILE_UNSUPPORTED、ACTION_NOT_SUPPORTED_FOR_PROTOCOL、
PROFILE_CONTENT_CONFLICT、PROTOCOL_POLICY_MISSING、PROTOCOL_BINDING_MISSING、
PROTOCOL_BINDING_CONFLICT、PROTOCOL_WRITE_DISABLED。

## 4. 旧程序栅栏（DB 级，migration 0018）

- 写围栏：`gov_require_runtime_capability()` BEFORE INSERT/UPDATE 触发器覆盖 11 张业务表；
  `runtime_tasks` 上仅对 `task_type='governance.dispatch'` 设 WHEN 触发器——不携带
  capability GUC 的旧 writer/worker 无法写治理状态或领取/入队派发任务（在 HTTP 外发之前被挡）。
- 读围栏：`gov_scopes/gov_principals/gov_role_assignments/gov_credentials` 四张身份表加
  `AS RESTRICTIVE FOR SELECT` 策略，要求 capability 或控制面；旧二进制读到空身份集，
  在任何 S3/HTTP 副作用之前停下。新版 `db.authenticate` 在首条 credentials 查询之前设置
  capability（B03）。
- 提交围栏：`gov_objects` DEFERRABLE 约束触发器要求每个对象提交时有绑定；
  `gov_binding_insert_gate` 在绑定插入时校验：version>1 必须控制面、version1 不得已有绑定、
  profile hash 匹配已安装行、且 profile 语义必须属于绑定协议（legacy 钉固定 identity；
  Contract-A 钉主契约 SHA；其他协议对拒绝）。全部判定用 `IS NOT TRUE`——
  JSON 缺字段/null 得到 SQL NULL 时拒绝而非放行（B08）。
- capability 只是旧程序兼容围栏：不授予任何权限，不是管理授权，也不是对抗应用角色
  任意 SQL 的安全边界。管理授权由 `gov_control_plane_on()` 独立判定（GUC + 真实 owner 双条件，
  函数总返回布尔，绝不 NULL）。

## 5. 迁移回填

0018 逐 scope 设 scope GUC 后以控制面身份回填：legacy 解释记录、scope 默认策略、
两条 registry（legacy 全处理器 / Contract-A 只读元数据）、每个既有对象的 version-1 legacy 绑定；
每 scope 一条审计事件（含 object_bindings_inserted/object_count）。不重写任何历史
payload/revision/receipt/event/hash。
幂等性准确表述：**migration runner 重放幂等**（schema_migrations 跳过已应用项）；
直接重跑原始 SQL 不保证逐句幂等（binding INSERT 触发器先于 ON CONFLICT）。

B02（version-1 绑定属于新创建事务）以联合不变量证明，不加 xmin：旧对象完整回填 +
新对象提交必须有绑定 + 绑定 append-only 不可删 + version1 唯一。独立验收逐项验证。

## 6. 控制面（governed/control.py，`world-control`）

只读 `MIGRATION_DATABASE_URL`（owner DSN）；每个命令单事务，先设
control GUC + capability 并断言 `gov_control_plane_on()`，失败整体回滚；
输出 JSON（`{"ok": true, ...}` / `{"ok": false, "error": {code,message}}`，exit 2），
不打印 DSN/凭证。命令：install-profile（严格校验 + 契约 bytes 核对 +
钉住主契约 SHA + `pg_advisory_xact_lock(profile_id@revision)` 跨 scope 并发串行化 +
同内容幂等 no-op + 审计；--profile-json/--contract-file 缺省用包内冻结资源）、
install-policy、set-registry、freeze_writes（kill switch，保留 can_read）、
register-sentinel（ProtocolSentinel，无业务语义）、backfill-legacy（单 scope 只补无绑定对象）、status
（另报取上下文留痕的行数与占用，ADR-0007）。

freeze-writes 按契约版本冻结（#102）：

- 写门按版本取支持登记（`world.method`、`world` 每个契约版本各取最新一行），冻结就是给该版本追加一行 can_create/can_write/evidence_upload 全关、其余照抄的登记。读不受影响。
- `--contract-version world/0.2` 只冻这一版，另一版照常写；该版本在本 scope 没有登记时报 `PROTOCOL_NOT_SUPPORTED`。
- 不带 `--contract-version` 时冻结该协议在本 scope 登记过的全部版本。`world.method` 一直如此；`world` 原先只冻 registry_seq 最大的那一版，现在与 `world.method` 一致。其余协议不按版本登记，不带版本时行为不变；带版本时必须等于当前登记的版本。
- 每冻一个版本记一条 `freeze_writes` 控制事件，`detail.contract_version` 是被冻的版本；指定了版本的另记 `requested_contract_version`。
- 解冻用 `set-registry --contract-version <版本>` 追加一行可写的登记，也只动这一版。
- `status` 的 `write_switches` 列出每个协议、每个版本当前生效的 can_create/can_write/evidence_upload；`recent_control_events` 带上事件里的 contract_version。

#32 追加的命令：

- **evidence-orphans**：只读列出对象存储里没有修订引用的证据版本，以及被引用却缺失的版本（ADR-0006）。
- **凭证生命周期**：issue-credential、rotate-credential、revoke-credential、list-credentials。
  - 迁移 0038 给凭证加了 `expires_at`，过期的凭证认证不通过。
  - 迁移 0040 给凭证加了访问级别 `access_level`（`full` / `read`，#161）。`issue-credential --read-only` 签只读凭证，轮换沿用旧凭证的级别，列表显示级别。只读凭证在每个写入口、幂等重放之前被拒（403 `READ_ONLY_CREDENTIAL`），读与取上下文照常，见 ADR-0010。
  - 控制面会话（迁移所有者，加控制面设置）看得见全部 scope 的凭证，每条命令只处理 `--scope-id` 指定的那一个；运行时会话仍只看得见自己那一行，应用角色即使打开控制面设置也一样。
  - 签发与轮换必须写明有效期：`--expires-in-days N`，或显式声明 `--no-expiry`；部署脚本一律 `--no-expiry`（ADR-0028）。
  - set-credential-expiry 原地改当前有效凭证的到期（`--no-expiry` 或 `--expires-in-days N`），不换令牌，可一次给多个 `--credential-id`，一个事务；有一枚已吊销、已过期或不在这个 scope 就整批不改。每枚记 `credential_expiry_set`（改前、改后的 `expires_at` 与理由）。不推进 `auth_epoch`：改完的凭证提交时仍然有效，没有收回权限。
  - 新凭证只写进 `--token-file`：0600，不覆盖已有文件。路径先占住，事务提交之后才写入，命令失败就删掉占位，同一路径可以重试。命令输出与审计事件里都没有凭证本身，列表也不显示摘要。
  - 轮换时，旧凭证在 `--grace-minutes` 之后过期；宽限为 0 就立即吊销。
  - 立即吊销（revoke-credential，或宽限为 0 的轮换）先推进 scope 的 `auth_epoch`，与撤角色一样锁住 scope 行：已过栅栏的在途事务先提交，吊销再生效，之后的请求一律认证不通过。审计事件记下推进后的 `auth_epoch`。
  - 远程 MCP 登录签的凭证另有两条吊销路径，效果相同（迁移 0056）：同一人经同一 OAuth client 再登录时，这个 client 先前签给他的有效凭证在签新凭证的同一事务里吊销（记在 `credential_login_issued` 的 `replaced_credential_ids`）；持有者经 OAuth `/revoke`（RFC 7009）吊销自己呈交的那一枚（记 `credential_revoked`，actor `login-oauth`）。

#174 追加的命令（world/0.3 分支，随 0.3 锁版）：

- **upgrade-world**：`upgrade-world --scope <scope_id> --to world/0.3 [--dry-run]`，把一个 world/0.2 的 scope 原地升级到 0.3（world 0.3 契约第 1.1 节、决 0.3-7，ADR-0011 决定 2）。
  - 一个事务：先推进 `auth_epoch` 锁住 scope；装 0.3 的 profile 与支持登记（材料随包，不带文件参数）；已有的创建策略默认契约改成 0.3；有激活策略的域换上 0.3 的一版（已实现的动作，门动作按登记的门表，其余对全部 world 角色开放，内容写明 `contract_version: world/0.3`）；绑定在 0.2 的 world 对象追加绑定到 0.3（已在 0.3 的跳过、0.1 的不动，只计数）；0.2 的支持登记照旧列出动作、只关写开关；记一条 `upgrade_world` 控制事件，内容即输出。
  - 输出：`objects`、`states`（每个类型、0.2 状态、0.3 状态的个数，没有生命周期的类型状态为 null）、`open_rounds`、`formation_candidates`、`not_rebound`，以及装了什么（profile、各策略与登记的序号、`auth_epoch`）和 `control_event_id`。`--dry-run` 做同样的检查与计算、不写库，序号与事件 id 为 null，另列 `mapping`（每个对象会映射成什么）。
  - 拒绝：`--to` 不是 0.3 或 scope 的创建策略不都默认 world/0.2、没有 0.2 的支持登记，是 `PROTOCOL_NOT_SUPPORTED`；已经升级过（有 `upgrade_world` 事件）的是 `WORLD_ALREADY_UPGRADED`，干跑也一样。
  - 重放回执按回执里的契约版本判权：重放时 `db.authorize_domain` 取写明这个版本、或没写版本的最新一版激活策略，所以升级前提交的 0.2 命令升级后重试照样拿到原回执，0.3 的策略里已经没有的验收通过、退回也是；不是重放的判权照旧取最新一版。升级之后手工装激活策略要写明 `contract_version: world/0.3`，否则 0.2 回执的重放会按它判。

ADR-0022 第 2 步追加的命令（结构核心，不开 HTTP）：

- **install-structure-policy**：`install-structure-policy --scope-id <scope_id> --content-json <文件> --reason <理由> [--actor <名字>]`，给 scope 装一版结构策略（`world-structure-policy/0.1`：凭哪个域的哪个角色可以做哪几种结构步骤，可收窄到持有人自己的域、限定可授的角色），ADR-0022 决定二。
  - 一个事务：推进 `auth_epoch` 锁住 scope；每条授权的持有位置必须是本 scope 的域，否则 `DOMAIN_NOT_FOUND`；`gov_structure_policies` 追加一行，`policy_seq` 为上一版加一；记一条 `install_structure_policy` 控制事件（`policy_seq`、`content_sha256`、`auth_epoch`、`reason`）。
  - 第一次装就是把这个 scope 交给结构核心：之后它的主体、角色指派与域只经结构核心写，`deploy/world-02/` 的 `add_principals.py`、`change_roles.py`、`add_domains.py` 在它上面被库拒绝（迁移 0063 的栅栏，SQLSTATE 55000）。没装的 scope 照旧由三个脚本写。
  - 输出另列每条授权此刻有哪些人坐着（主体 id 与显示名）；没人坐也照装：初始名册先装策略，再用 `structure-apply` 把管家加进来。应用角色对这张表只有 SELECT。
- **structure-apply**：`structure-apply --scope-id <scope_id> (--change-json <文件> --reason <理由> [--dry-run] | --request-json <文件>) [--actor <名字>]`，经控制面办一次结构变更（加人、改角色、建域、开通登录），ADR-0022 决定七。
  - 与结构接口同一套检查、同一个写库函数（`world_structure.commit`）、同一种变更记录（`gov_structure_changes`，入口记 `control_plane`，提交人记 `--actor`）。只对本人判的四条（启用的人、被他持有的授权条目盖住、不改自己、不动管家位）在这里不判，换管家位就走这条命令；其余规矩照判。
  - `--change-json` 加 `--reason`：同一事务里现场准备并提交。`--dry-run` 只准备，输出请求（新 id 已分配，带那一片名册的改前、改后摘要）与这一片改之前、改之后的名册，不写库。`--request-json` 原样提交一份 `--dry-run` 得到的请求，不再带 `--reason`、`--dry-run`；同一份再提交是重放，返回原结果、什么都不写。要能安全重试，先 `--dry-run`，再用 `--request-json` 提交。
  - 每次变更推进一次 `auth_epoch`；写完在同一事务里重读那一片名册，摘要必须等于请求里的改后摘要，否则整个回滚（`STRUCTURE_WRITE_MISMATCH`）。`gov_principals`、`gov_role_assignments` 的每行改动由触发器记进 `gov_roster_history`，挂在这次变更名下。写了库记一条 `structure_apply` 控制事件（`change_id`、`request_digest`、各步的种类、`auth_epoch`、`reason`）；重放与 `--dry-run` 不记。
  - 拒绝：没装结构策略的 scope 是 `STRUCTURE_NOT_MANAGED`；准备之后那一片名册变了是 `VERSION_CONFLICT`，重新 `--dry-run`；同一个变更 id 换了内容或提交人是 `IDEMPOTENCY_CONFLICT`；意图或请求不合形状、规矩不成立的输入是 `INVALID_REQUEST`，状态不允许是 `INVALID_STATE`，指的东西不在本 scope 是 `NOT_FOUND`。
  - 开通登录（ADR-0022 决定六）：`add_principal` 带 `login`（`email`、`pairing_code`、可选 `read_only`），或单独的 `open_login` 意图（另带 `principal_id`）给已经加进来的人开通。邮箱与配对码是新同事在登录页「第一次使用」（`/oauth/enroll`）填邮箱、设密码后拿到的；步骤里只记配对码的 SHA-256。提交的事务里由迁移 0072 的 `gov_login_enrollment_link` 把申请变成账号、连到这个人。申请不对（配对码或邮箱对不上、用过、过期）、这人在本 scope 有过凭证或账号、邮箱已有账号（用 `issue-invite`），都是 `INVALID_STATE`，整个变更回滚。

应用角色即使被历史脚本宽泛 GRANT，也只能 SELECT 控制面 4 表（acceptance/runtime/infra.py
REVOKE INSERT + 断言）；`WITH CHECK gov_control_plane_on()` 使非 owner 写入仍被拒。

## 7. 读投影与解释标识（A1-12）

- 对象 GET、revision GET、workbench objects/revisions/action-receipts/relations/responsibility
  响应附当前 protocol 元数据；revision 字节与 payload_hash 不动。
- context_pack/context_snapshot/responsibility/narrative 旧解释分支只在
  interpretation_status == legacy_v0_2 时运行；Contract-A 对象是
  metadata_read_only，不复用旧 DRI/acceptor 语义；不可解释对象显式 excluded
  （reason + protocol 身份），不猜成旧含义。
- Narrative 第二事务对每个 fact 与 source 重验当前权限、精确 revision、read support，
  且要求 interpretation_status 仍为 legacy_v0_2（B09）：两事务之间合法的
  控制面改绑为可读 A metadata 也得到 409 NARRATIVE_SOURCE_CHANGED，不返回旧含义事实。
- **B10 legacy 派生解释收口**：`protocol.require_legacy_read_support` 在
  `require_read_support` 之上要求 interpretation_status 恰为 legacy_v0_2，
  否则 409 PROTOCOL_NOT_SUPPORTED。接线点：context_snapshot 存储 selected 项与
  其 delivery_review 的 WorkItem；`delivery.read_delivery_review` 的 review WorkItem；
  `delivery.read_outcome_assessment` 的 observation/evidence 解析对象与每个
  acceptance 的 work_item/deliverable 业务参与对象。明确**不**推广到：原始
  object/revision metadata GET、一般 source_reference 边、不可变 receipt/重放、
  Evidence 原件按 A 元数据权限的下载。Narrative 的 NARRATIVE_SOURCE_CHANGED/409
  矩阵保持不变。
- Context Pack 的 selected 与**全部** excluded 分支（含 no_effective 与
  source_not_known）均附本轮已读取的 protocol 身份；旧存储 snapshot 字节不改写。

## 8. 切换前置与边界

- 切换前停旧 writer/worker 并静默排空在途任务；不宣称追回已在途副作用。
- A1 只做 Contract-A 的登记与元数据/读支持；A2/A3 业务创建与写动作拒绝，
  不造成功签认做演示。
- 认证/授权边界（401/403/404）不变且在协议错误之前。
