---
status: accepted
date: 2026-11-18
---

# World Capture 启动脚本改用 Go 写

已接受。本人 11/18 看完 Windows 实测后定了用 Go，原话「定用 Go」。这改了 ADR-0024 决定二：读取规则和后台轮不再写成 sh 加 jq、PowerShell 两份，改成一个 Go 程序，按平台编好，随插件一起发。ADR-0025 第一阶段的 PR 照本文用 Go 写。本人定的只有「用 Go」这一件。决定二到四的细节、「第一阶段的顺序」和「没定的」都是起草时补的，本人没逐条看过，评审 PR 时可以改。

本文只管 world-capture 插件。world 插件的连接和技能都不动，例外是 `world-capture-start` 技能里调启动脚本的那几行，见决定一。`world-daily` 的 Python 也不动。名词沿用 ADR-0024：钩子、启动脚本、后台轮。

## 为什么改

ADR-0024 选 sh 和 PowerShell，是因为每台机器上都有它们，别的运行环境都不保证有（ADR-0024 核查 7）。代价当时也写了：读取规则、条目身份、后台轮的逻辑要写两份，各自守测试；Mac 还得是 15 以上才有 `/usr/bin/jq`。现行 0.1.6 已经是两套。sh 这套是 `capture.sh` 811 行，加三份 jq 合计 871 行，共 1682 行；PowerShell 这套是 `capture.ps1` 2641 行。

ADR-0025 第一阶段还要往里加不少东西：准备调用、规则、按会话分组的批、前后文的保留与可判时机、同一轮去重、每周复核从会话文件重读。每样都要写两遍，工作量翻倍，两份对不齐的风险也跟着涨。

Go 编出来是单个可执行文件，机器上不用装任何运行环境，所以硬要求 2（不引入额外运行环境）仍然守得住：二进制随插件发，同事不用另装东西。

## 实测

测的是一个探针程序，不是正式的启动脚本。它只读钩子交来的 stdin，往临时目录记一行日志。为了让体积接近正式程序，源码里还特意引用了 `net/http`、`os/exec`，但从不调用。

Mac（本机，11/18）：

- 插件从 Claude Code 的插件市场装、Codex 从 git 克隆装，两边二进制的可执行位都在。文件只多了 `com.apple.provenance`，没有 `com.apple.quarantine`，钩子能直接拉起。darwin/arm64 的二进制由链接器自动做了 ad-hoc 签名。
- 在 Mac 上，起一次探针程序约 5.8 毫秒，起一次 jq 约 3.2 毫秒。
- 探针的四个目标（darwin、windows 各 amd64、arm64）每个 4.2 到 4.6 MB，合计约 17 MB。正式程序多大，要编出来才知道。
- 用 Go 1.27.3、`CGO_ENABLED=0`、`-trimpath -ldflags="-s -w"` 编，重编出的哈希一致。
- 版本串要按 JS 的规则手写序列化。`json.Marshal` 会转义 `<`、`>`、`&`、U+2028 和 U+2029。本机 4088 条条目里，有 378 条的版本串跟库对不上。

Windows（飞书管理员，11/18）：机器是 AMD64，装了 Git 2.54（带 Git Bash），Claude Code 和 Codex 都装了。测试插件放在公开仓库 `example-org/world-go-probe`，测完已删（本人 11/18 14:09 让删）。

- **Claude Code**：用 `claude -p` 跑一次会话，SessionStart、SessionEnd 都经决定二那一行钩子拉起了程序。每轮结束的 Stop 钩子没测。
- **Codex**：用 `codex exec` 跑。探针只配了 SessionStart，`commandWindows` 里直接调 exe、经 `run.ps1` 调，两种写法都拉起了。Stop、SessionEnd 都没测。
- **stdin**：经 `run.ps1`（`& "…\hook-windows-$arch.exe" @args`）调时，程序直接继承钩子的 stdin，JSON 解析正常。另放了一路对照，PowerShell 先读完 stdin，再用管道交给程序。这一路每次多 5 字节，解析失败。推断多出来的是 PowerShell 5.1 管道加的 BOM 和换行，没核。
- **拦截**：没有弹出 Defender 或 SmartScreen 的提示。测试前后 Defender 的检测记录数不变，两边的事件日志都是空的。git 克隆下来的 exe 没有 `Zone.Identifier`，SmartScreen 本来就不查它。
- **执行策略**：用 `-ExecutionPolicy Bypass`，在这台机器上没被拦。这台的策略设置没有记下来；用组策略设了执行策略的机器上，这个参数不生效。
- **耗时**：日志里的耗时只算程序内部，不含 PowerShell 启动。钩子从触发到返回一共要多久，没量。
- **重编**：用 Go 1.27.3 重编，哈希和仓库里的一致，前提是源码按 LF 编。Windows 上的 Git 默认把 `*.go`、`go.mod` 转成 CRLF，直接编出来哈希对不上。

