# 来源提炼：原来源 Agent 在线提炼（#284 / #285）

本人决定（2026-10-29）：提炼由**原来源 Agent 在线**完成。原文留在原 Agent 的本机来源，只交有限结构化结果；不新增模型凭据和费用；Agent 全部关闭时停在“待提炼”并显示覆盖缺口；不采用独立提炼服务。

## 没有提炼器时继续发现

宿主没有注入 `connection.resolve` 时，向库传一个只做查表的 resolve：已有本条目版本的 Agent 结果就返回该结果，否则返回库导出的 `extractionPending`。库对 `extractionPending`：

- 不产生批次条目，也**不**把该条目版本写入 `entries` 进度。版本保持未占用，下次扫描会再交给 resolve。文件读取进度照常前进。
- coverage 记 issue `extraction_pending`，处理人 `current_person`（需要本人打开对应 Agent），pending 记同名原因。

库原有“未提供 resolve 时输出 `classification: unknown`”的路径会把版本记为已接收；Runtime 对同一 item 版本的不同内容返回 `IDEMPOTENCY_CONFLICT`，后续真实提炼就送不出去。所以宿主从不走这条路径，也不发占位。

本机待提炼队列 `extraction-<selection_id>.json`（组件私有目录，0600 原子替换）只存 `item_id`、`item_version`、`locator`、`reported_at`、`first_observed_at` 和来源格式，**不存原文**。Agent 交回的有限 SourceItem 也存在这里，等待送出。原文只在 Agent 请求时由 `capture` 按定位从所选原文件重读，经通道回给 Agent，不写入计划、进度、队列、日志或 IPC。

队列按文件更新：只有本次读到末尾、没有缺口的文件才用新结果替换它的待提炼条目；`incomplete_tail`、解析或读取失败、Grok `incomplete_turn` 等被跳过的文件保留原条目和原 `first_observed_at`，已从所选位置消失的文件（`previous_file_missing`）才移除。被压缩成 `.jsonl.zst` 或挪进归档而仍读得到的文件（库的 `moved_files`）不算消失：它的待提炼条目带着原身份和等待时间换到新文件上。授权未知、位置不可用等提前停止的运行不改队列。被跳过文件的原文暂时读不到，`/v1/pending` 用 `waiting_for_source` 如实计数；Grok 在同一会话内提炼时，本轮未结束前同一 `updates.jsonl` 的条目都属于这种情况。窗口的待提炼数不含已交回、等待送出的条目。

运行回执沿用现有 report_run：`coverage_status: partial`、`coverage_code: coverage_incomplete`、`delivery_status: accepted_with_gaps`，issues/pending 写 `extraction_pending`。`last_complete_check_at` 只认 ready + accepted，因此待提炼期间不会前进，不会报成“无工作”或“已完成”。窗口显示待提炼数量、最早等待时点和已交回待送出数，不显示原文。只剩提炼缺口时，日终检查当天记一次即可，不每分钟重跑。

## 本机通道

宿主启用采集时打开一个**只监听 127.0.0.1、端口随机**的 HTTP 接口，每次启动生成 32 字节随机密钥：

- `agent-channel.json`：`base_url`、`header_file`、`source_format`；
- `agent-channel.header`：`Authorization: Bearer <密钥>`。

两者都在组件私有目录（POSIX 目录 0700、文件 0600；Windows 沿用 `private-directory.mjs` 收敛到当前用户与 SYSTEM 的 ACL）。停止采集、授权撤销或运行异常而停用时关闭接口并删除；进程崩溃来不及删除时，下次打开组件先清理残留文件。Agent 用已有的 shell 调 `curl -H @<header_file>`（macOS 自带 curl，Windows 10 1803+ 自带 `curl.exe`），密钥不进命令行参数。普通成员不需要 Node 或 Python。

