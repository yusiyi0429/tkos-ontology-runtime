# world 本机来源增量库（#283）

变化触发、日终检查与私有 checkpoint 接线见 [RUNS.md](RUNS.md)。

零依赖 Node ESM 库，运行条件为 Node 22+。只在明确选中的本机位置发现、读取及提炼来源；不安装组件、不取得或保存凭据、不自动联网、不执行业务动作。安装、认证与后台运行分别由 #284/#285 接线，调度、覆盖回执与恢复编排由 #286 承接。

后续可选组件的[最小安装/认证提案](MANAGED-COMPONENT-PROPOSAL.md)单独列出所需用户决定，尚未实现 OS 密钥保存或安装。

解决的具体问题：旧采集器的 `codex_files` 只扫描当日和前一日的创建目录。这里遍历**明确选中根目录**内匹配的文件，既不按会话创建日裁掉目录，也不因 mtime 较旧跳过未处理内容。每个文件保留 SHA-256 内容版本、完整读取偏移、字节数和修改时间，每个稳定条目保留已接收版本。当前实现按流读取全部所选文件并比较条目版本；偏移是处理进度，不声称已实现只读文件尾部的优化。

## 首批格式与开放注册

| 格式 ID | 已实现的读取边界 | 明确限制 |
| --- | --- | --- |
| `codex-rollout-jsonl/1` | `session_meta`、三种用户消息表示及最终答复；沿用原解析的表示优先级、子 Agent 与日进展自身排除 | 工具输入/输出、思考、环境注入不交给提炼器 |
| `claude-session-jsonl/1` | `sessionId`、user/assistant `message.content`，每轮最后文本；排除 sidechain、meta 与日进展自身 | 工具块与思考不交给提炼器 |
| `grok-updates-jsonl/1` | `updates.jsonl` 中 `params.update.sessionUpdate` 的消息块，以 `turn_completed` 收束；时间取该块的报告观测时点 | 未完成的流保留覆盖缺口；消息报告时刻不等于工作发生时刻 |
| `grok-history-jsonl/1` | `chat_history.jsonl` 的用户/答复结构 | 当前实测格式没有逐条时间，输出 `report_time_unknown`，不拿 summary、mtime 或运行时刻填事实时间 |

四种格式都排除显式调用 `world-source-extract` 技能的那一轮（用户请求与答复），Codex/Claude 另排除日进展自身。Claude 技能加载只认 `Base directory for this skill: …/<技能目录>` 这一行，正文只提到技能名的会话照常记录；这些会话是在报告其他会话，不是新工作。

这是格式约定，不是 Agent 产品名称白名单。`defaultRegistry()` 返回上述实现；`new AdapterRegistry().register({format,suffixes,parse})` 可注册其他格式，`capabilities()` 返回实际格式与文件后缀。注册器不要求产品名称。

`parse(rows)` 消费异步迭代器 `{value,line}`，返回 `{recognized,records,issues}`。必须读取完整输入；`records` 每项为 `{id,role,text,line,reported_at}`，role 为 `user`、`assistant` 或 `report`，时间为带时区字符串或 null。id 在同一来源内稳定且唯一；内容更正保持 id、改变版本。issues 只接受已知原因与行号，外部异常/额外正文不会进入覆盖回执。库在此边界一次校验未知适配结果。

首批字段根据已有 `collect_sessions.py` 及本机格式结构探测核实。探测只输出 keys/types/结构标签，没有把实际聊天拷入仓库。`tests/fixtures` 四份文件全部自行构造，不是用户会话。没有尝试恢复、修改或删除原 Grok 会话；也不声称支持任意 Grok 云端私有历史。

## 公共接口

`capture({source,device_id,authorize,observed_at,progress?,resolve?,registry?})` 返回可序列化的采集计划：`context`、`batches`、`pending`、`coverage`、`draft_progress`。

`source` 的字段：

| 字段 | 含义 |
| --- | --- |
| `source_id` | 与已批准来源选择一致的 ASCII 标识 |
| `format` | 已注册的具体格式 ID |
| `root` | 本设备已明确选中的绝对目录或文件；没有默认 home 扫描、路径通配或旧设备路径回退 |
| `canonical_root` | 来源选择时解析、展示并经本人确认后保存的 canonical 实际位置；必填，采集时不能自动重算来替换原绑定 |
| `device_id` | 此位置已获准的设备；必须等于本次运行的 device_id |
| `binding` | `{scope_id,principal_id}`，当前本人和公司 |
| `selection_id`,`selection_version` | #282 当前来源选择及版本 |
| `history.from` | 本人实际选择的历史起点，带时区；库不自行推算七个工作日 |
| `history.to` | 历史窗口终点（不包含该时点），或明确的 null 表示获准的持续增量；不能省略并推定授权 |

