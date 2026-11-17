# world-capture 插件的测试

插件本身在 `plugins/world-capture/`；测试放在这里，不随插件发布（Codex 按插件里每个文件的内容决定要不要本人重新信任钩子，测试改了不该惊动它）。

- `capture.test.mjs`：读取的对照测试。同一组样例分别交给 Node 库（`packages/world-capture`）和启动脚本，要求条目逐字相同。
- `round.test.mjs`：后台轮。`harness.mjs` 搭一个隔离的本机（状态目录、装好的 world 插件、PATH 上的替身 claude / codex），`stub-cli.mjs` 是替身：记下每次被调用时的命令行、环境、工作目录和标准输入，按场景扮演模型和 world，输出与真 CLI 同形的事件流（形状照 claude 2.1.317 的 `stream-json`、codex-cli 0.167.0 的 `exec --json` 对着本机替身服务实测的输出）。不连网络，不用真的 claude、codex。
- `start.test.mjs`：「开始采集」与迁移的三个子命令（`check`、`enable`、`import`）、回退到组件的 `export`（写过的检查点再交给库读，核只剩没进过 world 的待提炼），以及组件还在采集时钩子只排队、不起后台轮。选择记录是照服务端 `selection_view` 的形状合成的；迁移用的组件状态（检查点、待提炼）由库本身对合成的会话文件算出来，再写成组件 `settings.json`、`source-<选择>.json`、`extraction-<选择>.json` 的格式。
- `fixtures.mjs`：按字节拼出来的会话样例，内容全部是编造的。

```sh
node --test --test-reporter=spec tests/world-capture/capture.test.mjs tests/world-capture/round.test.mjs tests/world-capture/start.test.mjs
```

测试按系统挑脚本：macOS 上跑 `capture.sh`，Windows 上跑 `powershell.exe -File capture.ps1`。CI 是 `.github/workflows/world-capture-plugin.yml`，在 `macos-15` 和 `windows-2025` 上跑同一组测试。

两份脚本的读取规则逐条照 `packages/world-capture` 的 `adapters.mjs`（`claude`、`codex` 两种解析）、`index.mjs`（逐行读取、条目身份、历史过滤）和 `contract.mjs`（`utc`、`before`）。库是对照基准，规则改动先改库。

## 与库不同的地方

在每轮结束（Stop、SessionEnd）读增量时，结果与库一次读完整个文件逐字相同，测试逐个样例核这一条。下面这些情况不同，测试也按这里写的行为核。

| 情况 | 库 | 启动脚本 |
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

两份脚本各自的近似：

- sh 版：jq 不收孤立代理项的 `\u` 转义。这样的行先把转义换成 U+10FFFF 再读，由这一行出的条目原文里有 U+10FFFF 才判为不合法。原文本来就含 U+10FFFF、同一行别处又有孤立代理项时会误判。
- sh 版：jq 收 `nan`、`NaN` 这类 JSON.parse 不收的字面量。
- ps1 版：`JavaScriptSerializer` 收单引号字符串、不加引号的键、字符串里的原始制表符和回车，还会把 `"\/Date(…)\/"` 这种字符串转成日期。前三种 JSON.parse 不收；最后一种会让那一块不再是字符串。
- 两份：条目 id 里的数字只保证整数与 JS 的写法相同，小数和指数写法可能不同。真实会话的条目 id 都是字符串。

Claude Code 和 Codex 写的会话文件不会出现这些写法，这里记下是为了说清边界。

## 性能

钩子本身只做检查和拉起进程，本机（macOS 27、Apple 芯片）连跑 10 次是 31 到 44 毫秒，含 Node 起 sh 的开销。读增量在脱离的进程里：一份 14 轮的样例从头读完约 150 毫秒，大部分是十来次进程启动。长文本的成本在 jq 手写的 JSON 转义上，每个要转义的字符约 20 微秒（jq 的 `split`/`join`）：样例 `claude-long` 里一段 96 万字符、含 18 万个引号和换行的请求，加一段 30 万字符、含 12 万个要转义字符的答复，转义这一步约 6.5 秒。

同一个会话文件有两个进程同时读时，两边算出的条目和位置相同，后写的覆盖先写的，结果不变，所以不加锁。
