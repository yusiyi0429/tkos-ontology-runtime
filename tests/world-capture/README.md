# world-capture 插件的测试

插件本身在 `plugins/world-capture/`；测试放在这里，不随插件发布（Codex 按插件里每个文件的内容决定要不要本人重新信任钩子，测试改了不该惊动它）。

- `capture.test.mjs`：读取的对照测试。同一组样例分别交给 Node 库（`packages/world-capture`）和启动程序，要求条目逐字相同。
- `round.test.mjs`：后台轮。`harness.mjs` 搭一个隔离的本机（状态目录、装好的 world 插件、PATH 上的替身 claude / codex），`stub-cli.mjs` 是替身：记下每次被调用时的命令行、环境、工作目录和标准输入，按场景扮演模型和 world（准备、不带工具的判断、送出、回执四种调用；场景的 `crash` 让含某段字的那批判断调用中途退出（退出码 1，标准错误里回显那条候选的原文），`hang` 让含某段字的那批判断一直不答，`slow` 让某种调用先等几秒再答，`fail` 的 `busy` 扮演模型服务过载或限流；判断调用失败后的探针在替身看来也是一次判断，这一批只有一条内置的候选；回执之后不带工具的那次是每周复核，按场景的 `audit` 那一份判，开始时记下 `delivered/`、队列、`results/` 和替身 world，测试拿它核复核什么都没写；判断那次从提示词里解出时区、目标、本轮已交出的结论和按会话分组的这一批），输出与真 CLI 同形的事件流；claude 连 world 的那几次是 stream-json 输入，替身先答 `initialize`、`mcp_status`（world 的状态按场景的 `mcp` 给，`silent`、`error`、`exit` 扮演预检出错），收到用户消息才当提示词照常跑（形状照 claude 2.1.317 的 `stream-json`、codex-cli 0.167.0 的 `exec --json` 对着本机替身服务实测的输出）。不连网络，不用真的 claude、codex。
- `start.test.mjs`：「开始采集」与迁移的三个子命令（`check`、`enable`、`import`）、回退到组件的 `export`（写过的检查点再交给库读，核只剩没进过 world 的待提炼），以及组件还在采集时钩子只排队、不起后台轮。选择记录是照服务端 `selection_view` 的形状合成的；迁移用的组件状态（检查点、待提炼）由库本身对合成的会话文件算出来，再写成组件 `settings.json`、`source-<选择>.json`、`extraction-<选择>.json` 的格式。
- `fixtures.mjs`：按字节拼出来的会话样例，内容全部是编造的。

```sh
sh plugins/world-capture/launcher/build.sh   # 改了 Go 源码先重编；bin/ 下的二进制随仓库提交，CI 核对重编的和提交的相同
node --test --test-reporter=spec tests/world-capture/capture.test.mjs tests/world-capture/round.test.mjs tests/world-capture/start.test.mjs
```

测试经 `bin/` 的包装调启动程序：macOS 上 `sh bin/run.sh`，Windows 上 `powershell.exe -File bin/run.ps1`。CI 是 `.github/workflows/world-capture-plugin.yml`，在 `macos-15` 和 `windows-2025` 上编出四个二进制、跑同一组测试。

启动程序的读取规则逐条照 `packages/world-capture` 的 `adapters.mjs`（`claude`、`codex` 两种解析）、`index.mjs`（逐行读取、条目身份、历史过滤）和 `contract.mjs`（`utc`、`before`）。库是对照基准，规则改动先改库。

## 与库不同的地方

在每轮结束（Stop、SessionEnd）读增量时，结果与库一次读完整个文件逐字相同，测试逐个样例核这一条。下面这些情况不同，测试也按这里写的行为核。

| 情况 | 库 | 启动程序 |
| --- | --- | --- |
| 增量边界落在一轮中间 | 一次读完只取这一轮最后的答复 | 边界上那一刻的中间答复也入队。一般地说，结果是库在每个边界上各读一次的并集 |
| Codex 文件中途换成更高优先级的表示（例如升级后续写同一会话） | 整份文件只取最高优先级 | 换之前的轮次已按当时的优先级入队，留着 |
| Codex 后来又出现一条 `session_meta` | 所有条目用最后一条的会话 id 和子 Agent 标记 | 只影响之后读到的条目 |
| 有读不出的行（JSON 坏、UTF-8 不合法、Claude 的 content 形状不对） | 整份文件不交，记缺口 | 只跳过这一行，记 `parse_failed`，其余照常 |
| 条目原文含孤立代理项 | 整份文件不交 | 只丢这一条，记 `text_not_well_formed` |
| 末行是完整的 JSON 但还没有换行 | 当作最后一行读进来 | 等换行写出来再读 |
| 条目没有可用时刻 | 记 `time_unknown` 缺口，不交提炼 | 不入队，只在位置文件里计数 |
| 条目时刻晚于读的时刻 | 留到时刻过了再交 | 照常入队，送不送由后台轮定 |
| 选择的历史区间有终点（`history.to`） | 过滤 | 不支持，`config.json` 没有终点 |
| `.jsonl.zst`、`archived_sessions` | 读 | 不读（ADR 决定二） |

