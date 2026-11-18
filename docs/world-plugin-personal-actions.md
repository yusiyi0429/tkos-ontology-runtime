# world 插件：本人门、创建、指派与生命周期操作

对应 #280。此适配层属于独立 world 应用入口，复用原 `ActionRequest`、`service.prepare_action`、`service.execute_action`、回执和事件投影；冻结的 world/0.3 Agent 面、登记、角色和业务守卫保持原语义。ADR-0017 的入口调整由 #279 的 ADR 统一记录，ADR-0016 的对话转述信任限制继续成立。

## 接口与边界

| 路径 | 用途 | 只读凭证 |
| --- | --- | --- |
| GET /v1/world-app/personal-actions | 有限支持清单、对象类型和原登记的角色/责任关系 | 可按当前 scope 权限查询 |
| POST /v1/world-app/personal-actions/prepare | 当前有权本人准备一项准确操作，没有业务提交 | 拒绝 |
| POST /v1/world-app/personal-actions/actions | 当前对话明确确认后提交该项 | 拒绝，含幂等重放 |
| POST /v1/world-app/personal-actions/verify | 同人/同公司找回准确原提交及独立读回 | 可按当前权限核对 |

当前有限集合为 26 个既有动作：17 个门及关注/本轮动作，创建、指派，开始、交付、确认完成、重开、取消，和登记、撤销委托（2026-11-06 起，A13）。详细动作、目标类型、`recorded_by` 与 `gate_roles` 从当前冻结登记投影到清单；清单不是当前有权或已获批准的证明。创建按既有主干责任和分区策略；指派只由上一级责任人办理且被指派者须已有所需角色；Task 计划由本人确认，Task 改动确认与治理点确认按原规则办理；Task/Mission 确认完成保留实际证据守卫，Activity 交付即关闭。登记、撤销委托同创建，不带目标：只有委托人本人（人）能办，Agent 不能；登记的受托方须是本公司启用的 Agent 主体；撤销只能撤本人登记且未撤销的。受托方、动作族、分区和到期时刻原样列在 `proposed`，本人确认的是这一整项。

本入口不接收凭证/身份权限管理、任意 action_type 或 `on_behalf_of`；受托 Agent 凭委托代记不经本入口，沿原 HTTP 面。Task 字段更新沿 #279 的具体修改入口，普通事实沿 #278 的记录入口。正常流程由 Agent 的应用工具办理，不要求成员回到终端。

## 准备与决定

准备参数为 `action_type`、准确 `target`（创建与委托为 null/省略）、原模型 `params` 与可选 `reason`。返回原 request 及其本人/公司绑定、before、proposed、impact、required_authority。目标仍须是当前准确修订及并发版本；准备不会悄悄升级旧版本。除原目标并发版本，针对已有目标还钉住其读投影摘要与关联事件数量，以免准备后状态、材料或相关记录变化被旧确认认可。

`PersonalRequest` 形状：`{interface_version,binding,command,baseline,digest}`，版本为 `tkos.world-app-personal/0.1`；无目标时 baseline 为 null。`PersonalSubmission` 为 `{request,confirmation}`，confirmation 复用 #279 的 `DialogueConfirmation`，仅接受 current_dialogue / confirm、匹配摘要、非空原话与带时区时刻。摘要用于准确关联，不能证明自然人作出决定。

执行只使用原 command 与原键，将报送确认信息附入原动作 reason 进入同一业务审计事务。在该事务内重新鉴权；新写入经过原动作权限、版本与守卫，再检查准备时目标投影/状态基线。退回、重开、取消沿现有 `tkos-gate` 要求在 content.text 说明理由，不增加普遍的改动理由政策。

## 原请求恢复

核验参数为 `{submission,receipt_id?}`。没有 receipt_id 时按当前同人、同公司及原键找回，并校验完整规范化请求哈希；提供不属于该准确操作的回执时明确拒绝。查到原回执不重新 prepare 或执行新动作。事件读回使用既有投影，核对 action_id、动作和实际 actor，再给出当前对象/业务状态。

current_objects 包含事件的业务主体和被写对象。复盘确认同时返回快照与公司/目标等主体，读取其 confirmed_review；快照投影自身仍为未经确认，不能替代业务主体上的复盘效力。

原事件仍可核验，但当前对象有后续变化时为 written_with_later_changes；撤回原事件时为 written_withdrawn。它们描述历史与当前的区别，不自动宣布后来的变化无效。未记录且基线已变时标明 stale_baseline，重新准备并取得新决定；提交已成功而读回失败为 committed_unverified。写入重放仍按当前完整权限检查，只读历史核验不赋予新的执行权。

后续业务知识按记录时刻判断：发生时间更早的晚到事实也可能是原动作之后才知道的信息；这个标记不自动宣布原决定失效。

## 入口组合与验证

本适配层随应用入口组合交付，集成须满足：

1. 在主应用 include `world_app_personal_routes.router`。
2. 将 `tkos_world_mcp.personal` 的 TOOLS、READS、POSTS 合入独立 `/app/mcp` 应用面；四个工具名为 world_app_list_personal_actions、world_app_prepare_personal_action、world_app_submit_personal_action、world_app_verify_personal_action。原 Agent 面不加这些工具（远程 `/mcp` 2026-11-18 19:22（UTC+8）起已下线）。
3. 连接能力按已接通有限动作更新，并同步只读入口分类：prepare/actions 为 REFUSED，verify 为 ALLOWED。
4. 按最终包版本构建/解压校验，并执行独立两轴审查及 CI。新技能目录为 `plugins/world/skills/world-personal`。

本地隔离 HTTP/数据库测试验证工程行为；合成确认、已合入或清单校验都不替代真实成员操作、真实证据、三人试点或部署验收。
