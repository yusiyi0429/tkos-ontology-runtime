---
status: accepted
date: 2026-11-17
---

# 本机采集并进 world 插件：钩子按本会话读增量，后台那一轮只经 world 连接送出

已接受，本人 11/17 定（经开发主体转达，原话「改已接受并开 PR」）。本人同日已定「要本人定的」里的全部条目，以及正文里几处留待以后的点。剩下的是「第二阶段要补的核查」和两个实现参数（决定三的工具清单、决定五的时限）。第二阶段实现等本人说开工。需求见本人 11/17 的「World Capture 并入 world 插件」需求文件（主检出 `artifacts/world-capture-plugin-20261117/DEV-PROMPT.md`，被 git 忽略），下文的「硬要求 N」指那份文件里的编号。

本文三个名词：**钩子**是 Claude Code、Codex 在会话开始、每轮结束、会话结束时运行的命令；**启动脚本**是钩子拉起的脱离进程，负责读增量、排队和起后台轮；**后台轮**是启动脚本起的一次无人值守的 `claude -p` 或 `codex exec`，负责判断并送出。

现在 Agent 会话进 world 要两样东西：world 插件（提炼技能 `world-source-extract`、钩子 `plugins/world/hooks/`）和独立程序 World Capture（`packages/world-capture/` 读会话文件、`packages/world-capture-host/` 管登录、凭证、本机通道和送出）。同事要另装一个程序、另登录一次，升级靠手动替换。本人这台 Mac 上还有几处实测到的问题：

- Codex 的 `~/.codex/config.toml` 里 `world@tkos-world` 已启用，但 `[hooks.state]` 里没有它的任何一条信任记录。按 Codex 0.167 的规则，没信任的插件钩子不运行（核查 2），所以 world 的 Codex 钩子在这台机器上不会跑。这一句是推断：`~/.codex/.hook-trust/` 下另有一个 10/24 的文件，早于插件带钩子的版本，没查它的用途。
- `plugins/world/hooks/codex.json` 的 `commandWindows` 是 `cmd.exe /d /c exit 0`，Windows 上什么都不做。
- 组件的后台轮记录（`auto-rounds.json`，时间是 UTC）里，11/13 10:01 和 11/16 02:16 两轮退出码 1、收下 0 条，同期命令行 `claude` 报账号暂停。11/16 06:17 起各轮退出码 0，每轮收下 18 到 120 条（超过 20 条一批、5 批一轮的 100 条，推断是被拒后在同一批里重交的也计入了收下数，没核），待提炼从 2584 条降到 1709 条，最后一轮（16:07）开始时是 1849 条。
- 11/17 00:5x（UTC+8）只看结构读到：组件当前选择 `7fc5a7be-1e6a-4623-8242-5a33ee1f7561` 的格式是 `claude-session-jsonl/1`，`capture_enabled` 为 false，也就是组件现在没在采集；待提炼 1783 条（首见于 11/13 的 1249 条、11/16 的 534 条）；检查点里已处理 1125 条（含判为无增量的），记了 251 个文件。另有两份旧选择的检查点（`b9bdd743…`、`bea195f8…`）。开发主体 11/17 用 `world_app_sources_list` 只读查了本人的来源选择，共 4 条：`7fc5a7be…` 生效；`b9bdd743…`、`bea195f8…` 已撤销，都是 Claude Code 格式（`local-capture-claude-<设备 id>`），就是本机那两份旧检查点；`3663574a-9a31-45fc-928a-c352dfd8f479` 生效，见决定八「Codex 这边」。没有 Grok 的选择。

## 核查结果

标注：实测（在本机跑过）、读源码（openai/codex 的 tag `rust-v0.167.0`，下称 `codex@0.167`；本仓库代码）、读文档（code.claude.com/docs）、推断。本机是 macOS 27.2.1、Claude Code 2.1.317（原生安装）、codex-cli 0.167.0。核查 1 到 8 的实测都用隔离配置（`CLAUDE_CONFIG_DIR`、`CODEX_HOME` 指向临时目录）和一个只记录钩子触发的测试插件，没有碰本人的 `~/.claude`、`~/.codex` 配置，也没有连 world。这些隔离配置没有登录，所以测试会话都停在调用模型那一步：开始和结束两个钩子测到了，每轮结束的 Stop 没测到。核查 9 先在隔离 Runtime 上做，再在本人真实账号上做了两次只读调用，范围见那一行和决定三里「令牌这一关已过」那段。