| 接口 | 作用 |
| --- | --- |
| `GET /v1/pending?format=&limit=` | 本格式的待提炼条目：id、版本、定位、角色、报告时点和按定位重读的原文；`time_zone` 是本人确认来源时的时区，用来把原文里的相对时间按该条 `reported_at` 换算成事实时刻；`targets[]` 是本人来源选择里的 Task/Mission，组件用自己的连接读，没有 world 连接的后台轮只从这里取 `target_ref`、`field_key`、验收标准和已记事实：`ref`（`<id>@<当前内容版本>`）、`type`、`title`、`field_key`（由类型查表，Mission 为 `record/progress`，Task 为 `state/current_state`）、`criteria[]`（`id`、`kind`、`text`：各块里类型为 `outcome`、`acceptance_criterion`、`milestone`、`plan_item` 且有文字的组件，按块和组件原顺序，text 截到 600 字）、`recorded`（目标近期已记下的事实 `[{occurred_at, source, text}]`，按 `occurred_at` 升序每个目标只留最新 40 条；所有目标的 `recorded` 文字合计超过 20000 字时，不分目标从最旧的去掉；读事件失败时为 `null`，表示没读到，不是没有，`/v1/pending` 其余部分照常返回）。没有待提炼条目时不读目标，`targets` 为空。本人所选的目标对象有一个读不到（或读回的形状组件读不了）时，`/v1/pending` 整体返回 503 `target_unavailable`，不返回少了目标的列表：后台轮按「对不上目标就交 null」处理，少一个目标就会把条目永久判成无增量。`targets` 在返回里排在 `items` 之前，回答被截断时丢的是条目，不是目标。`recorded` 取窗口内的事件和最新状态快照里的进展条目：窗口从本次返回条目里最早的 `reported_at` 往前 24 小时起（没有条目就是现在往前 24 小时）；撤回了的事件（`withdrawn_by` 非空）不算；`source` 为 `capture`（本机采集已送出的 `world-source-evidence/0.1` 事件，text 取 `value`，数组用「；」连起来，截到 1500 字）、`daily`（以「【日进展」开头的事件，截到 4000 字）、`other`（其余有文字的事件，截到 1500 字）、`snapshot`（最新快照 progress 块各组件 `attributes.entries[]` 里 `at` 不早于窗口起点的条目，截到 1500 字）；`waiting_for_source` 是暂时读不到原文的条目数。重读中途停止时不返回空列表，而是授权撤销或位置变化返回 403，授权或来源暂不可核对返回 503，code 取覆盖原因 |
| `POST /v1/results` | `{format, results:[{item_id,item_version,result}]}`，result 为 `null` 或有限 SourceItem，每次最多 20 条 |
| `GET /v1/status` | 待提炼数、已交回待送出数、已送出数（`delivered`，checkpoint 里 `progress.entries` 的条目数，含判为无需写入的）、宿主状态；`auto` 是后台整理轮的最近一次与今天的轮数、交回条数和用量 |
| `POST /v1/auto/claim` | 插件 hook 问「现在该不该起后台轮」：`{trigger: session_start|stop|session_end}`。设置里关了、没有待提炼、已有一轮在跑（租约 15 分钟）、离上一轮开始不到间隔（30 分钟；连续没有产出的轮次每次加倍，最多 4 小时；会话结束也要等）、或还没到期（最早一条未满 30 分钟且不是会话结束）都答 `run:false`，否则登记一轮并给 `round_id`。每次来问都记下时刻：新的待提炼出现 10 分钟后 hook 仍没问过，窗口按「自动整理没在运行」提示本人 |
| `POST /v1/auto/finish` | 后台轮结束后 hook 回报 `round_id`、退出码和用量（Codex 取 `turn.completed`，Claude Code 取 `claude -p --output-format json` 顶层 `usage`）；只存数字，不存 Agent 输出 |

接收时先用库导出的 `itemBody`（字段白名单、quote ≤ 2000、value ≤ 4000 / 50 项、链接与凭据形状）校验，再由宿主做几项机械检查（`null` 结果不查，照常接受）：事实时点不能晚于现在；必须有 `occurred_at`（`occurred_at_missing`）；必须有 `target_ref`，且它的对象 id 在本人这个来源选择的目标里，版本号不比，交给 world（`target_not_selected`）；该目标有 criteria 时，`value`（数组看第一项）必须以 `【<id>】` 开头，`<id>` 是该目标 criteria 里的一个（`criterion_unlinked`；目标没有 criteria 时不查这一项）；不能是两行以上的角色对话形状；原文超过 500 字时不能整段照抄；不能带本机路径。只接受当前确实待提炼、属于本来源格式、尚无结果的条目版本，其余分别返回 `not_pending`、`already_extracted`、`invalid_increment`、`conversation_copy`、`local_path`、上面三个新 code 或 403 `format_not_owned`。每次请求都重新核对当前来源授权；撤销后返回 403，已存结果也不会送出。