`prepareSourceLocation(root)` 仅准备 `{root,canonical_root}` 定位元数据，不表示已授权；接入层在来源选择时展示两者，确认后保存这份配置。缺少绑定时 capture 拒绝，不因“继续”、无 progress 或进度丢失而替用户重新批准当前别名指向。更换实际位置需重新选择，不得在重试/监听回调里调用 helper 悄悄改写绑定。

只读取被选 canonical 实际位置内的普通文件；读取前核对 root 当前实际位置仍与原绑定相同，并校验候选 realpath 仍在其内。正常 `/var` 等别名可在选择时解析并保留；额外子目录链接继续跳过，祖先别名改指返回 `source_location_changed` 并停止，不读取新位置正文。路径应表达真实读取范围：选中一个包含多个项目的 provider 日志根，就不是按某个项目工作目录过滤。上层不得用项目名掩盖更大的读取范围。新设备必须重新识别并选择自己的实际位置；复制旧 progress 会因设备、实际位置、公司、本人、选择版本或历史边界不符而停止。

`authorize(context)` 是宿主提供的**当前授权检查**，只在明确允许时返回 `true`。context 包含上述本人/公司/设备/来源/选择版本/历史范围，以及 `stage: read|transfer`。需要同时核对现行来源读取或传递依据与当前角色；库不独立证明平台 ACL，也不新建身份或扩权。读取文件/流块、调用本地提炼器之前以及每批传递之前重新检查。拒绝或授权核查不可用均停止；接收端仍须在实际业务事务前独立核验当前合法权限。

`observed_at` / `coverage.checked_at` 是这次扫描实际观察的带时区时刻；候选报告比它更晚时保留时间缺口。批次 `source_ready_at` 取所含报告的最后实际报告时刻，表示该批必要增量的实际就绪日期；它不等于扫描时刻，也不替代工作事实的 `occurred_at`。因此现在补传已结束的旧区间仍按原资料日期核对。计划交付前应由宿主持久保存，重试使用原计划及原 source_ready_at，不重置等待与处理计时。

`resolve(entry)` 只在本机收到 `{role,text,reported_at,locator}`。原始 text 不自动进入计划或进度；进入 body 的文字仅为回调明确提供的必要结论/片段，语义最小化由本地提炼器保证。回调返回：

- `null`：已检查，未发现业务增量；只记录运行/覆盖信息。
- 有限 SourceItem 内容：`classification,target_ref?,field_key?,value?,quote?,occurred_at?,links?,source_event_ref?,constraint?`。
- 导出的 `extractionPending`：等待原来源 Agent 在线提炼。不产生条目，也不记该条目版本的进度（下次扫描再交给 resolve）。coverage 记 `extraction_pending` 缺口，处理人是本人，pending 记同名原因并带 `item_version` 与 `file_id`（运行回执只投影 `item_version`）。宿主接线见 `packages/world-capture-host/EXTRACTION.md`。
- 未提供 resolve：输出 `classification: unknown` 的待处理项，不猜目标、内容位置或事实时点。注意这会把该版本记为已接收，之后同一版本不能再送出不同的提炼内容；等待后续提炼时应改用 `extractionPending`。

`quote` 最长 2000 字符，`value` 为最长 4000 字符文本或不超过 50 个有界字符串，links 不超过 20。需要的是提炼结论及必要依据，不是截短整份聊天。整包 transcript、动作请求、confirmation、批准字段及其他未知字段拒绝；带凭据的链接或常见凭据形状拒绝。提炼异常只返回固定原因，不返回错误原文。同一校验以 `itemBody` 导出，宿主在接收外部提炼结果时复用。

`reported_at` 是有人/Agent 说出该报告的时刻。`occurred_at` 必须是该结论的真实事实时点，不能自动使用 mtime、来源创建时间、扫描时间或报告时间。若只知道“Agent 在某时报告了某事”，可以明确提炼为这一**未经独立核验的报告事实**，内容和依据必须保留报告性质；它不证明所述工作在该时发生或正式完成。来源说“确认”从不成为当前本人对业务变更的批准。

## 接到 #282 的唯一传递契约

`batches[]` 每项为 `{selection_id,selection_version,increment}`。接线时 selection_id 进入路径，其余两字段作为 HTTP body：

#282 的 `SourceDescriptor.adapter` 使用 `work-increment/0.1`；本机格式 ID 仅用于选择本库解析器，不冒充服务端 adapter 枚举。

`POST /v1/world-app/sources/{selection_id}/imports`