| # | 问题 | 结论 | 依据 |
| --- | --- | --- | --- |
| 1 | Claude Code 插件能否全局生效 | `claude plugin install` 默认 `--scope user`，写进用户级 `settings.json`：`"enabledPlugins": {"<插件>@<市场>": true}`。在一个不是 git 仓库、从没打开过的新目录起 `claude -p`，插件的 SessionStart（`source: startup`）和 SessionEnd 都触发了。交互会话里，本人接受该文件夹的信任框之前，所有设置文件来的钩子都不跑；接受之后这次会话的 SessionStart 会不会补跑，没核 | 安装与触发实测；信任框读文档 hooks#workspace-trust |
| 2 | Codex 插件能否全局生效 | 插件按 `CODEX_HOME` 全局安装，插件钩子不看项目的 `trust_level`。钩子要先被信任：没信任时 `codex exec` 不提示、直接跳过，交互界面启动时弹「Hooks need review」。`trusted_content_hash` 覆盖插件根目录下每个文件的路径和字节，插件里任何一个文件变了（含版本号）都要重新信任 | 跳过一条实测（同一测试插件不信任时没触发，加 `--dangerously-bypass-hook-trust` 后触发；两次都停在模型调用的 401，钩子在那之前）；其余读源码 `codex@0.167` 的 `hooks/src/engine/discovery.rs`、`plugin_fingerprint.rs`、`plugin_trust.rs`、`tui/src/startup_hooks_review.rs` |
| 3 | 钩子知不知道是哪个会话 | 两边的 SessionStart、SessionEnd 都带 `session_id` 和 `transcript_path`，Stop 也带。Claude Code 的 SessionEnd 钩子总共约 1.5 秒；Codex 的 SessionEnd 默认 1 秒、最多 3 秒，而且强制同步 | SessionStart、SessionEnd 两边实测；Stop 和时限读文档、读源码 `hooks/src/schema.rs` |
| 4 | Windows 上钩子由谁跑 | Codex 用会话 shell 跑 `commandWindows`，默认 PowerShell `-NoProfile -Command`，`${PLUGIN_ROOT}` 会替换。Claude Code 没有按系统区分的字段：不写 `shell` 时用 Git Bash，没装 Git Bash 就用 PowerShell | 读源码 `core/src/shell.rs`、`discovery.rs`；读文档 hooks#command-hook-fields、CHANGELOG 2.1.120 |
| 5 | 一份 Claude Code 钩子配置能否两边都跑 | 写 `"shell": "powershell"` 的钩子在 Mac 上每次都记一条失败（找不到 PowerShell）。写成一行 `powershell.exe -NoProfile -ExecutionPolicy Bypass -File "…/x.ps1" …; sh "…/x.sh" …; exit 0`，在 Mac 上记为成功、sh 那段照跑，只在钩子输出里多一行「command not found」 | Mac 上实测；Windows 上没核 |
| 6 | 后台轮能不能有 OS 沙箱 | Claude Code 的沙箱不支持原生 Windows，设了 `failIfUnavailable` 启动就退出。Codex 在 Windows 上默认没有沙箱，`elevated` 首次要管理员设置，`unelevated` 只靠代理环境变量、不强制 | 读文档 sandboxing；读源码 `windows-sandbox-rs/`、`config/src/types.rs` |
| 7 | 有没有每台机器都有、能跑现有库的运行环境 | 没有。Node 不保证有。`BUN_BE_BUN=1 claude --version` 只打出 Claude Code 版本，原生 `claude` 不能当 JS 运行时用。macOS 自带 `tar` 解 zstd 要调外部 `zstd`，机器上没有。Python 也不保证有（`world-daily` 已写明没有 Python 时改用 `world-record`），标准库到 3.14 才带 zstd。每台都有的是 Mac 的 `sh` 加 `/usr/bin/jq`、Windows 的 PowerShell 5.1（`ConvertFrom-Json`、.NET 的 SHA-256） | Node、`claude`、`tar`、`jq` 实测；jq 自 macOS 15 起随系统带，来自论坛帖子，不是 Apple 文档；Python 读 `plugins/world/skills/world-daily/SKILL.md`；PowerShell 5.1 推断，组件的 Windows 凭据桥已在用它 |
| 8 | 后台轮能否只留 world 的工具 | 能。`claude -p --no-session-persistence --setting-sources "" --plugin-dir <插件> --tools "" --allowedTools '<工具名>' --permission-mode dontAsk` 调到了插件的 MCP 工具，没留会话文件。`codex exec --ephemeral --ignore-user-config -c features.shell_tool=false -c mcp_servers.<名>.enabled_tools=[…] -c mcp_servers.<名>.default_tools_approval_mode="approve"` 也调到了，没留会话文件；不设 `default_tools_approval_mode` 时，`approval_policy="never"` 会拒掉这次调用。两种 CLI 都没有不经模型、直接调 MCP 工具的子命令 | 实测，用本机一个替身 MCP 服务，不是 world，没有 OAuth；子命令看的是 `claude mcp --help`、`codex mcp --help` |
| 9 | 后台轮能否用上本人已登录的 world 令牌 | 能，两种都通（11/17 核）。隔离 Runtime 上：两种 CLI 各经真实登录页登录一次，后台轮参数下 Claude Code 的 `plugin:world:world` 状态 `connected`、列出了 world 工具，Codex 的 world 连接完成 `initialize`；这个 `/app/mcp` 不带令牌答 401，所以令牌是带上了的。隔离配置没有模型登录，这一层没走到模型调工具。本人真实账号上：两种后台轮各调了一次 `world_get_connection`，都返回身份结果，没留会话文件。没碰到刷新：world 签的是 90 天的令牌、没有刷新令牌，到期就是后台轮失败、要本人重新登录。见决定三里「令牌这一关已过」那段 | 实测；令牌存放位置 Claude 读文档、Codex 读源码 `rmcp-client/src/oauth.rs` |
| 10 | world 的 MCP 够不够送 | 够送。`world_app_sources_ingest` 收调用方给定的 `item_id`、`item_version`、`locator`、`batch_id`、`source_ready_at`，每批最多 50 条；接收时核本人、角色、选择状态与版本、`source_id` 和历史区间；幂等键是选择、选择版本、`item_id`、`item_version` 四项，内容逐字相同的重放返回原导入，有任何不同就报 `IDEMPOTENCY_CONFLICT`。一批在一个事务里，其中一条出错整批不进（推断，错误在事务里抛出）。`world_app_sources_report_run` 能报 `extraction_pending`、`extraction_failed` 等缺口和积压条数，没有表示「哪段时间后台轮失败」的字段。`world_app_sources_select` 只收 `current_dialogue` | 读源码 `src/tkos_world_mcp/world_app_sources.py`、`governed/world_app_sources_engine.py`、`world_app_sources_store.py`、`world_app_sources_guards.py`、`world_app_source_runs_models.py` |
| 11 | 选择是否绑在建它的凭证上 | 不绑。服务端按 scope 和本人查选择，接收批次不看确认方式，也不看凭证或 `issued_to` | 读源码 `world_app_sources_guards.py`、`world_app_sources_store.py`；没有实测 |
| 12 | 组件在送出前替 world 把的关 | 宿主的 `inspect` 和 `submit`（`packages/world-capture-host/extraction.mjs`）拒掉：不在待提炼里、已交回过、事实时刻晚于现在、缺 `occurred_at`、目标不在所选范围、没以验收条目开头、照抄对话、带本机路径。宿主先把结果落盘、再送出。服务端对不在所选范围的目标不拒，只生成 `target_unknown` 待办 | 读源码 `extraction.mjs`、`governed/world_app_sources_engine.py` |

核查 7 是这份 ADR 的转折点。硬要求 6 说读会话文件要复用 `packages/world-capture/` 的库；硬要求 2 说不引入额外运行环境；而 Node 不是每台机器都有。要复用库的代码，就得每台机器都有 Node 22.15 以上（zstd 解压要这个版本），三条不能同时成立。见决定二和「要本人定的」第 1 条。

## 决定

### 决定一：钩子只读本会话的记录文件，按字节取增量

插件不再扫描整个会话目录。钩子从 stdin 拿 `transcript_path`，启动脚本只读这一个文件上次读到的位置之后、已经写完整的行。Claude Code 的记录文件一直是 `.jsonl`。Codex 的会话还在写时是 `.jsonl`，闲置一段时间后才被压成 `.jsonl.zst` 或挪进 `archived_sessions`（读自组件 README 11/05 对本机 `~/.codex` 的文件核查；闲置多久压缩没核）。所以在每轮结束和会话结束时读，正常情况下用不到 zstd。

