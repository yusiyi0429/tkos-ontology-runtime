# 来源覆盖与原请求阶段

对应 #290。本人通过同一应用连接查询覆盖、恢复和各阶段耗时，跨 Agent 复用同一 scope/person 的持久证据。查询不写工作流或经营事实；普通进展没有新增确认门。

`GET /v1/world-app/source-observations` / `world_app_sources_observability` 分页列本人已保存来源。复用 #286 的当前真实待处理及更正复核，显示最后观察、最后完整检查、待本人事项和恢复职责。没有观察就是 unknown；旧回执和电脑离线不能证明当前来源仍覆盖。来源处理或同步完成不等于 Task 正式完成。

`GET /v1/world-app/source-observations/imports` / `world_app_sources_timing` 按 selection_id/import_id 分页读取原请求阶段、试点目标和当前字段/依据状态。计数只描述返回页，不能当全公司成功率；翻页游标绑定本人、公司及筛选。

| 时点 | 原证据 |
| --- | --- |
| source_ready | 原 Source payload.source_ready_at；来源版本/报告的实际就绪时间，声明为 reported provider basis |
| received | 首次接收的 received_at；旧数据只能给 first_persisted_import |
| candidate_ready | 准确原请求或有原因、职责与持久工作项的候选；新记录用实际 candidate_ready_at，旧记录用首次持久候选并标明依据 |
| human_confirmation | 准确原请求的首次已保存 confirmation.confirmed_at；reported_current_dialogue，不是独立自然人签名 |
| submission_started | 原请求首次实际提交开始，重试不重置 |
| submitted | 当前合法读取的核心业务回执 recorded_at，不把应用收到当业务提交 |
| independent_readback | 原请求匹配核心请求 hash/回执的首次成功字段读回；新结果保存 readback_checked_at，旧数据只取原请求首次成功历史并标明 first_persisted_verification |

Direct App Task submit 与 work-item submit 都会保存必要的执行关联；保存前后均在当前本人权限下工作，核心 hash/key/reason 不加入计时字段。Source 普通事实沿原路径把实际读回结果保存在其追加历史。没有证据的旧时点明确 unknown，今天 GET 的当前核验不补造过去读回。

Source 0047 与 work-item 0045/0046 追加历史保留原请求身份、确认关联和必要阶段元数据；没有新经营事实或通用遥测表。0055 仅为 #289 Worker 增加受现行 lease/watch/本人权限限制的执行证明投影，沿同一个 unresolved 核对 Direct 提交；只返回匹配原 key/digest/核心 hash/receipt 的成功读回元数据，不提供确认正文或扩大来源根。不同应用信封不冒挂原请求，仍由原治理路径判断业务动作。阶段元数据保存失败也不能把已提交动作改报为业务提交失败。

来源就绪到接收包含发现、提炼、排队、离线和传递，不能从这个总间隔猜某一方的延迟。本机组件等原来源 Agent 提炼时，运行回执记 `coverage_incomplete`、issue `extraction_pending` 与同名 pending 原因（处理人 current_person），不报无工作或已完成，也不另建服务端字段或迁移。回执中的这类 pending 带 `item_version`。`durations.awaiting_local_extraction` 只取同一条目版本、observed_at 不晚于送出运行 started_at 的回执，从最早一次算到该运行开始，basis 为 recorded_endpoints；有送出运行但没有这类回执时为 `no_extraction_wait_reported`，没有送出运行或属于工作项时为 unknown。它只是下界：首次观察之前的发现延迟不计入；回执 pending 列表可以只列一部分（至少一项，条数照实报；本机采集插件只列最早的 20 项），没被列出的条目不计入，排进列表之前的等待也不计入。source_ready 仍取原报告时点，不因等待提炼而重置。来源就绪前等待缺少开始证据时未知；已有 run.started_at/finished_at 只声明为该完整运行的 reported interval。服务接收到候选、本人决定、提交和独立读回另列。负序或未来时点不制造零耗时，测量显示 unmeasured。

五分钟目标取首次真实归位结果，或已有具体原因/处理人/工作项的待处理。重要字段的准确待本人请求是 blocked，不算自动字段写回成功。仅 received、processing、空原因或无职责的待办不能关闭目标。一分钟目标从原请求首次已保存的本人确认，到实际独立读回或明确受阻；若后来成功超过目标，仍报告 overdue/outcome=success。成功、受阻、超时、未测和不适用分别计数，不用受阻填充成功率。这些只属于原三人试点目标，不是生产 SLA。

`reported_fact_at` 保留原事实时点，`sync_observed_through` 保留运行截止。当前字段只有在原请求真实读回仍匹配、来源仍有效时才引用其准确原事实时点；组件/状态块的其他引用时点单列，不把某属性借旁边更新冒充新鲜。历史成功与当前更正、后续变化、待治理确认分开。

两个 MCP 工具均为只读，沿 world_app_sources_ 前缀保留既有日志隐私投影；原响应留给调用者，日志不提取材料正文或其引用。main、应用 face、只读工具列表及 source_observability capability 同步接通。0.10.0 包提供 world-source-status 技能，成员无需查看日志或终端。

自动化使用合成事实和隔离 HTTP/应用角色 PostgreSQL，涵盖直接与工作项提交、真实提交后断 HTTP 响应、跨 Agent 找回、首次时间保留、超时、无原因待办、仅核心提交、只读及跨 person/scope、当前来源更正。真实安装、后台存活、业务复用与五工作日试点仍未由工程测试证明。
