# world-capture 插件的测试

插件本身在 `plugins/world-capture/`；测试放在这里，不随插件发布（Codex 按插件里每个文件的内容决定要不要本人重新信任钩子，测试改了不该惊动它）。

- `capture.test.mjs`：读取的对照测试。同一组样例分别交给 Node 库（`packages/world-capture`）和启动程序，要求条目逐字相同。
- `round.test.mjs`：后台轮。`harness.mjs` 搭一个隔离的本机（状态目录、装好的 world 插件、PATH 上的替身 claude / codex），`stub-cli.mjs` 是替身：记下每次被调用时的命令行、环境、工作目录和标准输入，按场景扮演模型和 world，输出与真 CLI 同形的事件流（形状照 claude 2.1.317 的 `stream-json`、codex-cli 0.167.0 的 `exec --json` 对着本机替身服务实测的输出）。不连网络，不用真的 claude、codex。
- `start.test.mjs`：「开始采集」与迁移的三个子命令（`check`、`enable`、`import`）、回退到组件的 `export`（写过的检查点再交给库读，核只剩没进过 world 的待提炼），以及组件还在采集时钩子只排队、不起后台轮。选择记录是照服务端 `selection_view` 的形状合成的；迁移用的组件状态（检查点、待提炼）由库本身对合成的会话文件算出来，再写成组件 `settings.json`、`source-<选择>.json`、`extraction-<选择>.json` 的格式。
- `fixtures.mjs`：按字节拼出来的会话样例，内容全部是编造的。
- `parity.mjs`：对照 0.1.7 的 `capture.sh`。跑一遍上面三组测试，每一次钩子和子命令都由 `harness.mjs` 的 `parityCall` 从同一个沙箱状态起，先跑 `capture.sh`、再把沙箱换回跑之前的那一份跑 Go 程序，逐字节比两边的退出码、输出和沙箱里的每个文件（替身 CLI 记下的命令行、环境和提示词也在里面）；测试按 Go 的结果往下走。只在 Mac 上跑。

```sh
sh plugins/world-capture/launcher/build.sh   # 改了 Go 源码先重编；bin/ 下的二进制随仓库提交，CI 核对重编的和提交的相同
node --test --test-reporter=spec tests/world-capture/capture.test.mjs tests/world-capture/round.test.mjs tests/world-capture/start.test.mjs
node tests/world-capture/parity.mjs           # Mac：与 capture.sh 逐字节对照
```

测试经 `bin/` 的包装调启动程序：macOS 上 `sh bin/run.sh`，Windows 上 `powershell.exe -File bin/run.ps1`。设 `TKOS_CAPTURE_IMPL=sh`（或 Windows 上 `ps1`）改跑 0.1.7 的旧脚本。CI 是 `.github/workflows/world-capture-plugin.yml`，在 `macos-15` 和 `windows-2025` 上编出四个二进制、跑同一组测试，Mac 上另跑对照。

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

启动程序读会话文件的一行照 JSON.parse：孤立代理项（高低都算）留在原文里，含它的条目丢掉、记 `text_not_well_formed`，同库的 `isWellFormed`；条目 id 里的孤立代理项按 Node 的 UTF-8 编码换成 U+FFFD 再算摘要；条目 id 里的数字按 JS 的写法拼。会话文件以外的 JSON（本机状态、组件的文件、选择记录、CLI 的事件流）照 jq 1.7.1 读和写，与 `capture.sh` 逐字节相同。

0.1.7 的两份脚本各自的近似（`parity.mjs` 碰到这几种时按「本来就不同」列出，不算失败）：

- sh 版：jq 不收孤立高代理项的 `\u` 转义。这样的行先把转义换成 U+10FFFF 再读，由这一行出的条目原文里有 U+10FFFF 才判为不合法，条目 id 里的则按 U+10FFFF 算摘要、和库对不上。孤立的低代理项 jq 换成 U+FFFD 照收，含它的原文不丢。
- sh 版：jq 读 JSON 有深度上限（开一个数组或对象时栈里已有 256 格就读不出，数组占 1 格，对象读值时占 2 格），超过的会话行记 `parse_failed`；JSON.parse 没有这个上限。启动程序读会话行照 JSON.parse，读别的 JSON 照 jq 的上限。
- sh 版：jq 收 `nan`、`NaN`、`01` 这类 JSON.parse 不收的字面量；jq 1.7.1 的 `-R` 在读缓冲的边界上会把长行里的多字节字符切坏、换成 U+FFFD（capture.sh 读 CLI 事件流用的就是它）。启动程序没有这两条。
- ps1 版：`JavaScriptSerializer` 收单引号字符串、不加引号的键、字符串里的原始制表符和回车，还会把 `"\/Date(…)\/"` 这种字符串转成日期；它的深度上限是 1000（`RecursionLimit`），启动程序在 Windows 上读会话行以外的 JSON 也照 jq 的上限。
- 两份：条目 id 里的数字只保证整数与 JS 的写法相同。

Claude Code 和 Codex 写的会话文件不会出现这些写法，这里记下是为了说清边界。

0.2.0 之后启动程序有意改了的行为，旧脚本不跟着改，`parity.mjs` 碰到时同样按「本来就不同」列出：

- 不采 Claude 的续接摘要，即以 `This session is being continued from a previous conversation` 开头的用户消息（ADR-0025 决定二）。库同样不采。

## 性能

钩子本身只做检查和拉起进程。本机（macOS 27、Apple 芯片，11/18）从 Node 起 `sh bin/run.sh` 连跑 10 次是 20 到 29 毫秒，0.1.6 的 `capture.sh` 是 35 到 58 毫秒；其中 `sw_vers` 要起一次进程。读增量在脱离的进程里：样例 `claude-pending` 从头读完约 25 毫秒（`capture.sh` 约 200 毫秒，大部分是十来次进程启动）；样例 `claude-long`（一段 96 万字符、含 18 万个引号和换行的请求，加一段 30 万字符、含 12 万个要转义字符的答复）约 49 毫秒，`capture.sh` 约 7.3 秒，花在 jq 手写的 JSON 转义上。

同一个会话文件有两个进程同时读时，两边算出的条目和位置相同，后写的覆盖先写的，结果不变，所以不加锁。
