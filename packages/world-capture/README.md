# world 本机来源增量库（#283）

变化触发、日终检查与私有 checkpoint 接线见 [RUNS.md](RUNS.md)。

零依赖 Node ESM 库，运行条件为 Node 22.15+（读 `.jsonl.zst` 用 `zlib` 的 zstd，22.15.0 起才有，`package.json` 的 `engines` 同此）。只在明确选中的本机位置发现、读取及提炼来源；不安装组件、不取得或保存凭据、不自动联网、不执行业务动作。安装、认证与后台运行分别由 #284/#285 接线，调度、覆盖回执与恢复编排由 #286 承接。

后续可选组件的[最小安装/认证提案](MANAGED-COMPONENT-PROPOSAL.md)单独列出所需用户决定，尚未实现 OS 密钥保存或安装。

解决的具体问题：旧采集器的 `codex_files` 只扫描当日和前一日的创建目录。这里遍历**明确选中根目录**内匹配的文件，不按会话创建日裁掉目录。每个文件保留 SHA-256 内容版本、完整读取偏移、字节数和修改时间，每个稳定条目保留已接收版本。读到的文件按流读完并比较条目版本；偏移是处理进度，不声称已实现只读文件尾部的优化。只有两类文件不打开：修改时间早于历史起点的（它的最后一行也早于起点），以及自上次完整读取后没变、也没有条目在等待的（见下节）。

## Codex 会话在磁盘上的形状、同一会话的认法与检查点

这一节是先于实现写定的数据形状。数字来自 2026-11-05 对本人这台 Mac 上 `~/.codex` 的只读核查：只数了文件、看了文件名的形状、每个文件的首行类型与会话 id、末行的时间戳，没有记录任何消息正文、标题或项目名。

**一个会话在磁盘上的四种样子**（共 768 个文件）：

| 位置 | 形式 | 个数 | 文件名 |
| --- | --- | --- | --- |
| `sessions/年/月/日/` | `.jsonl` | 14 | `rollout-<开始时间>-<uuid>.jsonl`，会话还在写或刚结束 |
| `sessions/年/月/日/` | `.jsonl.zst` | 220 | 同名加 `.zst`，闲置一段时间后原地压缩 |
| `archived_sessions/`（不分目录） | `.jsonl` | 70 | 同上；其中一个因重名多了后缀 `_<另一个 uuid>` |
| `archived_sessions/` | `.jsonl.zst` | 464 | 同上 |

`.jsonl.zst` 是整份文件的 zstd 流，解压后逐行与 `.jsonl` 是同样的 JSON 行：768 个文件的首行都是 `session_meta`。压缩没有改变修改时间，这是推断：768 个文件的修改时间无一早于它最后一行的时间戳，97% 与最后一行相差不到一小时。所以修改时间可以当作"这个文件里最晚的条目不会比它更晚"的上界，下面据此挑出不必打开的文件。

**同一个会话怎么认**：文件名里的第一个 uuid 与文件里 `session_meta.payload.id` 在 768/768 个文件上一致。解析器本来就用后者生成条目 id（`<会话 id>/user|assistant/<消息 id>`），所以以文件里的会话 id 为准。同一个会话 id 并不保证同一份内容：本机有 1 个会话同时有 `.jsonl.zst`（21 条）和带 `_<uuid>` 后缀的 `.jsonl`（88 条）两个文件，条目 id 一个也不重合。因此不能"一个会话只挑一个文件"，要把所有文件都读，按条目去重。

**检查点按什么记**，目标是文件被压缩或挪走以后，已送出的不重复送出，也不漏：