新增三项用的目标信息不信 Agent 交上来的任何目标描述：选择内的对象 id 取自宿主此刻已核对过的来源选择，criteria 的 id 在提交时重新读目标对象（只读本次结果点名、又在选择内的目标，次数不随条目数增长；全是 `null` 的请求不读）。没有复用最近一次 `/v1/pending` 算出的目标：那要另存一份进程内状态，组件重启后没有它，criteria 在两次请求之间改过也会答错，还得再配一条重读的退路，不如只留重读这一条路。选择内的目标读不到时，含这些结果的整次请求返回 503 `target_unavailable`，什么都不接受（不放行，也不逐条判定；技能里 503 即停止），只交 `null` 的请求不受影响。被拒绝的条目留在待提炼里，同一个 `item_id`、`item_version` 可改交 `null`，或修正后重交一次。

取原文和交回校验都要按定位重扫所选来源。Agent 的每个请求先直接问一次 world 当前授权（`authorizeNow`，不走轮次用的租约，所以撤销后下一个请求就是 403），重扫里的 `capture` 再按库的租约核对：一次请求的核对次数是个小常数，不随文件、块、条目增长（生产中每次核对是 whoami 加 selection 两个请求）。宿主传入 checkpoint 中已确认的进度，已送出的条目被跳过；大目录仍要整份重读文件。

接受后宿主触发一次 `manual_retry` 运行。`capture` 再读原文件，resolve 返回存好的结果，条目沿库给出的原 `item_id`/`item_version`/`locator` 进批次，由 `runStoredSource` 用**宿主自己的连接**送出、独立读回、记运行回执。Agent 不接触宿主的 world 令牌，宿主也不读 Agent 的 secret；Agent 交回后用自己的 world 连接（`world_app_sources_imports` / `world_app_sources_result`）核对。

## 同一版本不可改写

一个条目版本的结果存下后，再交返回 `already_extracted`。送出并获得持久接收后，进度记下该版本，结果从队列删除，再交返回 `not_pending`。宿主重启后从队列文件恢复待提炼和未送出的结果；checkpoint 先重放原计划，送出的内容与原结果相同，Runtime 幂等，不会重复。来源改写同一条目会产生新版本，旧版本的未送结果随即丢弃；来源选择换版后旧队列的结果不再沿用，需要重新提炼；在窗口重新确认同一种会话时，仍待提炼的条目保留首次看到时间，30 分钟计时不从头算。已送出内容的更正走既有来源更正流程。

## 计时

`source_ready_at` 仍取批次内条目的原报告时点，等待 Agent 不会把它重置成提炼或送出时刻。不新增迁移：服务端只在现有 `CoverageCode` 和本机 pending 原因枚举里加 `extraction_pending`，并把它的处理人映射为本人（payload 本来就是 JSONB）。运行回执的 `extraction_pending` 待处理项带 `item_version`（其他原因的序列化不变，原报告仍可原样重放）。来源计时另有派生项 `durations.awaiting_local_extraction`：只取同一条目、同一版本、且 `observed_at` 不晚于送出运行 `started_at` 的回执，从最早一次算到该运行开始。它是下界；没有送出运行或属于工作项路径时为 unknown。

## “原来源 Agent”约束能核对到什么程度

每个宿主只绑定一个已选来源及其格式。请求必须声明 `format`，且要与该来源的格式相同，否则拒绝；技能写明 Codex 只处理 `codex-rollout-jsonl/1`，Claude Code 只处理 `claude-session-jsonl/1`，pi 只处理 `pi-session-jsonl/1`，Grok 只处理 `grok-*`。**这只是声明加核对，不能证明调用者是谁**：同一 OS 用户下，任何能读私有目录的进程都可以冒充某个 Agent；宿主没有做进程溯源或签名校验。world 端看不到是哪个 Agent 提炼的，Task 字段写入仍走原治理路径与本人决定。

## 威胁边界

