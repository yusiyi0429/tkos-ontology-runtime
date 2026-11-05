# 变化触发与日终检查

`orchestration.mjs` 的 `runSource` 用公开 capture/deliver 处理一次来源变化、日终检查或人工重试。`watchSource` 只监视本人选定的 `canonical_root`（以及随它一起读的 `extra_roots`），检查当前授权（租约内的肯定答复可复用，见 README）及实际位置，串行处理变化；一串文件事件算一次变化：文件安静 `SETTLE_MS`（2 秒）后才开始一轮，且离上一轮**结束**至少 `GAP_MS`（10 秒），上一轮用得更久就等它的两倍（轮次最多占三分之一的时间），所以正在被写的 Codex 会话不会让组件一轮接一轮地重读它越来越大的文件；来源改指、撤销或原生监听失败交具体处理职责。平台组件负责安装、登录、启动/停止和日终钟点，这些接口不会自行安装后台任务。

托管组件用 `checkpoint.mjs` 的 `runStoredSource`，传入同一 source、device_id、authorize、resolve、observed_at，以及 `trigger`、稳定的单次 `request_key` 和组件私有 `state_path`。`receive` 沿既有 Source imports 提交并独立读回，返回 `{accepted:true, import_ids:[...]}`；`report(selection_id, body)` 调运行回执接口并返回原 `{run:...}`。凭证只属于宿主连接器，不进入参数中的 source、增量或状态文件。

状态路径放在组件私有用户目录、所选原始材料之外。文件采用原子替换及 POSIX 0600，保存当前本人/公司/设备/来源选择的指纹、原必要增量计划、原报告与已接收进度；成功后清除待传递正文，只留处理指纹。Windows 用户目录 ACL 由平台包管理并另行实机验证。旧文件属于另一选择时拒绝复用。

写来源前先保存原计划；进程在 Source 提交后退出时，新进程沿原 item/version/key 重放并核对接收端持久回执。运行报告在发送前保存，响应丢失只重放原报告。原报告确认后再推进 checkpoint；原报告显示那次没有送完（例如登录在中途到期）时，同一次运行先按原计划重送，再扫描当前所选来源补齐新增。部分接收和未明确确认都不会提前推进整批进度。

日终用已确认进度检查当前材料，并由 Runtime 在保存日终运行回执的同一事务里查询实际未处理 imports、原因、处理人和工作项。待本人、已收到和业务读回成功分别保留；日终不重新全量写经营事实。无增量只写运行元数据，解析失败、来源不可用和未知覆盖保留各自状态。发生于先前时刻的事实不因补传改变 occurred_at。

待处理查询同时核对最新工作项、原准确请求与真实业务回执及已保存读回。来源 import 的历史 `task_prepared` 不要求已完成的本人操作重新决定；拒绝、基线过时、请求已替换与提交后待核验各给不同下一步。来源复核还核新请求是否对应原 Task、准确字段与仍有效的更正依据，并读回当前字段值及来源引用；完成另一 Task、其他字段或无关依据的请求仍保留具体未验证原因。来源后续更正及其独立复核仍显示，不因原操作完成而隐藏，也不由检查自动回滚。

## 本人运行回执

- `POST /v1/world-app/sources/{selection_id}/runs` / `world_app_sources_report_run`：当前本人及 source 版本下的有限覆盖观察。原报告按原 request_key 原样重放；同键变更拒绝。没有业务写入。
- `GET /v1/world-app/sources/{selection_id}/runs` / `world_app_sources_runs`：来源回执、最后完整观察和当前实际待处理项。只读凭证可查询历史，跨本人/scope 隔离；撤销后保留历史，停止新报告和新来源写入。

`observed_at` 是实际覆盖的原观察截止，`started_at` / `finished_at` 是运行时点；重放旧计划不刷新观察截止。`last_complete_check_at` 取原 observed_at，不把重试时间或业务收到当新事实。旧回执仅证明当时，查询明确不能推断电脑离线期间或当前来源已经覆盖。

0048 只新增私有 append-only `gov_world_app_source_runs`，沿现有凭证/角色与强制 RLS，不新增身份、权限或业务回执引擎。自动化验证使用合成本机资料、实际文件监听、公开 Node 入口及隔离 HTTP/应用角色 PostgreSQL，覆盖提交后进程退出、原报告断响应、空运行、解析失败、源撤销、只读与跨本人隔离；不代表真实系统安装、后台存活、Windows 实机或真实三人链已验收。