- 没有位置文件时从头读，`reported_at` 早于选择的历史起点的条目丢掉，与库的历史过滤相同。
- 文件变小，或开头 4 KiB 的摘要变了，就当被改写，位置归零重读。
- 入队前查 `delivered/` 和队列，已处理或已在队列里的条目跳过。

启动脚本在读到新条目时就把条目连同最小原文（用户这一句、这一轮最后的答复，不含工具输出和思考）放进本机待提炼队列，之后的后台轮只从队列取，不回原文件重读。这样 Codex 文件后来被压缩或挪走，也不丢待提炼的条目。这改了组件「待提炼只存定位、不存原文」的做法，见「要本人定的」第 2 条。

本机状态放在 `~/.tkos-world/capture/`（Windows 是 `%USERPROFILE%\.tkos-world\capture\`，和 `daily.json` 同一个目录），目录 0700、文件 0600，Windows 照组件的做法用 `icacls` 收到当前用户和 SYSTEM。按写入方分文件，多个会话同时触发也不写同一份文件：

| 文件 | 内容 | 谁写 |
| --- | --- | --- |
| `config.json` | 本设备 id；每种 Agent 一项：`selection_id`、`selection_version`、`source_id`、`format`、`history_from`、确认时刻 | 「开始采集」那次对话里的 Agent |
| `transcripts/<sha256(路径)>.json` | 路径、格式、已读字节位置、大小、修改时间、开头 4 KiB 的摘要 | 这个会话的启动脚本，写临时文件后改名 |
| `queue/<格式>/<item_id>@<item_version>.json` | `item_id`、`item_version`、`locator`、`role`、`reported_at`、最小原文、首见时刻 | 启动脚本；同名即同一条目，重复写入不改结果 |
| `results/<item_id>@<item_version>.json` | 后台轮给这一条的判断（null 或 SourceItem 字段），送出前落盘 | 持锁的启动脚本 |
| `delivered/<格式>.jsonl` | 已收到 world 回执或已判为无增量的 `item_id`、`item_version`，送出的带导入 id | 持锁的启动脚本 |
| `rounds/<round_id>.json` | 触发、开始和结束时刻、退出码、取了几条、收下几条、用量、失败类别 | 持锁的启动脚本 |
| `unsupported.json` | 这台机器上采集不能工作的原因（例如 macOS 低于 15、没有 `/usr/bin/jq`）、系统版本、首次和最近一次碰到的时刻 | 钩子，写临时文件后改名 |
| `round.lock/` | 目录，内含当前那一轮的进程号与开始时刻 | 持锁的启动脚本 |

条目身份与库完全一致：`item_id` 是 `entry-` 加 `sha256("<格式>:<提供方条目 id>")`，`item_version` 是 `sha256(JSON.stringify([role, text, reported_at]))`，`locator` 是 `local-capture:<source_id>/<item_id>@<item_version>`（`packages/world-capture/index.mjs` 第 293 到 296 行）。身份一致是迁移不重送的前提（决定八）。

### 决定二：读取规则移植成 sh 和 PowerShell 两份，库当对照基准

11/18 由 ADR-0026 改了：两份移植改成一个 Go 程序，按平台编好随插件发，库照旧当对照基准（本人 11/18 定，原话「定用 Go」）。下面的「只支持 macOS 15 以上」在放宽之前照旧，见 ADR-0026。

启动脚本的读取在 Mac 上用 `sh` 加系统自带的 `jq`，在 Windows 上用 PowerShell 5.1。首版只支持 macOS 15 以上（「要本人定的」第 11 条）。更老的系统没有 `/usr/bin/jq`，钩子不采集：不读、不排队、不起后台轮，只把原因写进本机 `unsupported.json`，由日进展的查漏报给本人（决定十）。这种情况下没有后台轮，所以 world 里不会有这台机器的运行回执，缺口只在本机和日进展的汇报里看得到。两份都只实现库里 `claude-session-jsonl/1` 和 `codex-rollout-jsonl/1` 两种格式的解析与排除规则：Claude Code 跳过 sidechain 和 meta，取每轮最后的文字答复；Codex 取三种用户消息表示与最终答复，排除子 Agent；两边都排除 `world-daily` 和 `world-source-extract` 那几轮。还要实现决定一的身份计算和历史过滤。

库不删。它是两份移植的对照基准：CI 在 macOS 和 Windows runner 上，用库自己的 `tests/fixtures` 加新构造的边界样例，分别跑 Node 库、sh 版、PowerShell 版，要求三者产出的条目、`item_id`、`item_version` 逐字节相同。`JSON.stringify` 的转义要特别对齐：jq 把 0x7F 写成 `\u007f`，Node 原样输出（本机实测）；PowerShell 5.1 的 `ConvertTo-Json` 据记会把 `<`、`>`、`&` 转义（推断，没在 Windows 上核）。所以版本串不用这两个工具生成，按 JS 的规则手写。

放弃的东西：

- 不读 `.jsonl.zst`，不扫 `archived_sessions`。插件装上以前的 Codex 历史、钩子没跑到的会话，都只报覆盖缺口，不补读。
- 新同事首版从确认时刻起采，不回补最近 7 个工作日。之前的日子由当天的日进展写过。
- 硬要求 6「不重写」只守住一半：库的规则、样例和身份算法照旧，代码在启动脚本里另有两份。

没选的三条路：

- **要求本机有 Node 22.15+，钩子直接调库。** 代码只有一份，zstd、归档、回补都在。代价是同事多装一样东西，正好是这次要去掉的那一步。
- **用 Python 写一份读取。** `world-daily` 已经用 Python，但 Python 同样不保证有（核查 7），又要多一份移植，zstd 还要 3.14。它比 Node 那条路多一份代码，比 sh 和 PowerShell 那条路多一样运行环境，两头都不占。
- **后台轮的 Agent 自己按技能读文件。** 不用写代码。但 Agent 要读含工具输出的原始记录，用量大；它算不出 SHA-256，身份要另靠 shell；更要紧的是它得带 shell 和读文件工具。Windows 上两种 Agent 的后台轮都没有沙箱（核查 6），无人值守的 Agent 处理会话原文、带着不受限的 shell，原文里混进来的网页指令就能在本人电脑上执行命令。所以选这条路就得放弃 Windows，或者放弃隔离。

### 决定三：后台轮只有 world 的几个 MCP 工具，送出的骨架由启动脚本算好

启动脚本按批（最多 20 条一批、5 批一轮，同现在）把条目、原文和这一批的骨架从 stdin 写进提示词。骨架是一份已经填好 `selection_id`、`selection_version`、`source_id`、`batch_id`、`source_ready_at` 和每条 `item_id`、`item_version`、`locator` 的 increment，Agent 只填每条的判断字段。后台轮的 Agent 不读文件、不跑命令，只能用这几个工具：

| 工具 | 用途 |
| --- | --- |
| `world_app_sources_read` | 读选择，核它仍有效 |
| 目标读取（决定四的新工具；没有它之前是 `world_get_object`、`world_get_events`） | 读所选 Task、Mission 的验收条目与近期已记事实 |
| `world_app_sources_ingest` | 送出 |
| `world_app_sources_imports` | 核对上一轮报的导入是否真在 |
| `world_app_sources_report_run` | 报这一轮的覆盖与缺口 |

不放行 `world_app_sources_select`、`world_app_sources_revoke`、通知绑定这类工具。原文里就算混进指令，能做的也只有往本人已确认的选择里送条目、报运行。

一轮的步骤，每一步都按已有状态推，重跑结果相同：

1. 先用 `world_app_sources_imports` 核对上一轮报的导入 id，不在的条目退回队列。
2. 逐批判断。启动脚本收到这一批的判断后，先写进 `results/`，再让 Agent 原样送出。同一条目在 `results/` 里已有判断，就不再判，直接用落盘的那一份，保证重送的内容逐字相同。
3. 送出成功的条目连同导入 id 记进 `delivered/`。报 `IDEMPOTENCY_CONFLICT` 的条目，表示这个版本 world 已经收过（组件也是同一版本只收一次），用 `world_app_sources_imports` 读回后同样记进 `delivered/`。
4. Agent 最后一行报每条的结果。启动脚本只认这一批里有的 `item_id`、`item_version`，对不上的记进 `rounds/`、条目留在队列。

剩下的风险：Agent 把骨架抄错，会在 world 里多出一个对不上本机条目的导入；第 1 步能发现它报了却不存在的导入，发现不了它抄错后送出的那一个。两种 CLI 都没有不经模型直接调 MCP 的办法（核查 8），这一条只能靠骨架现成、Agent 照抄和测试里量出抄错率。

两种 Agent 的启动方式：

- Claude Code：`claude -p --no-session-persistence --setting-sources "" --plugin-dir <本机 world 插件目录> --tools "" --allowedTools '<上表的工具全名，逗号分隔>' --permission-mode dontAsk --output-format json`。不再用 `--safe-mode`（它会关掉插件和 MCP）和 `--strict-mcp-config`。2026-11-19 起这几次另加 `--input-format stream-json`，先用 `mcp_status` 问 world 连没连上，不是 `connected` 就不写提示词、不调模型，做法见插件 README「后台轮」。
- Codex：`codex exec --ephemeral --ignore-user-config -c features.shell_tool=false -c mcp_servers.world.url="https://world.example.com/app/mcp" -c mcp_servers.world.enabled_tools=[…] -c mcp_servers.world.default_tools_approval_mode="approve" --json`。Codex 的其他内置工具（`apply_patch`、网页搜索等）也要逐个关掉，第二阶段先列出后台轮实际拿到的工具清单再定。这是实现参数，由第二阶段自己定。
- 后台轮加载的 world 插件里也有钩子，靠环境变量 `WORLD_AUTO_EXTRACT_ROUND` 让它们一进来就退出（现在的做法）。

后台轮没有 shell，所以不靠 OS 沙箱，Mac 和 Windows 一样。钩子和启动脚本都不持有、不读取令牌，本机也不再有通道密钥，这是硬要求 3。

**令牌这一关已过（11/17，核查 9）。** 做法是在隔离 Runtime 上先核两种 CLI 能否用上登录后存下的令牌，再在本人真实账号上各做一次只读调用。核出来的写法要求：

- Claude Code：`--plugin-dir` 指向已安装的 world 插件目录，服务名就仍是 `plugin:world:world`，令牌按这个名字和地址找到。插件目录带版本号（例如 `~/.claude/plugins/cache/tkos-world/world/0.12.4`），升级后会变，启动脚本每次从 `~/.claude/plugins/installed_plugins.json` 的 `installPath` 取当前的。
- Codex：`-c mcp_servers.world.url="https://world.example.com/app/mcp"` 的名字 `world` 和地址要与插件里的逐字一致，令牌键是 `<服务名>|sha(url)`。`--ignore-user-config` 会丢掉本人配置里的 `mcp_oauth_credentials_store`；默认的 `auto` 读不到钥匙串时会再去 `CODEX_HOME/.credentials.json` 找（隔离上实测），所以不用另传。MCP 工具要 `default_tools_approval_mode="approve"`，否则被 `approval_policy="never"` 拒掉（核查 8）。
- 两边真实那一次都没留会话文件；Claude Code 在 `~/.claude/projects` 下留了一个空目录（里面只有空的 `memory/`），`~/.claude.json` 没有新增项目条目。启动脚本每轮结束后删掉这个空目录。

令牌到期（90 天）或被吊销时，后台轮会失败，按决定九记缺口；本人在任一交互会话里重新登录 world 后，下一轮补送。

原先准备的退路（改由定时任务整理）暂不启用，留作令牌失效期间的手动补救：本人也可以在交互会话里显式调整理技能，用的是同一套提示词和工具。

### 决定四：组件替 world 把的关，挪到 world 服务端

组件在送出前用宿主的 `inspect` 拒掉越界结果（核查 12）。新设计里 Agent 直接调 MCP，没有中间人，这些关要在 world 接收时把（边界只在一处，任何客户端都过同一道关）。第二阶段给服务端加一个 PR，内容两项：

- 对本机采集的选择（`source_id` 以 `local-capture-` 开头），`world_app_sources_ingest` 拒掉缺 `occurred_at`、事实时刻晚于接收时刻、目标不在所选范围、所选目标有验收条目而 `value` 没以 `【<条目 id>】` 开头、带本机路径、像整段对话（两行以上角色前缀）的条目，拒绝原因沿用组件现在的 code。一批在一个事务里（核查 10），所以拒绝时在错误里列出是哪几条，后台轮把它们改交 null 或改好后重送整批。
- 加一个只读工具，按选择返回组件现在交给 Agent 的 `targets[]`（每个所选目标的 `ref`、`field_key`、验收条目、近期已记事实），取法照 `host.mjs` 现在的读取。这样 Agent 判断时看到的东西和现在一样，提炼规则不变（硬要求 5）。

放弃的东西：组件还会比对原文，拒掉原样带上 500 字以上原文的结果。服务端拿不到原文，这一条做不了，只能靠技能约束。

服务端改了要发版部署，插件才能用上。部署之前插件不切换（决定八）。

### 决定五：一份钩子配置，Mac 与 Windows 同一套逻辑

11/18 定由 ADR-0026 改：它的 PR 0 发版以后，钩子拉起的是 Go 程序，在那之前仍是本节的两份脚本。一份配置和 Claude Code 那一行的写法照旧，路径从 `hooks/capture.*` 改成 `bin/run.*`；Codex 的 `commandWindows` 改成直接调 exe；脱离进程改由程序自己起；两份脚本的测试改成一份 Go 测试在两种 runner 上跑。

只有三处按系统取值：数据目录、`claude`/`codex` 程序的位置、启动脚本的脱离方式（Mac `nohup … &`，Windows `Start-Process -WindowStyle Hidden`）。后台轮已经不带 shell（决定三），Codex 的沙箱参数不再需要按系统区分。

- Codex：`command` 跑 `sh "${PLUGIN_ROOT}/hooks/capture.sh" codex <事件>`，`commandWindows` 跑 `powershell.exe -NoProfile -ExecutionPolicy Bypass -File "${PLUGIN_ROOT}/hooks/capture.ps1" codex <事件>`。
- Claude Code：一条命令两边都能解析，`powershell.exe -NoProfile -ExecutionPolicy Bypass -File "${CLAUDE_PLUGIN_ROOT}/hooks/capture.ps1" claude <事件>; sh "${CLAUDE_PLUGIN_ROOT}/hooks/capture.sh" claude <事件>; exit 0`。Mac 上 `powershell.exe` 找不到，sh 那段干活（核查 5 实测）。Windows 上 PowerShell 那段干活。装了 Git Bash 的 Windows 会用 Git Bash 跑这一行，两段都会执行，所以 `capture.sh` 一开头看到 `uname` 是 MINGW 或 MSYS 就直接退出。
- 钩子本身只拉起启动脚本，马上返回，赶得上 SessionEnd 1 到 1.5 秒的时限（核查 3）。启动脚本读增量、排队，再按现在的规则（最早一条等了 30 分钟以上或会话结束）决定要不要起后台轮。
- 同一时间只跑一轮。锁是目录 `round.lock/`：Mac 上 `mkdir`，Windows 上 `New-Item -ItemType Directory`，两者都是要么建成、要么失败。启动脚本给后台轮设硬时限（具体时长是实现参数，由第二阶段自己定，例如 20 分钟），到点就结束它，所以锁比时限再老一截，就说明持锁的进程已经不在了，可以删掉重来。
- 同一组测试守两份脚本：同样的 stdin、同样的样例文件，比对产出的队列、位置文件和起轮决定。macOS runner 跑 sh 版，Windows runner 跑 PowerShell 版，仓库已有 `.github/workflows/world-capture-host.yml` 的两种 runner 可以照搬。

Windows 上有四件事只能在真机上核，第二阶段核完才能说两边一致：上面这一行在只有 PowerShell 的机器上能否运行（尤其是 Claude Code 退回 PowerShell 时有没有替换 `${CLAUDE_PLUGIN_ROOT}`）、执行策略、`Start-Process` 起的进程在钩子结束后是否还活着、Codex 的 `commandWindows` 实际效果。

### 决定六：Codex 的钩子信任，拆出一个很少更新的小插件

11/18 定由 ADR-0026 改：它的 PR 0 发版后，插件里的两份脚本换成四个二进制和包装。拆法不变，Codex 照样是任何文件变了就要重新信任，每发一版信任一次。

Codex 只要插件里任何一个文件变了，就要本人重新信任一次（核查 2）。`world` 插件经常发版（技能措辞、版本号），所以「首次安装后一次信任即可」做不到。办法是把采集拆成单独的插件 `world-capture`，只含钩子、两份脚本和后台轮提示词，和 `world` 放在同一个市场里。`world` 照常发版，不惊动信任；只有采集逻辑变了，Codex 才要再信任一次。Claude Code 不按内容哈希，但两边用同一个拆法，说明书和测试都只有一套。

- 同事因此要装两个插件：`world`（连接、技能）和 `world-capture`（采集）。一段安装说明里两条命令一起写。
- 安装说明里写清：Codex 装好后第一次开会话会弹「Hooks need review」，选信任；之后 `world-capture` 每次更新也会弹一次。不信任，Codex 的会话就不采集。
- 钩子没信任时它本身不运行，无从报告。所以由日进展的「只查漏」发现（决定十）：当天有 Codex 会话文件，却没有一个 Codex 的位置文件被更新过，就报「Codex 的采集钩子没在跑，多半是没信任」，并告诉本人在 Codex 里用 `/hooks` 处理。
- 不做的：安装脚本自己驱动 `codex app-server` 写信任记录。那等于替本人点了信任，绕开了 Codex 给本人的审核。

### 决定七：「开始采集」在对话里确认，每种 Agent 一项选择

同事在对话里说「开始采集 world 进展」，Agent 照 `world-sources` 的流程走 `world_app_sources_prepare`，列出要读的位置（只写文件夹名，例如「Claude Code 数据目录下的 projects 文件夹」「Codex 数据目录下的 sessions 文件夹，只读还没压缩的会话」）、从何时起、送到哪个公司、记到哪些 Task 和 Mission，本人在对话里明确同意后调 `world_app_sources_select`（`current_dialogue`）。成功后 Agent 把选择写进本机 `config.json`。在这之前，Agent 先核本机系统：Mac 低于 15 时照实说这台机器不支持采集，不建选择，免得 world 里留一项永远不送东西的选择（决定二）。

这推翻了组件的一条旧结论。组件 README 写的是「在 Agent 里确认的选择只覆盖 Agent 当时说要读的内容，不能拿来读整个会话目录」，所以组件只认窗口确认。新做法让对话确认覆盖整个文件夹的持续采集，靠的是确认原话把这一点写明。见「要本人定的」第 6 条。

每种 Agent、每台设备一项选择，`source_id` 沿用组件的 `local-capture-<种类>-<设备 id>`。登录照旧走插件的 world 连接（飞书一键或邮箱密码，ADR-0023 决定六），本需求不动登录。

### 决定八：迁移本人的选择，只换读的人，不换选择

本人的 `7fc5a7be…` 是在组件窗口确认的 Claude Code 选择。服务端不把选择绑在凭证上（核查 11），插件可以接着往这项选择里送。如果改成在对话里另建一项选择，幂等键里的选择 id 就变了，已送过的条目会作为新导入再进一次 world。所以沿用，本人 11/17 已定（「要本人定的」第 5 条）。

切换顺序，同一时间只有一方送：

1. 决定三的令牌一关已过；决定四的服务端 PR 已部署；`world-capture` 插件已装。
2. 确认组件已停止采集并退出，关掉「开机时在后台运行」。现在 `capture_enabled` 已是 false。
3. 插件一次性导入，组件目录只读不写：
   - 设备 id 取组件 `settings.json` 的 `device_id`，这样 `source_id` 和选择里记的一致（接收时会核）。
   - `source-7fc5a7be….json` 的 `progress.entries`（1125 条）进 `delivered/`。
   - `extraction-7fc5a7be….json` 的 1783 条定位进 `queue/`，原文按定位从 Claude Code 的记录文件重读；Claude Code 已经清掉的文件，对应条目报覆盖缺口。
   - 组件检查点 `files` 里记着的、和之后新出现的 Claude Code 记录文件，按决定一的规则补读一遍。组件停下以后结束的会话不会再有钩子，这一步把它们补上。这是唯一一次扫目录，Claude Code 的文件都是 `.jsonl`，不需要 zstd。
4. 插件看到组件的 `agent-channel.json` 存在（组件正在采集时才有）就不起后台轮。万一两边同时送了同一条，同内容由 world 幂等返回原导入，不同内容报冲突，不会写两次。
5. 组件尽快下线（「要本人定的」第 14 条），下线点写在「第二阶段的 PR 顺序」里。下线是指：本人在组件里断开（经 `/revoke` 吊销它那枚凭证、删钥匙串条目，见组件 README），关掉开机运行，卸掉程序，之后不再发组件的新版本。为了下线以后还能退回（回退做法见 `docs/world-capture-rollback.md`），下线时另守两条（已定，本人 11/17，原话「第 8 节其余 4 条都按建议」）：「卸掉程序」只指把 app 移出 `~/Applications/`，组件目录 `~/Library/Application Support/World Capture/` 留着，至少留到插件跑稳、本人说不会再退回为止，因为组件靠它的 `settings.json` 认出原选择，检查点没了就要全部重判；移走之前先把 `World Capture Internal Trial.app` 另存一份。删钥匙串条目照做，删的是钥匙串，不是这个目录。组件不为 Grok 留（第 8 条），也不为 pi 留到 pi 接上插件（第 14 条），pi 在那段时间不采集（第 15 条）。仓库里 `packages/world-capture-host/` 的代码在组件下线以后另开一个 PR 删，不和下线绑在一起（已定，本人 11/17，经开发主体转达，原话「都按建议」）；库 `packages/world-capture/` 作对照基准留着（决定二）。

这一步要本人在对话里明确同意才做；两份旧选择的检查点不迁，它们的选择已撤销。需求文件写的「约 2500 条」是 11/16 的数，之后组件的几轮整理处理掉一部分，11/17 读到的是 1783 条。

**Codex 这边。** 本人没有组件建的 Codex 选择，插件的 Codex 采集要在「开始采集」时新建一项（决定七），`source_id` 是 `local-capture-codex-<设备 id>`。本人现有的 `3663574a…` 不是采集用的选择，不沿用。开发主体只读查到它的情况：生效，来源 `siyi-codex-world-01a18172`（`work-increment/0.1`），11/01 在 Codex 对话里确认（`current_dialogue`），记到 1 个 Mission（`7885a696…`）。不沿用的理由：

- 来源身份对不上。服务端接收批次时要求批次的 `source_id` 等于选择里的 `source_id`，否则答 `SOURCE_SCOPE_MISMATCH`（读源码 `governed/world_app_sources_engine.py` 第 192 到 193 行）。插件送的是 `local-capture-codex-<设备 id>`；要往这项选择里送，就得冒用 11/01 那个 Agent 起的来源名。
- 确认范围对不上。决定七要求确认原话写明读整个文件夹、持续采集；这项选择是在 Codex 对话里为当时那项来源确认的，组件 README 对这类选择的结论正是「只覆盖 Agent 当时说要读的内容」，记录里也没有格式、目录和设备可核。它的原话、版本范围和历史区间本次没读。
- 沿用也省不掉重复。7fc5a7be 值得沿用，是因为组件用的条目身份和插件一样，world 能按幂等键认出已送过的条目（决定八开头）。11/01 那项里的条目身份是当时的 Agent 自己定的，和插件算出来的不会相同，沿用了也认不出。

新 Codex 选择按「不回补历史」（「要本人定的」第 10 条）从确认时刻起采，`3663574a…` 原样留着，不在迁移里撤销。Codex 采集开始前，本人要先在 Codex 里信任 `world-capture` 的钩子（决定六）。两项选择同时生效时，同一件 Codex 里的进展有可能经两条路各记一次，本人定为跑稳后撤，「跑稳」的标准和撤的步骤见「要本人定的」第 13 条。

### 决定九：后台轮起不来时，记缺口、下次补，不丢不重

启动脚本按退出码和输出把失败分类（找不到程序、账号或登录失效、world 工具不可用、网络、其他）写进 `rounds/`。条目留在队列，下一次钩子触发时再试；连续失败就把间隔加倍，最长 4 小时，避免每轮都撞同一个错误。登录类失败（账号或登录失效、world 没连上或没登录）不加倍（本人 2026-11-19 定）：最近一轮是登录类的，下一轮照旧隔 30 分钟，本人登录好以后最多半小时自动恢复；数连续失败的轮数时登录类的轮不算也不打断，别的失败照旧加倍。每一轮的 `rounds/` 记录写上下一轮最早几点，日进展的查漏照它报。下一轮成功时，用 `world_app_sources_report_run` 报 `extraction_pending` 和当时积压的条数。`report_run` 没有表示失败时段的字段（核查 10），时段只在本机 `rounds/` 里，日进展的查漏读它报给本人；本人定为首版不加这个字段，world 里看积压条数，放全员后不够再加（「要本人定的」第 12 条）。

不重：判断先落盘，重送用同一份内容；world 按四项幂等键返回原导入，报冲突的按已收读回（决定三）。不丢：原文已在队列里（决定一），不依赖原文件还在；上一轮报了却不存在的导入，下一轮开头退回队列。

不做跨 Agent 兜底：Claude Code 的条目不交给 Codex 判，沿用本人定的「原来源 Agent 在线提炼」。

### 决定十：日进展只留快照和查漏

已切换的人（`daily.json` 有 `capture_switch`，切换照旧要本人在对话里同意）：

- 不再从会话提四段事件。
- 日终的快照由日进展定时任务写：读当天采集记下的事件，按现有模板写各目标的状态快照（当前状态、进展、里程碑判定、风险与阻塞），不再重读会话。采集没有常驻进程，没有日终时刻可用，定时任务本来就在。现在 `check_only` 不写快照，这里要改。
- 飞书、`extra_sources`、当天会上定下的结论，采集接不住，留在日进展里照旧记事件。
- 查漏照旧，并加三项：读本机 `rounds/` 报后台轮的失败；报 Codex 钩子没在跑（决定六）；读本机 `unsupported.json` 报这台机器为什么不采集（决定二）。

采集不记讨论、计划和中间步骤，「关键问题与不确定性」「关键协同与待决事项」会变少。本人 11/17 定为接受：受阻和偏离已作为采集的事实进 world，快照的「风险与阻塞」从它们来；要别人回应的事用 `world-record` 主动记。见「要本人定的」第 7 条。

### 决定十一：覆盖面

Claude Code、Codex 走插件。pi 保留扩展方式，单独一个 PR 接同一个启动脚本（pi 跑在 Node 上，读取可以直接用库）。现在 pi 的后台轮是 `--no-mcp`，它能否在后台用上 world 的登录没核，这个 PR 要先照核查 9 的做法核一次。组件尽快下线，不为 pi 留到 pi 接上插件（「要本人定的」第 14 条），组件下线到 pi 接上插件之间，pi 不采集，记缺口，接上后不回补（第 15 条）。本人这台 Mac 上组件一次只采一个来源，当前选择是 Claude Code（`settings.json` 的 `source_format`），所以本人的 pi 会话现在本来就没在采；组件只在本人这台 Mac 上装过（本人 11/17 说明），没有同事用组件采 pi。Grok 没有钩子，插件覆盖不到；本人定为停掉 Grok 的采集，不为它留组件（「要本人定的」第 8 条）。切到插件以后不再采 Grok 的会话，Grok 里做的工作要用 `world-record` 在对话里主动记。第二阶段随之去掉 `world-source-extract` 技能格式表里 Grok 那一行（两种格式），「什么值得记」不变；库 `packages/world-capture/` 里的 Grok 适配器留着，跟库一起作对照基准，只在库的说明里记一句它已不再使用，不单独删（已定，本人 11/17，经开发主体转达，原话「都按建议」）。

## 要本人定的

本人 11/17 定了有建议的各条，都按建议定（经开发主体转达，原话「有建议的 8 条都按建议定」）。第 3 条由令牌核查定掉。第 8 条本人 11/17 另定（经开发主体转达，原话「停掉 Grok 采集」）。第 11 条本人 11/17 另定（经开发主体转达，原话「只支持 15 以上」）。第 14 条本人 11/17 另定（经开发主体转达，原话「尽快下线」）。第 13 条是 11/17 查到 Codex 现有选择后加的，本人当天定了（经开发主体转达，原话「跑稳后撤」）。第 15 条是定了第 14 条以后加的，本人当天选了 (a)（经开发主体转达，原话「(a) pi 先不采」）。第 12 条本人 11/17 另定（经开发主体转达，原话「首版不加」）。清单里的条目都已定。编号不改，正文按编号引用。

1. **读取怎么做。** 已定（本人 11/17）：移植成 sh 和 PowerShell、库当对照基准，不要求本机有 Node（决定二）。代价是不补 Codex 压缩历史、代码多两份。11/18 由 ADR-0026 改成一个 Go 程序（本人 11/18 定）。
2. **待提炼队列存不存最小原文。** 已定（本人 11/17）：存，送出后删（决定一）。否则 Codex 文件被压缩后，没整理完的条目读不回来。11/18 由 ADR-0025 改了「送出后删」：同一会话里判完的条目，原文多留到它后面 3 条都判完为止，给下一轮当前文（本人 11/18 确认）。
3. **令牌这一关核不过时，接不接受改由定时任务整理。** 11/17 已核过，两种后台轮都能用上本人的令牌，这条退路不启用（决定三最后一段）。
4. **Codex 钩子信任。** 已定（本人 11/17）：拆出 `world-capture` 小插件，同事装两个插件（决定六）。
5. **迁移。** 已定（本人 11/17）：沿用 `7fc5a7be…`（决定八）。切换那一步仍要本人在对话里明确同意才做。
6. **对话确认能否覆盖整个文件夹的持续采集。** 已定（本人 11/17）：能，确认原话写明（决定七）。组件 README 的旧结论由此作废。
7. **日进展。** 已定（本人 11/17）：快照由日进展定时任务写，飞书等来源留在日进展，两段变少接受（决定十）。
8. **Grok。** 已定（本人 11/17，经开发主体转达，原话「停掉 Grok 采集」）：停掉 Grok 的采集，不为它留组件（决定十一）。
9. **服务端改动。** 已定（本人 11/17）：给 world 服务加接收校验和一个读目标的工具，部署后插件才切换（决定四）。
10. **不回补历史。** 已定（本人 11/17）：新同事从确认时刻起采，不回补最近 7 个工作日（决定二）。
11. **macOS 14 及以下没有 `jq`。** 已定（本人 11/17，经开发主体转达，原话「只支持 15 以上」）：首版只支持 macOS 15 以上；更老的系统上钩子不采集，报缺口（决定二）。怎么报是起草时补写的四点：原因写进本机 `unsupported.json`（决定一的表）；这种机器没有运行回执，缺口只在本机和日进展里看得到（决定二）；日进展的查漏加第三项读它（决定十）；「开始采集」时低于 15 不建选择（决定七）。本人 11/17 过目，照写保留（经开发主体转达，原话「四点都照它写的留着」）。
12. **`report_run` 要不要加「失败时段」字段。** 已定（本人 11/17，经开发主体转达，原话「首版不加」）：首版不给 `report_run` 加失败时段字段；后台轮失败的时段只在本机 `rounds/`，由日进展查漏报给本人，world 里看积压条数；放全员后不够再加（决定九）。
13. **Codex 采集跑稳后，撤不撤 `3663574a…`。** 已定（本人 11/17，经开发主体转达，原话「跑稳后撤」）：插件的 Codex 采集跑稳后撤掉 `3663574a…`；真要撤的那次仍须本人在对话里明确同意（决定八「Codex 这边」）。撤销只停它之后的新写入，已有的事件和回执都留着。「跑稳」按下面的标准判断。这个标准是起草人补的，本人 11/17 过目，照写保留，几个数都不改（经开发主体转达，原话「照它写的」）：从新 Codex 选择建好那天起，连续 5 个工作日（按 `daily.json` 的 `work_calendar` 算）每一天都同时满足：
    - 当天有 Codex 会话的，本机 `rounds/` 里至少有一轮 Codex 后台轮退出码为 0，world 里新 Codex 选择当天至少有一条运行回执（`world_app_sources_runs`）。
    - 当天日进展的查漏没有报 Codex 的缺口：没有「Codex 钩子没在跑」，没有没补上的后台轮失败，Codex 队列里没有等了 24 小时以上的条目。
    - 没有本机对不上 world 的导入（决定三第 4 步记进 `rounds/` 的那类）。

    中间有一天不满足就从下一天重新数。满 5 天后，由 Agent 在对话里把这 5 天的情况摆给本人，本人同意了才撤。当天没有 Codex 会话的工作日算满足，但 5 天里至少要有 3 天真的有 Codex 会话，否则继续数。
14. **World Capture 组件什么时候下线。** 已定（本人 11/17，经开发主体转达，原话「尽快下线」）：组件尽快下线，不为 pi 留到 pi 接上插件（决定八第 5 步、决定十一）。下线点见「第二阶段的 PR 顺序」。需求文件原写「组件保留到插件版跑稳为止」，这一条按本人 11/17 的原话改了它。
15. **组件下线后、pi 接上插件前，pi 怎么办。** 已定（本人 11/17，经开发主体转达，原话「(a) pi 先不采」）：(a) 组件下线后、pi 接上插件之前，pi 不采集，记缺口；接上后按第 10 条不回补（决定十一）。代价照起草时写的：这段时间 pi 里的工作不进 world，只能由本人用 `world-record` 手动记；日进展的查漏现在只读 Codex 和 Claude Code 的会话，看不到 pi，这段缺口在查漏里报不出来。「pi 接同一个启动脚本」留在第 7 步，组件下线的条件不包括 pi。没选的是 (b)：把 pi 那一步挪到组件下线之前，pi 不断档，但下线要等它。

    查漏要不要为 pi 另加一项：已定（本人 11/17，经开发主体转达，原话「都按建议」）：不加。pi 接上插件（PR 顺序第 7 步）以后，pi 的后台轮失败会和其他 Agent 一样记进 `rounds/`，由查漏报出来（决定十）。

## 第二阶段的 PR 顺序

每个 PR 先写失败的测试；改完跑 `uv run pytest tests -q -m "not db"`、`uv run lint-imports` 和 `packages/world-capture*` 自己的测试。插件发版走 `scripts/publish_world_marketplace.py`，推送前问本人。

1. 先核令牌：两种 Agent 的后台轮在隔离 Runtime 上用登录后的令牌调一次只读工具，再在本人真实账号上做一次。11/17 已做，两种都通（核查 9）。
2. 服务端：本机采集选择的接收校验、读目标的工具（决定四）。
3. 插件：两份读取脚本和对照测试，macOS、Windows runner 都跑（决定一、二、五）。
4. 插件：拆出 `world-capture` 小插件，钩子、启动脚本、只带 world 工具的后台轮、判断落盘与失败补送（决定三、六、九）。
5. 插件：「开始采集」的对话确认与 `config.json`，迁移导入与单方送出的守卫（决定七、八）。
6. `world-daily`：快照与查漏改造（决定十）。现在的「切换到本机采集」会告诉本人切换后日终不再读飞书和 `extra_sources`，`check_only` 也不读它们；按决定十这些来源要留在日进展里，这一步一并改。查漏靠本机 Python，没有 Python 的机器上，决定十加的三项查漏都报不出来，照现在「没有 Python 时先用 `world-record`」的说法处理。
7. pi 接同一个启动脚本（决定十一）。第 15 条定为 (a)，这一步留在最后，不挡组件下线。

**组件下线点（「要本人定的」第 14 条「尽快」落在这里）。** 下面五条已定（本人 11/17，经开发主体转达，原话「都按建议」）：前四条是起草时写的，本人已过目；第五条是这次加的。 同时满足下面几条，组件就可以下线，不等第 6 步：组件不写日进展，日进展改造和组件去留无关。

- 第 2 步已部署，第 3 到 5 步已合并并随插件发版。
- 本人这台 Mac 上做完决定八的迁移。
- Claude Code 过了下面的验收，迁移进来的待提炼至少送出过一轮，没有冲突。
- 别的同事若也装了组件，各自迁完。已满足：组件只在本人这台 Mac 上装过，同事没装过，没有要迁的（本人 11/17 说明）。
- 回退做法写好、本人过目。做法在 `docs/world-capture-rollback.md`，回退时用的 `capture.sh export` 随 world-capture 0.1.4 发版；下线前要发出去。

Codex 不在下线条件里：本人没有组件建的 Codex 选择，组件下线不影响 Codex（决定八「Codex 这边」）。pi 也不在下线条件里（第 15 条定为 (a)）。下线以后插件出了问题，要退回只能重装组件、重新登录；Claude Code 的检查点和队列已在插件这边，所以回退做法要在下线之前写好，就是上面第五条，写在 `docs/world-capture-rollback.md`。

## 第二阶段要补的核查

这些在第一阶段没核，第二阶段在对应的 PR 里补上，核完才能据此下结论：

- Windows 真机上的四件事（决定五）：Claude Code 那一行钩子在只有 PowerShell 的机器上能否运行，含退回 PowerShell 时有没有替换 `${CLAUDE_PLUGIN_ROOT}`；执行策略；`Start-Process` 起的进程在钩子结束后是否还活着；Codex `commandWindows` 的实际效果。11/18 飞书管理员用 Go 探针在一台装了 Git Bash 的 AMD64 机器上核了：执行策略（`-ExecutionPolicy Bypass` 没被拦）、Codex `commandWindows`（只测了 SessionStart）；第一件只核了装了 Git Bash 的情形。剩下的见 ADR-0026「这改了什么」。
- 两种 Agent 每轮结束的 Stop 钩子（核查 1 到 3）：隔离配置没登录，只测到了开始和结束。
- 交互会话里，接受文件夹信任框之后，这次会话的 SessionStart 会不会补跑（核查 1）。
- Codex 闲置多久把会话压成 `.jsonl.zst`（决定一）。
- pi 的后台轮能否用上 world 的令牌（决定十一），在 PR 顺序第 7 步之前照核查 9 的做法核。

「别的同事有没有装组件、有没有用它采 pi」原列在这里，本人 11/17 说明组件只在本人这台 Mac 上装过，已从清单拿掉（组件下线点第四条随之满足）。

验收（硬要求 1）：在一个与仓库无关的新目录分别新开 Claude Code、Codex 会话，结束后本机 `~/.tkos-world/capture/` 里能看到这轮的待提炼或已送出记录。Mac 和 Windows 各做一遍；Windows 没在真机上做过之前，不说两边一致。