进程崩溃后到下次打开组件之前，旧描述文件仍指向一个已无人监听的端口；同机其他 OS 用户可能抢占这个端口，冒充组件向 Agent 下发伪造的“原文”或收取 Agent 交回的结果（它拿不到私有目录里的密钥，也拿不到 world 令牌）。技能要求 Agent 只连接当前描述文件里的端口，文件不存在或连接被拒绝就停止，不重试其他端口。这段窗口内冒充者仍能被连接，是残留风险。

更换来源目录、改选来源，或刷新时发现来源选择已撤销，都会删除旧选择的 `extraction-<selection_id>.json`。刷新时发现所用选择不是本窗口在本设备为这种会话确认的（例如早先版本套用的 Agent 选择），队列和 checkpoint 一起删除：那些内容是越过同意读到的，不再送出。已进入 prepared 计划的结果由 checkpoint 单独保存，不依赖这份队列：之后重新选择同一目录和同一来源时，原计划仍会沿原条目版本送出。只有已交回、尚未进入计划的结果会随队列一起丢失，需要原来源 Agent 重新提炼；这些结果从未送出，重新提炼不会与已接收版本冲突。运行中暂时 403（例如角色变化）不删，恢复后沿用。

覆盖：其他 OS 用户（文件权限 / ACL）、网络上的其他主机（只监听回环）、浏览器页面与 DNS rebinding（有 `Origin` 头即拒，`Host` 必须是 `127.0.0.1:<端口>`，没有密钥返回 401，不应答 CORS）、旧密钥（每次启动轮换，停止即删）。

不覆盖：同用户下的恶意程序。它本来就能直接读所选会话文件，通道没有扩大它能拿到的东西，但它可以提交越界但仍合规的错误结论。Agent 通过 shell 拿到的原文会进入它当前会话的工具输出；Codex/Claude/pi 适配器不采集工具输出。显式调用 `world-source-extract` 的会话本身也被适配器排除，避免提炼会话再生成待提炼；用自然语言触发的提炼会话仍会出现，由下一次提炼交回 null。

## 后台自动整理（Codex 与 Claude Code，macOS）

插件给两个 Agent 各带一份 hook 配置（`plugins/world/hooks/codex.json`、`claude.json`），共用一份脚本 `hooks/auto-extract.sh <agent> <事件>`。脚本按上面的 `claim` 决定是否起一轮，起了就脱离当前会话在后台跑一轮。提示词是 `hooks/round-prompt.md`（后台限制）、通道描述文件路径和本技能全文；Codex 那一轮开头另加 `$world-source-extract`，Claude Code 那一轮不加，因为后台轮看不到任何技能和斜杠命令。

脚本里一张 `case` 表把 agent 映射到它唯一可处理的来源格式和跑一轮的函数：`codex` 对 `codex-rollout-jsonl/1`，`claude` 对 `claude-session-jsonl/1`。描述文件的 `source_format` 不是调用它的 Agent 的格式时，hook 不发 `claim`、静默退出：Claude Code 的 hook 永远不替 Codex 整理，反之亦然。一轮取待提炼的 `limit=20`，交回后再取，最多 5 批（100 条）；已交回过的 `item_id` 不重交；因 `occurred_at_missing`、`target_not_selected`、`criterion_unlinked` 被拒的，在同一批里改交 `null` 一次，否则它留在队列里，会一直排在 `/v1/pending` 最前面；其余被拒绝的不重交，仍留在队列里；一批里没有新条目就结束。

### Codex

后台轮是 `codex exec --ephemeral --ignore-user-config --json`。2026-11-03 本机实测（codex-cli 0.165.0）：

- 权限配置 `default_permissions` + `features.network_proxy=true` + `network.domains={"127.0.0.1"="allow"}`：127.0.0.1 可达；`example.com`、`localhost`、局域网地址都被拦。文件系统 `":minimal"` 读 + 组件目录读 + 临时目录拒绝：读主目录别处、写任何位置都被拒。
- 本人 config 里的 `sandbox_mode` 会让权限配置失效，所以后台轮必须带 `--ignore-user-config`（认证仍用本人的 `CODEX_HOME`）。
- `--ephemeral` 不写会话文件，后台轮不会被采集；它不加载插件，也就不会再触发 hook，脚本另用 `WORLD_AUTO_EXTRACT_ROUND` 防自触发。
- 真实一轮（合成会话 2 条）：hook 38 毫秒返回，后台轮 26 秒交回 2 条（1 条普通事实，目标为所选 Task@版本；1 条 null），组件随即送出、待提炼清零；用量输入 14.3 万 token（其中缓存 12.6 万），输出约 1 千。