启动程序读会话文件的一行照 JSON.parse：孤立代理项（高低都算）留在原文里，含它的条目丢掉、记 `text_not_well_formed`，同库的 `isWellFormed`；条目 id 里的孤立代理项按 Node 的 UTF-8 编码换成 U+FFFD 再算摘要；条目 id 里的数字按 JS 的写法拼。会话文件以外的 JSON（本机状态、组件的文件、选择记录、CLI 的事件流）照 jq 1.7.1 读和写。

0.2.0 之后启动程序有意改了的行为（0.1.7 的旧脚本不跟着改，也不再和它逐字节对照）：

- 不采 Claude 的续接摘要，即以 `This session is being continued from a previous conversation` 开头的用户消息（ADR-0025 决定二）。库同样不采。
- 队列条目多了 `session`（位置文件的 key）和 `line`（在会话文件里的行号）；位置文件在 `SessionEnd` 读过时记 `ended_at`，`SessionStart`（会话恢复）读过时去掉它（ADR-0025「前后文从哪来」）。库没有这几项，`capture.test.mjs` 比对条目时先去掉它们。
- 后台轮先准备、再过规则、再按会话分组做不带工具的判断：每批最多 30 条候选，候选原文合计最多 6 万字，这 6 万字只算候选；前后文另算，每条最多 1500 字。`screen_short` 打开时挡下用户消息和短答复（`screened`），挡下的要等同一会话里它前面的候选和它后面那条候选都判完才落地。判完或落地的条目进前文存放，留按行号的最后 3 条，加上队列里还没判完的条目前面紧挨着的 3 条；队列里没有这个会话的条目了、会话结束或 24 小时没动过就删掉。候选等有了后文才可判，起轮也看有没有可判的候选或可以落地的挡下条目；有一批答坏的轮，两轮的间隔按失败算。没判成的候选（整批答坏、漏判）在 `results/` 记进 `judge_failures`，下一轮单独成一批（只和别的候选一起整批答坏过一次的先整批再判一次），单独判满 3 次按 null 落盘（`dropped` 为 `judge_failed`）。`delivered/` 的行照抄队列条目的 `session`、`line`（ADR-0025 决定一、五、六）。
- 每周复核（ADR-0025 决定四）：一轮末尾，准备成功、没失败、剩下一半时间、离上一次复核完成满 7 天，就从 `delivered/` 最近 7 天的 `screened` 和 `null` 两类里各随机抽最多 30 条，按 `session` 找到会话文件、照读增量的规则重读、按 `item_id` 和 `item_version` 找回原文和前后各 3 条，照判断的调法重判（目标用准备时放宽 `since` 读到的全量 `recorded`，判断那一步只用原 `since` 以来的；带上这一轮已交出的结论），交回的照判断的规则核：合规、带时刻的非 null 是分歧，记进 `audits/<格式>/<UTC 日期>.json`，不合规的只计 `invalid`、不留内容，`rounds/` 那一轮记 `audit`。`audits/` 建不了就不调用；判了几批才没时间的照样写，记 `partial`（替身的 `audit.hang` 让含某段字的那批一直不答）。不写 world，不改 `delivered/`、队列、`results/`。做法与文件格式见插件 README 的「每周复核」。`harness.mjs` 的 `sandbox` 缺省给两种格式各放一份刚做完的复核，别的后台轮测试不会顺带起复核；复核的测试用 `audited: false` 或自己放。
- 两轮的间隔：登录类失败（`login_invalid`、`world_unavailable`）不翻倍，最近一轮是登录类的照旧隔 30 分钟；数连续失败轮数时跳过登录类的轮，别的失败照旧翻倍、最长 4 小时（本人 2026-11-19 定）。每份 `rounds/` 记录多了 `next_round_at`（同一个 `gate` 算的下一轮最早时刻），日进展的查漏照它报。

## 性能

钩子本身只做检查和拉起进程。本机（macOS 27、Apple 芯片，11/18）从 Node 起 `sh bin/run.sh` 连跑 10 次是 20 到 29 毫秒，0.1.6 的 `capture.sh` 是 35 到 58 毫秒；其中 `sw_vers` 要起一次进程。读增量在脱离的进程里：样例 `claude-pending` 从头读完约 25 毫秒（`capture.sh` 约 200 毫秒，大部分是十来次进程启动）；样例 `claude-long`（一段 96 万字符、含 18 万个引号和换行的请求，加一段 30 万字符、含 12 万个要转义字符的答复）约 49 毫秒，`capture.sh` 约 7.3 秒，花在 jq 手写的 JSON 转义上。

同一个会话文件有两个进程同时读时，两边算出的条目和位置相同，后写的覆盖先写的，结果不变，所以不加锁。
