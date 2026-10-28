# world 插件：获准来源到 Task

对应 #282。来源读取、转存到当前公司及业务字段决定分别办理。应用层记录同意依据和范围，不授予平台 ACL 或 world 角色，也不能仅凭引用或报送原话独立证明自然人批准。

## 先元数据，再必要增量

来源选择先准备并展示 source 定位/版本范围、目标 Task、当前公司及 current_scope_members 可见范围，read_evidence 和 transfer_evidence 分别引用实际依据。任一缺失都没有可提交选择。本人本轮明确同意后才保存选择，撤销以追加版本表示。

获准后，现有来源客户端在本地把材料转换成 `world-source-increment/0.1`。公开 DTO 只接单项必要 quote（最多2000字符）、拟改字段值（最多4000字符）、真实事实时间及引用，不接整份 handoff、原始聊天、完整纪要、令牌或未知字段。带凭据的下载链接应换成原系统 canonical 引用。原始材料仍留源，HTTP观测不记body；source前缀工具的MCP运行日志仅保留合格式定位、摘要指纹和项id，失败参数与原响应text/body同样不进入日志引用提取，返回给原调用者的协议响应保持原样。

同意记录中的依据是 reported_current_dialogue。来源平台读取仍由既有连接器和原 ACL 验证，Runtime 不从 world 凭证推导第三方权限、不保存个人凭证供后台借用。当前应用入口只收本人的人身份；Chat 和天枢的服务身份、白名单、只读实例不经这条入口提权。

## 归位和决定

增量用当前 Task repair_fields 中的准确 field_key 选择位置。未选目标、目标版本变化、字段/值不符、未知时点、建议/问题或分类不明都成为有原因和当前处理人的持久待办；不猜建 Task，也不因 source 中出现“确认”自动批准字段。

普通 fact 只有落在 current_state、blockers、materials 等原执行状态位置且当前记录权限成立，才沿现有事件/状态动作自动归位。定义、计划、标准、日期或依赖即使被来源标为 fact，仍只准备 `TaskRequest`，把准确原请求保存到 #281 工作项，等待本人逐项决定。原组件其他属性、引用和材料以及仍有效的状态由原 Task 合并/状态合成保留。空值不当作已核实无依赖或删除现有材料。

来源事件仍是未经正式确认的记录；状态更新不是生命周期完成。成功输出包含源、事实时间、来源回执、字段回执、实际 readback/business_state 和工作项；只有请求接收、来源事件或待办不算字段成功。当前结果接口还重新读 Task/质量报告，后续知识与原处理历史分开显示。

## 幂等和撤销

每个 source item/version 固定内容指纹和首次接收时刻。source_ready_at、事实 occurred_at、数据库 received/recorded 时刻分别保存，重试不改起算点。空增量只产生应用运行回执，不记“无新增”业务事件；读取失败/覆盖未知不能伪装成成功取得的空增量。

准确 event_command 在业务写入前持久保存；来源事件及其阶段回执在同一事务提交。Task 最终请求首次展示前加入选择版本/稳定key并重算准确digest，展示后不升级版本或换key。新 Task 写入在原事务 before_write 核当前人、选择版本、源事件/版本、原目标/状态基线、有效参数及依赖版本；普通 record 的实际 before_write 也核原命令和选择。

撤销阻止尚未执行的新写；已记录事实、原回执和合法历史核验保留。同一源项另有版本但更正/先后关系未明时，新项待核对，旧受管理待执行项停止；不自动覆盖历史或替别人永久冻结那条事件。更正规则由 #288 延续，不以另造一次普通事实代替更正。

提交后断线时从原 import/result 或工作项恢复真实结果。已提交但读回或处理回执同步不完整为 committed_unverified；核到原回执不能被当作对后来新内容的批准。

## 来源契约边界

Chat 依据固定提交 `8fa08b4b34dd4b9b9ac531a64d8479b4cd472468` 的 TaskRepairHandoff/Task质量接口：source/change/blocked三段。客户端适配只提必要DTO，旧 request/instruction 不执行；scope和准确Task/来源版本必须保留。已有来源事件须独立匹配实际内容、目标、事实时间和版本，才可复用。

天枢依据 `0e03017bcf9a97c2fc71320904d06c50bca497dc`：worldClient仍将 tk 写死只读，Task质量路由代理Chat。旧 meeting-card.v1 的整卡 confirmed、proxy 和 objectChanges 不作新业务批准。`meeting-v2-unnegotiated/sample-1` 只是本仓库固定测试样例，区分未知依赖与已核实无依赖；所有样例在应用中仍为 pending_contract_unverified，tk 另明确 source_instance_read_only。没有自行设定15分钟/48小时、启用写方或宣称跨服务联调。

## 接线

Source API router 为 `world_app_sources_routes.router`，MCP定义在 `tkos_world_mcp.world_app_sources`。POST prepare/select/revoke/import 都拒只读凭证；GET选择/处理历史/实时结果按当前同人同scope读取。source_logging 纯模块没有服务或数据库依赖；MCP共享DTO仅生成schema，不打开数据库连接。

0047只新增两张append-only私有应用表：source_selections与source_imports；它们记录来源同意、必要增量、准确请求和回执，业务事实仍在原world记录。Task组件/关系/state before_write 接 `assert_managed_task_source`，严格record helper接 `assert_managed_record_source`；unmanaged独立人工请求保持原规则。API/worker应用角色与迁移所有者分离，两表不授UPDATE/DELETE。

工程测试使用合成材料与隔离库；真实平台授权、抽取效果、三人协作链、部署和长期时效仍按 #291/#292 验收。