increment 严格为 `world-source-increment/0.1`：`source_id,origin_scope_id,snapshot_version,batch_id,source_ready_at,items`，每批最多 50 项。每个 item 自动补稳定的 `item_id,item_version,locator`；其余只包含上面有界的内容字段。原始日志、工具参数、凭据、完整提示与本机路径不进入 body。

条目身份来自格式与 provider 稳定 id；版本来自该条目的角色、报告文本与报告时点。引用使用 `local-capture:source_id/entry-id@version`，不因副本、文件名或设备本机路径变化重造同一原事实。条目正文相同版本必须保持提炼内容/映射一致；更正与重新决定走来源/工作项的既有处理，不借重跑改写原版本。

`deliver(plan,{authorize,receive})` 不自行创建网络连接。receive 是宿主接收适配器，收到**严格且已重核授权的原批次**；只有获得同一原条目/版本在应用中的持久接收回执，才返回 `{accepted:true}`。HTTP 成功、业务已完成、正式确认分别判断，不能相互替代。#282 的 pending、task_prepared、completed 等真实业务结果及后续核验仍由其接口提供。

receive 抛错、响应丢失或未给明确持久回执时，返回 `status: unknown, progress: null`。保留原计划，核对原接收回执或原样重放；不另造 item/key/version。撤销发生在两批之间立即停止。已接收的部分是历史事实，部分成功不推进整批 progress。

只有 deliver 所有批次都获得明确持久接收回执，才返回可保存的 `progress`；此处 accepted 只表示接收完成，不表示业务变更完成。`draft_progress` 永远不能提前替代已接收进度。无需传递业务内容时 batches 为空，宿主仅保存运行/覆盖回执，不新造空业务事件。

coverage 的状态分别为 `ready`、`partial`、`unavailable`、`permission_denied`、`unsupported`、`unknown`。无新内容和已检查但无业务增量有不同 code。解析失败、未完成流、无法定位、无时间、未来报告、曾覆盖文件消失各有具体原因；缺口附 `current_person` 或 `component_maintainer` 的处理职责，不能改成“没有工作”。待处理项保留必要定位、原因与当前处理人；已取得的必要增量交 #282 后生成持久待处理/准确请求，覆盖失败交 #286 运行记录。原聊天和未同步草稿仍留本机/原来源。

## 验证与接线清单

运行 `npm --prefix packages/world-capture test`。测试在临时目录使用四份合成格式，通过公开 capture/deliver/registry 接口验证旧会话、跨日、追加/复制去重、时间/语义缺失、撤销/换设备、格式失败与原文隔离，并用隔离 127.0.0.1 HTTP 接收端制造提交后断响应、重放和分批撤销窗口。没有读取真实个人材料、调用外网或写 world。

此票不改 Runtime 路由、MCP、迁移、插件 manifest 或已有共享测试。已补 CI 接线及真实 Source seam：

1. `.github/workflows/ci.yml` 新增独立 Node 22 job 实际运行本目录命令；DB job 同时准备 Node 22，使新跨语言测试纳入既有 owner 检查。setup-node 使用经官方 tag/action.yml 核实的固定 SHA。
2. #284/#285 提供真实设备位置选择、current authorize、受管 Node 运行环境；若需要新凭据保存，先有具体批准方案。
3. #282 接收适配器消费唯一 imports DTO，按原回执反馈持久接收；后续业务核验不由本库伪造。
4. #286 持久保存原计划/接收进度及覆盖记录，安排触发、失败恢复与无增量运行回执。

`tests/test_world_capture_sources_db.py` 另用 Node 公共 capture/deliver、合成旧日期日志、真实本机 uvicorn/FastAPI 和隔离 PostgreSQL 验证完整 Source 链路。owner 仅播种，业务 API 用 app role；断响应注入仅发生在真实路由已提交之后，不替换业务函数。新 Node 进程原计划重放复用同一 import/source/Task 回执；独立 GET 核验 Task state、`formal_business_approval=false`、生命周期仍为进行中、来源事件只有一条，再 ack progress。另验证真实 pending 接收不冒充业务完成，以及撤回 Source 选择后不再发上传。

本机合成文件、HTTP/隔离数据库测试不等于真实安装、Windows 实机、后台进程存活、真实 OAuth 或三人工作链验收；大型真实来源的性能也尚未测量。CI 配置需根推送后实际运行，不能以本地通过冒充 CI 通过。

真实 Source seam 已校准到 #282 正式合入的 main `80bc56a9a3f60f74b0cc0737e2fbb671b470b56b`。审查回归另覆盖非法引用/进度字典、JSON 持久往返、Claude 无效消息内容及授权前后祖先别名改指；保留上述实际安装、平台与真实工作链的验收边界。