## 决定

1. **启动脚本是一个 Go 程序。**
   - 它取代 `plugins/world-capture/hooks/` 下的 `capture.sh`、`capture.jq`、`round.jq`、`setup.jq` 和 `capture.ps1`。
   - 照旧不变的有：钩子事件，本机文件布局（ADR-0024 决定一的表），后台轮的调法和提示词，条目身份算法，world 的把关。
   - `check`、`enable`、`import`、`export` 四个子命令也照旧：参数、标准输出上的那一行 JSON、拒绝时退出码 1，都不变。world 插件 `world-capture-start` 技能里调它们的写法，和 `docs/world-capture-rollback.md` 里的 `export`，换成调新的包装。
   - `round-prompt.md` 留着，由程序当数据文件读。
2. **钩子只是一层薄包装。** 包装只挑平台和架构，然后把参数原样交给二进制，把退出码原样交回。stdin 不经包装的手。
   - Claude Code 照 ADR-0024 决定五写成一行：`powershell.exe -NoProfile -ExecutionPolicy Bypass -File "${CLAUDE_PLUGIN_ROOT}/bin/run.ps1" claude <事件>; sh "${CLAUDE_PLUGIN_ROOT}/bin/run.sh" claude <事件>; exit 0`。钩子末尾的 `exit 0` 照旧。子命令不经这一行，退出码要能传回给调它的 Agent。
   - Codex 的 `command` 用 `run.sh`。`commandWindows` 本来就在 PowerShell 里跑，所以直接调 exe（探针验证过这种写法能拉起），不再起第二个 PowerShell。Codex 的 SessionEnd 默认只给 1 秒（最多 3 秒），而且强制同步（ADR-0024 核查 3），这一点要紧。挑架构的写法 PR 0 定。
   - `run.ps1` 用 `& exe @args` 调程序，不先读 stdin 再用管道转交。
   - `run.sh` 先看 `uname -s` 是不是 Darwin，不是就直接退出，所以 Windows 上 Git Bash 跑这一行时，sh 那段什么都不做。探针在 Windows 上的 sh 那段也没留日志，但那是因为探针只带了 darwin/arm64 的二进制，不能算验证过。
3. **库仍是对照基准，移植从两份变一份。**
   - `packages/world-capture/` 不删。CI 用库的 `tests/fixtures` 加新构造的边界样例，要求 Node 库和 Go 程序产出的条目、`item_id`、`item_version` 逐字节相同。
   - Go 的测试在 macOS 和 Windows runner 上各跑一遍，沿用 `.github/workflows/world-capture-plugin.yml` 里已有的 `macos-15`、`windows-2025`。
   - 版本串按 JS 的规则手写序列化，不用 `json.Marshal`。读的那一边也可能对不上：推断 Go 解码时会把孤立的代理项换成 U+FFFD，Node 会保留。所以边界样例要带上这类字符。
4. **构建钉死，谁都能重编核对。**
   - Go 版本经 mise 钉在 1.27.3。编的时候用 `CGO_ENABLED=0`、`-trimpath -ldflags="-s -w"`，只用标准库。
   - 每次发版记下四个二进制的 SHA-256。
   - 四个二进制也提交进私有仓库（本人 11/18 定）。公开插件仓库的树就仍和 `main:plugins` 是同一个 sha，发版脚本照旧按这一点核对，不用改。改了 Go 源码要重编、和二进制一起提交；CI 在两种 runner 上重编，要和提交的逐字节相同。代价是每改一次 Go，私有仓库历史多十几 MB。
   - `.gitattributes` 把 `*.go`、`go.mod`、`go.sum`、`*.sh` 固定为 LF，二进制标成 binary。

## 这改了什么

