# world 插件：来源更正与迟到事实

对应 #288，基于 #282 的来源处理历史和 #281 的本人工作项。当前范围消费已经真实登记在 world 中的 `supersedes_event_id`、`corrected_by`、`withdrawn_by`；来源外部协议仍须独立验收。

## 影响读取和核对

`GET /v1/world-app/sources/imports/{import_id}/impact` 返回同本人、同公司的来源 event/version/hash、准确 field_key/组件位置、相关请求 digest/key、原回执和更正链的事实/录入时点。它复用原 Task 验证与质量检查，分别报告历史结果、当前依据、当前来源/版本关系及复核事项的最新状态。

`POST /v1/world-app/sources/imports/{import_id}/reconcile` 只接 `expected_version` 和 `change_digest`。指纹绑定实际变化链、来源和准确请求身份；变化后必须重读。它仅追加应用工作流历史，不创建 world 事件、修订、快照或正式撤回。

尚未执行的准确工作项变为 stale，原请求和原确认留作历史。已有回执的请求保留，若独立核验不足则明确为回执待核验。另建有字段位置、相关请求、实际更正引用和处理人的复核待办。重复同一核对请求返回原结果；新的当前状态另读 impact。

同一事实可能被两项已获准选择合法复用。关联严格限定当前 scope/person、实际 source event、source version/hash 和 field key，并逐个保留 request digest/key。一次核对停止这些尚未执行的准确请求并合并复核事项；已提交请求、已被用户替换的工作项及其他来源不被逆向覆盖。

复核工作项可经既有 `/work-items/{id}/request` 挂入新的 TaskRequest。新准备带新 key/digest/基线和真实当前来源，替换清除旧批准；本人对新请求作出具体决定后，仍在原事务重新鉴权和检查版本。旧回执不会成为对新来源的认可。

## 迟到与未知关系

沿用原 Task `source_precedes_current_field` 检查：迟到旧资料记录真实发生时间，不能覆盖已有较新依据的字段。组件合并和状态合成保留仍有效的属性、块、材料与引用。冲突形成具体 pending，不把处理时刻改写成事实时间，也不靠普通事实模拟正式门。

同源其他版本的实际事件、已持久化事件写入意图及准确请求均参与版本关系检查。旧源被更正或撤回，不足以证明某个新版本就是有效替代；没有可信关联的 v2 继续 pending。普通 record 和 Task 的实际 before_write 都阻止未知或已失效的受管理源；已提交原请求的读回/幂等重放保留历史。

未协定会议 v2、口头撤回或外方自行声称“已确认”均不产生可信 lineage。world/0.3 外部事实通过普通 `category=correction` 更正依据，不能由此模拟正式门撤回。需要登记来源说明时仍沿当前有权人的原记录路径及准确意图办理。本票没有新增外方 v2 自动恢复入口、平台权限或服务主体。

## 权限、持久化和接线

读取依当前同人同公司权限。核对 POST 拒只读凭证，复用当前 human binding/角色检查；来源读取权、资料转存许可、业务决定各自独立。核对已有合法历史不再复制原始材料；来源授权撤销后不会恢复采集或新业务写入。MCP 两工具只传 import_id/版本/指纹并沿 `world_app_sources_*` 前缀继承必要元数据日志投影，未知参数和原响应正文不进日志。

无需 0048。来源更正关系和复核关联追加在 0047 imports payload，工作项沿 0045 append。只保存关系、准确请求身份、必要处理原因和既有引用；事实及不可变回执仍由原 world 表持有。

新增路由为 `world_app_source_corrections_routes.router`，已挂入 main；MCP 定义为 `tkos_world_mcp.world_app_source_corrections` 的 TOOLS/READS/POSTS，已挂入应用 face，包含 `world_app_sources_impact` 和 `world_app_sources_reconcile`。连接查询单列 `source_corrections` 能力；0.7.0 接入包包含对应技能。GET impact 为当前合法读；POST reconcile 分类为 REFUSED。原 Agent face 保持冻结。

本票最小修改既有 Source：result 追加 `source_evidence_status`；版本检查纳入持久事件意图和已更正历史；普通 record/Task 实际事务阻止失效或未知版本。公开 `SourceIncrement`、选择同意与 Task/Record 请求 DTO 保持原契约。

测试使用独立 PostgreSQL、随机 scope 和合成事实，通过公共 HTTP 检查更正、关联请求、历史回执、新决定、跨 Agent、当前权限、中断窗口及迟到字段保留。工程测试不代替外方协议、真实会议、三人协作链、部署或生产连续性验收。