### Claude Code

后台轮是 `claude -p --no-session-persistence --safe-mode --strict-mcp-config --tools Bash --permission-mode dontAsk --settings <json> --model sonnet --output-format json`，提示词从 stdin 进。`<json>` 是：`disableAllHooks`；沙箱 `enabled`、`failIfUnavailable`、`autoAllowBashIfSandboxed`，`allowUnsandboxedCommands` 为 false，网络 `allowedDomains` 为空、`allowLocalBinding` 为 true，文件系统 `denyRead` 为 `~`、`/private/tmp`、`/private/var/tmp`、`/private/var/folders`、`/Users/Shared`、`/Volumes`（是拒读清单，不是白名单：`/Library`、`/usr/local` 这类系统位置仍可读），`allowRead` 是组件目录和本轮的空临时目录（`TMPDIR`、`CLAUDE_CODE_TMPDIR` 也指向它；不挪走 Claude Code 自己的临时目录，拒读 `/private/tmp` 会让 `cat` 这类命令报 stdout 无权限，2026-11-05 实测），`denyWrite` 是组件目录；权限放行 `Bash(curl *)`，拒绝 `WebFetch`、`WebSearch`。模型默认 `sonnet`，`WORLD_CAPTURE_CLAUDE_MODEL` 可改。

- 程序由 hook（父进程）解析：`WORLD_CAPTURE_CLAUDE`、`PATH` 上的 `claude`、`$HOME/.local/bin/claude`、`$CLAUDE_CODE_EXECPATH`（桌面版里才有）；都没有就向组件回报退出码 127。
- 每轮用 `mktemp -d` 建一个空目录作工作目录，结束后删掉，所以不读任何项目配置。环境用 `env -i` 清空，只带 `HOME`、`USER`、`LOGNAME`、`PATH`（`/usr/bin:/bin:/usr/sbin:/sbin` 加上 claude 所在目录，npm 装的 claude 要靠它找到 node）、`LANG`、`TMPDIR` 与 `CLAUDE_CODE_TMPDIR`（都指向本轮临时目录）、`WORLD_AUTO_EXTRACT_ROUND`，以及 `BASH_MAX_OUTPUT_LENGTH=150000`（Claude Code 的 Bash 工具默认只给模型 30000 字符输出，20 条一批的原文加 targets 常会超；2026-11-05 用 681 条真实条目重跑时，截断让模型自己改小批次重取，一轮只办完 26–44 条）。不清空会把父会话的会话 id 和消息 socket 带进来；清空后桌面版自带的程序和 `~/.local/bin` 里的 `claude` 都能自己认证。
- 2026-11-05 本机实测（Claude Code 2.1.317）：127.0.0.1 可达，靠 `allowLocalBinding`，不开它回环被拒；`https://example.com` 被沙箱代理以 403 拒绝；读 `~/.zshrc`、`~/.claude/settings.json` 被拒；写组件目录和 `/private/tmp` 被拒；`~/.claude/projects` 下没有新会话文件；后台轮看不到任何技能或斜杠命令。
- 同日实测：`dontAsk` 下带 heredoc 的多行 `curl` 一律被拒（`Bash(curl *)`、`Bash(curl:*)`、`Bash(curl*)` 和不配 allow 四种都一样），单行 `curl ... --data-binary '…'` 放行。技能里交回结果的示例用 heredoc，所以 `round-prompt.md` 要求后台轮把 `curl` 写成单行，JSON 里的单引号写成 `\u0027`。
- 用量取输出 JSON 顶层的 `usage`，用 macOS 自带的 `plutil -extract usage.<键> raw -o - -` 按完整路径取，不用 sed：`usage.iterations` 数组里每项都有同名的键，贪婪匹配会取错。回报的 `input_tokens` 是 `input_tokens`、`cache_creation_input_tokens`、`cache_read_input_tokens` 三项之和，`cached_input_tokens` 是 `cache_read_input_tokens`，`output_tokens` 是 `output_tokens`；取不到的是 null。
- 同日实测的 hook 加载：真实 `claude -p` 会话经 `--plugin-dir` 加载仓库里 `.claude-plugin/plugin.json` 的 `"hooks": "./hooks/claude.json"`，启动、一轮结束、退出各发一次 `claim`（`session_start`、`stop`、`session_end`）。`session_end` 起的后台轮在 `claude -p` 进程退出后仍然跑完并回报（交互会话的退出没有测）。
- 真实一轮（合成 Claude 会话，本机 `claude`，用测试 `WORLD_CAPTURE_REAL_CLAUDE=1`）：2 条待提炼，15 秒内交回 2 条（都是 null），组件随即送出、待提炼清零、窗口的已送出变 2，这一轮没有再触发 `claim`；用量输入 4.4 万 token（其中缓存读 3.5 万、缓存创建 0.87 万），输出 839。另一次手工跑（1 条含业务进展的会话）交回 1 条普通事实（目标为所选 Task@版本）和 1 条 null，用时 21 秒。
- 2026-11-05 同日实测（带 criteria 的合成会话，同一个用例 `WORLD_CAPTURE_REAL_CLAUDE=1` 连跑 3 次）：假 world 的 Task 有三条 criteria，合成会话 8 条待提炼（4 轮：一条有明确时刻、能对上 `ac-1`；一条 PR 合并加发文档；一条能对上 `ac-2` 但全文没有时刻；一条日进展已记过），每次都只交回 1 条（`ac-1` 那条，`value` 以 `【ac-1】` 开头，`occurred_at` 是原文写的时刻），其余 7 条交 `null`，三次都没有被三个新 code 拒绝，耗时 31 到 37 秒。这只验证了合成数据下提示词和宿主检查衔接得上，没有拿真实 Mission 的验收标准和真实会话试过。