- **ADR-0024 决定二**：两份移植改成一个 Go 程序。决定二里「首版只支持 macOS 15 以上」的理由是 jq，Go 程序不用 jq，这条理由就没了。PR 0 核过，Go 1.27 最低要 macOS 13 Ventura，编出的 Mac 二进制也标的 13.0；本人 11/18 定照旧只支持 15 以上，13、14 没有真机测过。以后要放宽，受影响的有三处：「要本人定的」第 11 条，决定七的「Mac 低于 15 不建选择」，`unsupported.json` 里写的原因。
- **ADR-0024 决定五**：PR 0 发版以后，钩子拉起的才是 Go 程序；在那之前跑的仍是 0.1.6 的脚本。
  - 一份钩子配置和 Claude Code 那一行的写法照旧，路径从 `hooks/capture.*` 改成 `bin/run.*`。Codex 的 `commandWindows` 改成直接调 exe（见决定二）。
  - 脱离方式原来是 Mac `nohup … &`、Windows `Start-Process -WindowStyle Hidden`，改成由 Go 程序自己起脱离的子进程。
  - 「同一组测试守两份脚本」改成一份 Go 测试，在两种 runner 上跑。
- **ADR-0024 决定六**：`world-capture` 插件原来只含钩子、两份脚本和后台轮提示词，现在两份脚本换成四个二进制和包装。Codex 照样是插件里任何文件变了就要本人重新信任，插件每发一版版本号都变，所以照旧每版信任一次。Go 代码、Go 版本和编译参数都不改时，二进制不变，公开仓库的历史里也不会多一份。
- **ADR-0024「第二阶段要补的核查」**：Windows 那四件事，这次在一台装了 Git Bash 的 AMD64 机器上核了：
  - 执行策略：在这台机器上没被拦；
  - Codex 的 `commandWindows`：只测了 SessionStart，能跑；
  - Claude Code 那一行：只核了装了 Git Bash 的情形。

  还剩一件半：只有 PowerShell、没装 Git Bash 的机器上那一行能不能跑，包括退回 PowerShell 时 `${CLAUDE_PLUGIN_ROOT}` 有没有替换；脱离的后台进程在钩子结束后是否还活着。
- **ADR-0025**：第一阶段的 PR 用 Go 写，验收里的「两份脚本的测试」改成 Go 程序的测试。

## 第一阶段的顺序

在 ADR-0025 的四个 PR 前面加一个 PR 0：把 0.1.6 的行为原样移植成 Go，行为一点不改。它的验收是三条：

- 同样的 stdin、样例文件和队列状态下，Go 程序产出的队列、位置文件、`results/`、`delivered/`、起轮决定、提示词和四个子命令的返回，都与现行 `capture.sh` 逐字节相同；
- 条目身份与库逐字节相同；
- Mac、Windows 真机上各跑通一整轮。

PR 0 合并后，ADR-0025 的 PR 1 到 4 直接改 Go 程序，不再碰 sh 和 PowerShell。旧脚本等 Go 版发出、跑稳一周以后，另开一个 PR 删。

## 没定的

- **还要真机核的。**
  - Windows 上：上一节剩下的一件半；四个二进制都在、`run.sh` 可能被转成 CRLF 时，Git Bash 跑 sh 那段是否真的什么都不做；钩子从触发到返回的总耗时，特别是 Codex 的 SessionEnd；两种 Agent 的 Stop、Codex 的 SessionEnd 能不能拉起程序；Windows ARM64。
  - Mac 上：用 Go 起脱离进程也没核过，探针只记日志，没起子进程。
  - PR 0 做完后，请飞书管理员用正式版在 Windows 上再测一次。
- **补读 Codex 已压缩的会话。** 程序要是能自己解 zstd，以后就可以补读 Codex 已压缩的会话，也就是 ADR-0024 放弃的那一条。Go 1.27 的标准库有没有公开的 zstd 解码，没核；没有的话，要引第三方库，就要在「只用标准库」上开例外。本文不定。
- **`world-daily` 的 Python 以后并不并进同一个程序。** 本文不定。

## 代价

- 插件多出四个二进制，探针的大小是合计约 17 MB。每发一个改到 Go 代码的版本，公开仓库历史就多一份，装插件时克隆的体积跟着涨。
- exe 没有代码签名。现在两种 Agent 都用 git 克隆装插件，exe 不带「来自网络」的标记，SmartScreen 不查。哪天改成下载压缩包分发，这一点要重新核。
- 同事装到的是二进制，审阅只能靠源码加可重编的哈希。

## 没选的

- **照 ADR-0024 写两份脚本。** 好处是不用发二进制，代价是第一阶段的逻辑要写两遍、对齐两遍。
- **要求本机装 Node 或 Python。** ADR-0024 已经否了，理由不变。