1. **送出过什么**：`entries[条目] = 版本`。条目 id 由格式和会话内的消息 id 生成，版本由角色、正文、报告时刻生成，都与路径、压缩与否无关。同一会话压缩或挪进归档前后读到的是同样的条目 id 和版本，已送出的直接跳过，只送新增的。同一轮里两个文件含同一条目（压缩的过渡期、手工拷贝）也只处理一次，还在等提炼的条目也只列一次。
2. **读过哪些文件**：`files[文件 id]`。文件 id 沿用"相对第一个根目录的路径"的摘要，已有检查点原样有效；其他根目录里的文件另带该根目录的摘要。每条记录原有 `content_version`（解压后内容的 SHA-256，所以 `.jsonl` 压成 `.jsonl.zst` 而内容没变时不变）、`bytes`（解压后）、`read_offset`、`modified_at`，新增三个可选字段：`disk_bytes`（磁盘上的字节数，压缩文件是压缩后的大小）、`logical`（文件名去掉 `.zst` 后的摘要，用来认出"同一个文件换了位置或压缩了"）、`settled`（读完后没有条目在等待提炼、时间或校验时才有）。旧检查点没有这三项，照常有效。
3. **文件消失时**：先看消失文件的 `logical`（旧检查点没有，就看 `content_version`）是否出现在这一轮**新出现**的文件里（已记录在检查点里的同名兄弟文件不算，否则它会掩盖另一个文件的真实丢失）。出现了就是被压缩或挪走：记录让位给新文件，不报缺口，库在 `coverage.moved_files` 里列出旧文件 id，宿主据此把等待提炼的条目换到新文件上。没有出现才报 `previous_file_missing`。`logical` 是文件名去掉 `.zst` 和 `.jsonl` 前的 `_<uuid>` 后的摘要：Codex 挪进归档时，目标名已被占用就在扩展名前加 `_<uuid>`（`rollout-<时间>-<会话>_<uuid>.jsonl`）。这条规律是只看文件名得出的：本机归档里 1 个这样的文件，旁边有同一时间、同一会话 id 的 `.jsonl.zst`，第二个 uuid 在别处都不出现，所以像是为避免重名随机加的；没有读它们的内容，也没有核对 Codex 源码，所以"只在重名时才加"是推断。修改时间早于历史起点的旧记录不再要求文件存在，因为那个文件里本来就没有要覆盖的条目。
4. **哪些文件不用打开**（计入 `coverage.skipped_files`，也不过授权门）：修改时间早于历史起点的；`settled` 为真且 `modified_at`、`disk_bytes` 都没变的。其余都读。`.zst` 按流解压，内存里只有几个 1 MiB 块；解压前先只看 frame 与 block 头确认文件在 frame 边界上结束，因为 Node 的 zstd 解压对被截断的文件不报错、只交出能解的前半（实测），不检查就会把半个文件当成一个短会话读成功。解不开或被截断的 `.zst` 报该文件的 `read_failed`，其余文件照常，不留"已读过"的记录，修好后下一次自然重读。

**读取范围**：`source.root` 之外可以再给 `extra_roots`（每项同样是 `prepareSourceLocation` 的结果），库把它们当作同一个来源的附加文件夹一起读。检查点的身份只认第一个根目录，所以附加文件夹有无变化都不会使已有进度失效；附加文件夹不存在不算位置不可用，它里面读过的文件按上一条算消失，而位置被改指仍按 `source_location_changed` 停止。宿主只在本人用默认位置、且这项选择的确认原话写明了该文件夹时才带附加文件夹，本人在"其他位置…"自选的文件夹（路径哪怕正好等于默认的 `sessions`）只读那一个。

## 首批格式与开放注册

| 格式 ID | 已实现的读取边界 | 明确限制 |
| --- | --- | --- |
| `codex-rollout-jsonl/1` | `session_meta`、三种用户消息表示及最终答复；沿用原解析的表示优先级、子 Agent 与日进展自身排除 | 工具输入/输出、思考、环境注入不交给提炼器 |
| `claude-session-jsonl/1` | `sessionId`、user/assistant `message.content`，每轮最后文本；排除 sidechain、meta、日进展自身，以及压缩上下文后自动写的续接摘要（以 `This session is being continued from a previous conversation` 开头的用户消息，ADR-0025 决定二），续接摘要不打断这一轮 | 工具块与思考不交给提炼器 |
| `pi-session-jsonl/1` | 首行 `type:"session"` 会话头；`type:"message"` 的 user/assistant `message.content`。会话是按 `parentId` 连起的树，每个请求取同一祖先链上文件里最后出现的有文字答复；排除日进展自身 | 工具调用、工具结果与思考不交给提炼器；条目 id 取 pi 的条目 id 与条目时间、不含会话 id，`/fork`、`/clone`、`pi --fork` 复制到新文件的历史保留原条目 id 与时间，与源文件是同一批条目，同一轮里只交一次 |
| `grok-updates-jsonl/1` | `updates.jsonl` 中 `params.update.sessionUpdate` 的消息块，以 `turn_completed` 收束；时间取该块的报告观测时点 | 未完成的流保留覆盖缺口；消息报告时刻不等于工作发生时刻 |
| `grok-history-jsonl/1` | `chat_history.jsonl` 的用户/答复结构 | 当前实测格式没有逐条时间，输出 `report_time_unknown`，不拿 summary、mtime 或运行时刻填事实时间 |