## 窗口里的积压

采集运行时，绿色状态行一直带「已采到 N 条 · 待整理 X · 已送出 Y（含判为无需写入的）」。待整理 X 是 `extraction.pending`；已送出 Y 是 `extraction.delivered`，即本选择 checkpoint（`source-<selection_id>.json`）里 `progress.entries` 的条目数：`AgentExtraction.open` 读一次，每次 `settle` 用 `result.progress` 更新，窗口刷新不读盘。`result.progress` 只在运行回执被确认之后才有，和 checkpoint 写入同一时刻。库把 Agent 判为无需写入（交回 null）的条目也记进 `progress.entries`，所以 Y 里有一部分在 world 里没有对应记录，窗口上这样注明。已采到 = Y + X + 已交回待送出；同一条目换了新版本时（按代码推断），旧版本已送出、新版本待整理，会短暂多算一条。

## 尚未验证

Windows 实机的 ACL、`curl.exe` 与 PowerShell 写文件路径，以及 `claude.json` 在 Windows 上的 hook 行为（它没有 Codex 配置里 `commandWindows` 那样的写法，脚本在非 macOS 上直接退出，但 `sh` 在不在、路径怎么展开没有测）；真实 Codex/Claude/Grok 按技能完成提炼（Claude Code 的后台轮只用合成会话跑过）；Claude Code 交互会话里三个事件在成员机器上的实际触发，以及插件装好后的 hook 加载；成员机器上组件长期运行；大量待提炼时的性能（每次取原文都要重扫来源）；`targets[]` 的 criteria 与 recorded 只按对象读回、事件读回的结构样例和服务端读侧代码实现，用假 world 验证，没有连真实 world 读过，真实 Mission 上读回的块、组件和事件形状是否都对得上要到真实环境核；criteria 是否按「什么值得记」把本人的真实会话整理干净，没有拿 11/03 到 11/05 那批 681 条重跑过。没有 `reported_at` 的 Grok 历史条目仍是 `time_unknown`，不会交给 Agent。

已知边界：Claude Code 后台轮清空了环境，靠 `ANTHROPIC_API_KEY`、`ANTHROPIC_AUTH_TOKEN` 或网关变量认证的人，这一轮会认证失败，窗口显示上次后台整理没有完成，待提炼留给手动调用；凭据不经命令行转交，所以不把这些变量带进后台轮。

已知边界：同一条目（相同 item_id 与版本）同时出现在两个文件里时（例如会话被复制而不是移动），队列会各记一次，窗口计数偏多；交回一次即可：同一次扫描里库按条目版本只送出第一次出现的那一处，Runtime 对同一版本也幂等，不会重复写入。