五种格式都排除显式调用 `world-source-extract` 技能的那一轮（用户请求与答复），Codex/Claude/pi 另排除日进展自身。Claude 技能加载只认 `Base directory for this skill: …/<技能目录>` 这一行，pi 的 `/skill:<名>` 只认它存下的 `<skill name="<名>"` 开头，正文只提到技能名的会话照常记录；这些会话是在报告其他会话，不是新工作。

这是格式约定，不是 Agent 产品名称白名单。`defaultRegistry()` 返回上述实现；`new AdapterRegistry().register({format,suffixes,parse})` 可注册其他格式，`capabilities()` 返回实际格式与文件后缀。注册器不要求产品名称。

`parse(rows)` 消费异步迭代器 `{value,line}`，返回 `{recognized,records,issues}`。必须读取完整输入；`records` 每项为 `{id,role,text,line,reported_at}`，role 为 `user`、`assistant` 或 `report`，时间为带时区字符串或 null。id 在同一来源内稳定且唯一；内容更正保持 id、改变版本。issues 只接受已知原因与行号，外部异常/额外正文不会进入覆盖回执。库在此边界一次校验未知适配结果。

首批字段根据已有 `collect_sessions.py` 及本机格式结构探测核实。探测只输出 keys/types/结构标签，没有把实际聊天拷入仓库。`tests/fixtures` 六份文件全部自行构造，不是用户会话。没有尝试恢复、修改或删除原 Grok 会话；也不声称支持任意 Grok 云端私有历史。

## 公共接口

`capture({source,device_id,authorize,observed_at,progress?,resolve?,registry?})` 返回可序列化的采集计划：`context`、`batches`、`pending`、`coverage`、`draft_progress`。

`source` 的字段：

| 字段 | 含义 |
| --- | --- |
| `source_id` | 与已批准来源选择一致的 ASCII 标识 |
| `format` | 已注册的具体格式 ID |
| `root` | 本设备已明确选中的绝对目录或文件；没有默认 home 扫描、路径通配或旧设备路径回退 |
| `canonical_root` | 来源选择时解析、展示并经本人确认后保存的 canonical 实际位置；必填，采集时不能自动重算来替换原绑定 |
| `extra_roots` | 可选。随 `root` 一起读的附加文件夹，每项同样是 `prepareSourceLocation` 的结果（例如 Codex 的 `archived_sessions`）；允许不存在，不参与检查点身份。本人自选的位置不带 |
| `device_id` | 此位置已获准的设备；必须等于本次运行的 device_id |
| `binding` | `{scope_id,principal_id}`，当前本人和公司 |
| `selection_id`,`selection_version` | #282 当前来源选择及版本 |
| `history.from` | 本人实际选择的历史起点，带时区；库不自行推算七个工作日 |
| `history.to` | 历史窗口终点（不包含该时点），或明确的 null 表示获准的持续增量；不能省略并推定授权 |

`prepareSourceLocation(root)` 仅准备 `{root,canonical_root}` 定位元数据，不表示已授权；接入层在来源选择时展示两者，确认后保存这份配置。缺少绑定时 capture 拒绝，不因“继续”、无 progress 或进度丢失而替用户重新批准当前别名指向。更换实际位置需重新选择，不得在重试/监听回调里调用 helper 悄悄改写绑定。

只读取被选 canonical 实际位置内的普通文件；读取前核对 root 当前实际位置仍与原绑定相同，并校验候选 realpath 仍在其内。正常 `/var` 等别名可在选择时解析并保留；额外子目录链接继续跳过，祖先别名改指返回 `source_location_changed` 并停止，不读取新位置正文。路径应表达真实读取范围：选中一个包含多个项目的 provider 日志根，就不是按某个项目工作目录过滤。上层不得用项目名掩盖更大的读取范围。新设备必须重新识别并选择自己的实际位置；复制旧 progress 会因设备、实际位置、公司、本人、选择版本或历史边界不符而停止。

`authorize(context)` 是宿主提供的**当前授权检查**，只在明确允许时返回 `true`。context 包含上述本人/公司/设备/来源/选择版本/历史范围，以及 `stage: read|transfer`。需要同时核对现行来源读取或传递依据与当前角色；库不独立证明平台 ACL，也不新建身份或扩权。读取文件/流块、调用本地提炼器之前以及每批传递之前都要过这道门，但门不是每次都发一次远程请求：库把 `authorize` 的**肯定答复**当作 `LEASE_MS`（30 秒）的租约，从这次核对**开始**时算起（慢的核对不会因此多信一会儿），同一阶段（`read` / `transfer`）、同一选择内复用，租约一到下一道门重新核对。所以一轮的核对次数只取决于它花了多久，不取决于文件、块、条目有多少（原先每个文件、每块、每条未定论的条目都核对一次，30 个文件、每个 200 条、全部待整理，一轮就是 6061 次，每次在生产里是两个 HTTPS 请求）。撤销之后，最晚 30 秒内不再有新的读取块、新的交给提炼的条目、新的送出批次开始；已经在做的那一个 1 MiB 块或一次最长 15 秒的 HTTPS 请求会做完。拒绝和核查不可用不进租约，立即停止。宿主若自己已把答复限在租约以内，在函数上声明 `authorize.max_age_ms`（不超过 `LEASE_MS`），库就原样使用、不再套第二层（两层会让一个答复活到两倍时间）；"停止采集"这类本地即时开关应放在这样的函数里，不被租约延后。`leased(authorize, { ttl_ms })` 导出给宿主和测试，`ttl_ms: 0` 是每道门都核对。接收端仍须在实际业务事务前独立核验当前合法权限：world 在接收批次时核对选择仍有效，已撤销的选择当场拒绝（读自服务端 `receive_increment` 的 `assert_selection_current`，没有为此单独跑数据库用例）。

`observed_at` / `coverage.checked_at` 是这次扫描实际观察的带时区时刻；候选报告比它更晚时保留时间缺口。批次 `source_ready_at` 取所含报告的最后实际报告时刻，表示该批必要增量的实际就绪日期；它不等于扫描时刻，也不替代工作事实的 `occurred_at`。因此现在补传已结束的旧区间仍按原资料日期核对。计划交付前应由宿主持久保存，重试使用原计划及原 source_ready_at，不重置等待与处理计时。

`resolve(entry)` 只在本机收到 `{role,text,reported_at,locator}`。原始 text 不自动进入计划或进度；进入 body 的文字仅为回调明确提供的必要结论/片段，语义最小化由本地提炼器保证。回调返回：

- `null`：已检查，未发现业务增量；只记录运行/覆盖信息。
- 有限 SourceItem 内容：`classification,target_ref?,field_key?,value?,quote?,occurred_at?,links?,source_event_ref?,constraint?`。
- 导出的 `extractionPending`：等待原来源 Agent 在线提炼。不产生条目，也不记该条目版本的进度（下次扫描再交给 resolve）。coverage 记 `extraction_pending` 缺口，处理人是本人，pending 记同名原因并带 `item_version` 与 `file_id`（运行回执只投影 `item_version`）。宿主接线见 `packages/world-capture-host/EXTRACTION.md`（组件已下线，代码已删，看提交 `646aec6` 里的版本）。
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

receive 抛错、响应丢失或未给明确持久回执时，返回 `status: unknown, progress: null`。保留原计划，核对原接收回执或原样重放；不另造 item/key/version。撤销后，下一批送出前的那道门在租约到期（最晚 30 秒）后停止，world 在接收时也独立拒绝已撤销的选择。已接收的部分是历史事实，部分成功不推进整批 progress。

只有 deliver 所有批次都获得明确持久接收回执，才返回可保存的 `progress`；此处 accepted 只表示接收完成，不表示业务变更完成。`draft_progress` 永远不能提前替代已接收进度。无需传递业务内容时 batches 为空，宿主仅保存运行/覆盖回执，不新造空业务事件。

coverage 的状态分别为 `ready`、`partial`、`unavailable`、`permission_denied`、`unsupported`、`unknown`。无新内容和已检查但无业务增量有不同 code。解析失败、未完成流、无法定位、无时间、未来报告、曾覆盖文件消失（被压缩或挪走而仍读得到的不算）各有具体原因；`coverage` 另带 `skipped_files`（没有打开的文件数）和 `moved_files`（被压缩或挪走的旧文件 id），都不进运行回执；缺口附 `current_person` 或 `component_maintainer` 的处理职责，不能改成“没有工作”。待处理项保留必要定位、原因与当前处理人；已取得的必要增量交 #282 后生成持久待处理/准确请求，覆盖失败交 #286 运行记录。原聊天和未同步草稿仍留本机/原来源。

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
