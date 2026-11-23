---
name: verify-capture-queue
description: 用 TLA+ 模型核 World Capture 后台轮的队列、批量判断、重试与退避：入队的候选最终都出队；一条每次都答坏或被漏判的毒条目不会让两轮间隔一直停在 4 小时（#462）；登录类失败之后本人登录好、过 30 分钟间隔就不再挡（#474）。改了 plugins/world-capture/launcher 的 round.go（decide、round、enterLock、run、prepare、judgeBatch、sendBatch）、rules.go（planRound 的装批、judgeAlone、judgeEffects、judgeOutcomeOf、settleEffects、sendEffects、gate、limitJudgeAlone）、capture.go 的 readIncrement 入队、main.go 的 worker 时用；tests/test_capture_queue_ci.py 报 anchors.tsv 里的代码行没了时也用。评估调重试上限、改失败分类或间隔规则、给判断调用失败加上限、让多个后台轮并行、把送出挪进判断循环时也用。
---

# 核采集队列

模型在 `verification/capture_queue/`：`CaptureQueue.tla` 是规格；`CaptureQueue.cfg`、`CaptureQueueFlaky.cfg` 描述现有代码；`mutations/` 里每份配置关掉一道防线或退回到 #462、#474 之前；`gaps/` 记录已知缺口；`anchors.tsv` 记着每道防线在代码里的那几行；`check.py` 一次跑完全部配置（TLC 的版本、校验和与运行器在 `verification/authority_fence/check.py`，两个模型共用一份）。

## 核的是什么

三条规则，坏了会怎样，守它的代码，关掉那道防线后会失败的配置：

| 规则 | 一句话 | 坏了会怎样 | 守它的代码 | 变体（`mutations/`） |
| --- | --- | --- | --- | --- |
| `CandidateLeaves` | 入队的候选最终都出队：判成后送进 world、判为 null 落盘，或按 null 落盘（`judge_failed`、`invalid_increment`、422 两次） | 条目永远留在队列，每轮都排进来、每轮都花一次判断 | `judgeEffects` 单独判失败满 3 次按 null 落盘 | `Before462Missed`（#462 之前，毒条目每次被漏判） |
| `GapRecovers` | 只要队列里还有条目，两轮间隔不会从某一刻起一直停在 4 小时 | 同一种格式所有会话的候选都只能每 4 小时判一次（#462 当时的现象） | `judgeEffects` 的上限；`judgeAlone` 与装批让失败过的候选单独成批 | `Before462`（#462 之前，毒条目每次让整批答坏）、`JudgeFailureCap`、`AloneBatch` |
| `LoginRecovery` | 最近一轮是登录类失败，本人登录好以后过 30 分钟，间隔就不再挡下一轮 | 登录好了还要等到 4 小时（#474，飞书管理员 11/19 在 Windows 上碰到） | `gate` 里登录类的轮不翻倍、不计数 | `Before474` |

毒条目有两种：`unreadable`（它所在的批回复读不出 `results`）和 `missed`（别的照常判，就是漏了它的 `key`）。现有代码的配置里，它每一次判断都可以任选一种。`CaptureQueueFlaky.cfg` 再让另一条候选也可能答坏、漏判、交不合规的结果，world 也可能 422 拒收：规则照样成立，靠的是三处上限（单独判 3 次、不合规 2 次、422 两次）。

`anchors.tsv` 把三道防线各钉在 `rules.go` 的几行上，`tests/test_capture_queue_ci.py` 逐行核还在。有人删了或改了这几行（比如把 #462 的修复去掉），无库测试先红，报出是哪道防线。

## 1. 先看改动碰没碰覆盖的代码

```bash
git diff --stat e37e9e59f7f30f43e0833195a03f10514b0288c0 -- plugins/world-capture/launcher/round.go plugins/world-capture/launcher/rules.go plugins/world-capture/launcher/capture.go plugins/world-capture/launcher/main.go
```

命令里的路径就是 `verification/capture_queue/covered-paths.txt` 那一份（写全是为了能原样粘贴运行）。覆盖清单加减文件时三处一起改：那份文件、这条命令、CI 的触发路径（`.github/workflows/capture-queue.yml`）；`tests/test_capture_queue_ci.py` 守着三处一致。命令里的提交就是下面「覆盖清单」记的同步提交。它拿工作区和同步提交比，看不到还没 `git add` 的新文件。

有输出时，对照下面第 3 步的步骤表看改的是不是表里的函数；再跑 `uv run pytest tests/test_capture_queue_ci.py -q`，看 `anchors.tsv` 里的行还在不在。没碰到覆盖的代码、锚点也都在，就到此为止。

## 2. 跑

```bash
uv run python verification/capture_queue/check.py
```

本机（18 核）约 60 秒，最后一行是「全部符合预期」才算过。PR 或 main 改到上面那份路径清单、模型、共用的运行器或本说明时，CI 自动跑这一条，并在 PR 上列出改到了哪些被覆盖的文件。CI 过了只说明模型自洽：第 1 步的对照、第 3、4 步的判断仍要人做。`--trace` 打出每个失败配置的反例；在后面加配置名，只跑那几份，比如 `check.py --trace CaptureQueue Before462`。

工具是钉死版本的：TLC 2.19（`tla2tools` 1.7.4，带 sha256 校验）和 Java `zulu-21.50.19.0`，都经 mise 取，版本记在 `verification/authority_fence/check.py`。脚本不会自己安装；找不到时会打印 `mise install` 命令，要不要装由本人决定。

每一行是一份配置：

- `CaptureQueue.cfg`：现有代码，期望 `pass`。两个钩子同时跑，毒条目两种都可能，另一条候选照常判，登录失效一次、非登录类调用失败一次，约 36 万个状态。
- `CaptureQueueFlaky.cfg`：现有代码，另一条候选也可能答坏，world 也可能 422。只放一个钩子，约 67 万个状态。
- `mutations/*.cfg`：期望 `violates <规则>`。`Before462`、`Before462Missed`、`Before474` 是修复之前的规则；`JudgeFailureCap`、`AloneBatch` 各只关 #462 的一半。
- `gaps/*.cfg`：已知缺口，期望 `violates`，见下文。

读每份结果（包括通过的）都用 pstack 的 `/statechart` skill（Claude Code 里是 `/pstack:statechart`）。它把每条违反画成最短路径，用平实的话写出来；配置通过时，它画出状态之间怎么走。变量名对读者没有意义，要按它的说明写一个视图，箭头上的字可以照第 3 步的步骤表写。把它的输出交给本人，不要直接贴 TLC 原文。

## 3. 分清真 bug 和模型错

- **现有代码的配置失败**：拿反例逐步对照下面的步骤表，在代码里走一遍。每一步代码都允许，顺序也允许，就是真 bug：用代码的话报告这条路径，不要削弱规则，也不要为了让检查通过去改模型。只要有一步代码不允许（比如模型让一轮没准备就判断，或让 gate 在 `too_soon` 时放行），就是模型错了：把那个动作的使能条件改得和代码一致，再重跑。
- **某份 `mutations/` 配置变成 `pass`**：模型已经察觉不到这道防线被拿掉。通常是有人合并了步骤、改了动作的条件，或者让环境少了一种走法（比如去掉了 `unreadable`）。要修的是模型，不是变体。
- **`gaps/` 配置变成 `pass`**：缺口可能已经补上了。先在代码里确认，再把期望改成 `pass`，把这条规则挪进现有代码配置的规则里。
- **`anchors.tsv` 的测试红了**：代码里那道防线的行没了或改了。先判断改动在模型里等于什么：删掉了 `if alone >= limitJudgeAlone` 那一段，就是 `JudgeFailureCap = FALSE`，跑 `check.py --trace JudgeFailureCap` 看会坏哪条规则；只是换了写法、行为没变，按第 4 步更新锚点和同步提交。

步骤表（模型里的动作 → 代码；行号按同步提交）：

| 动作 | 代码 |
| --- | --- |
| `Capture` | `capture.go` `readIncrement`：先列队列（696）、再读 `delivered/`（697），两边都没有才写 `queue/<格式>/<名字>.json`（713、725）。新条目只入队一次 |
| `Decide` | `main.go` `worker` 读完增量就调 `decide`（219–220）；`round.go` `decide`（105–170）：`planRound` 的 `p.due`（119），读 `rounds/`（140），`round.lock` 在不在（142），`gate`（150），`run`（162） |
| `Begin` | `round.go` `round`（263）：`r.started`（266），`enterLock` 的 `os.Mkdir`（268、305）建不成就返回；`run`（343）的 `makePlan`、`settle`（374–375） |
| `Prepare` | `round.go` `run` 有要判的候选才调 `prepare`（377）；`prepare`（552–598）：一次 `call("prepare")`（574），`prepareOutcomeOf`（`rules.go` 1171）。失败整轮停 |
| `Judge` | `round.go` `judgeBatch`（602–656）：`judgeBudget` 不够返回 2（603–605）；`call("judge")`（614），`result.failure` 返回 1（615–617）；`judgeOutcomeOf`（619，`rules.go` 1192）；`judgeEffects`（624，`rules.go` 543–587）；`applyEffects`（629）；读不出的批记 `failed_batches`（635–636） |
| `Send` | `round.go` `run` 判断之后的 `makePlan`、`settle`（389–390），`sendBatch`（392，658–725；`sendEffects` 在 `rules.go` 606），`reportRun`（397，回执失败不算这一轮失败） |
| `EndRound` | `round.go` `round` 写 `rounds/<round_id>.json`（284–290），`defer releaseLock`（271） |
| `Doubling`、`GapTicks` | `rules.go` `gate`（1540–1577）。`streak`、`dbl`、`lastLogin` 就是它从 `rounds/` 往回数出的 `failed`、`doubling` 和最后一轮是不是登录类 |
| `JudgeAlone`、`Pack` | `rules.go` `judgeAlone`（235–242），`planRound` 末尾的装批循环（431–457） |
| `Judged` | `rules.go` `judgeEffects`（543–587）一条候选的那一段 |
| `Tick`、`Break`、`Restore` | 环境：过 30 分钟；world 令牌被拒或模型账号登录失效；本人重新登录 |

一步合成一个动作的依据：一轮持着 `round.lock`，同一时间别的钩子进程只能读增量、入队，`decide` 看到锁就不起；入队只写新的队列文件，后台轮只删它读到过的名字，先记 `delivered/` 再删队列文件。所以一轮里的每一步（一次调用加它的落盘）和钩子的入队交换顺序，结果不变。`decide` 先读 `rounds/`、再看锁、最后 `mkdir`，代码里不是一步：模型把前两样合成 `Decide`，`mkdir` 单独是 `Begin`，后一个钩子在两步之间看漏前一轮的情况由 `TwoHookRace` 走到。

## 4. 有意改了行为时，让模型跟上

- **拿掉或换掉一道防线**：在现有代码的配置里把对应开关设成 `FALSE`，跑 `check.py CaptureQueue`，看哪条规则失败。失败的那条就是这次改动的代价，要交给本人定，不能删规则。换上了另一道防线，就在 `.tla` 里写出它，在 `anchors.tsv` 钉上它的行，并加一份 `mutations/` 配置证明关掉它时规则会失败。
- **改了上限、间隔或失败分类**（`limitJudgeAlone`、`1800<<doubling`、`loginRound` 的类别）：改 `.tla` 里对应的常量或运算，改 `anchors.tsv` 里的行，再跑。
- **改了一轮的步骤或顺序**（比如把送出挪进判断循环、判断调用失败也记 `judge_failures`、让两种格式各用一把锁）：改对应的动作，让每个不可分的步骤仍是代码里一个不可分的步骤，注释写明它对应的代码。补上了 `gaps/` 里的缺口就照第 3 步挪配置。
- 每份配置第二行或第三行的 `\* expect:` 写着期望结果，`check.py` 就按这一行判。新加配置也要写这一行。
- 确认模型仍然描述新提交的代码之后，再把下面的同步提交挪到那个提交，并更新步骤表的行号。没确认就不要挪。

## 范围与假设

核过的：一种格式、两条候选（毒条目和另一个会话的一条，入队先后两种都穷举，第二条可以在任何时刻入队）、两个同时跑的钩子、一次登录失效（失效期间可以连败任意多轮）、一次非登录类的调用失败（准备、判断、送出任一次）。时间按 30 分钟一格，间隔 30 分钟、1、2、4 小时都走得到。在这个范围内，所有交错和模型、world 的各种答法都查过。一次通过只说明这个模型在这个范围内成立，不代表整个系统都对。

假设：

- 本人一直在用 Agent（钩子不断触发），时间在走，登录失效了本人终究会重新登录。模型怎么答、world 收不收不要求公平。
- 一轮不跨 30 分钟的格（硬时限 20 分钟），持锁期间不走表；轮不会被杀在半路（崩溃、`TERM`、锁过期被接手都不建模）。
- 入队的候选都当可判：会话里等后文（后面已有 3 条、会话结束、静默 30 分钟）那一段不建模；起轮的 `waited`（最早一条等满 30 分钟）也不建模，有条目就可以起。
- `failed_batches` 和失败的轮都写进 `rounds/`；`gate` 读得出全部记录（`rounds/` 坏了时 `roundsOfFormat` 当没有记录，这不建模）。
- world 没登录、模型照常时，判断照样能做；模型没登录时判断那次失败。两种都穷举，合成一个「登录失效」。

没覆盖的：

- `screen_short` 的挡下与落地、前文存放、每周复核、运行回执的内容。
- 送出那次模型没调工具、world 返回 422 和 `IDEMPOTENCY_CONFLICT` 以外的错：代码里这一轮不算失败，条目留着，下一轮原样重送，没有次数上限（读代码得出，没进模型）。`IDEMPOTENCY_CONFLICT` 的读回也不建模。
- `run()` 开头的检查失败（配置变了、找不到程序、没装 world 插件），这时连 `settle` 都不做。
- 两种格式共用一把锁；每批 60000 字、5 批、30 条的限制（两条候选碰不到）；`TwoHookRace` 里两轮的 `started_at` 落在同一秒时 `gate` 按 `round_id` 随机排先后，模型按结束先后记。
- 同一条目被重新读到（会话文件被改写）：钩子先列队列、后台轮先记 `delivered/` 再删队列文件，所以两边总有一边有它，什么都不写；只有 `delivered/` 里那一行读不出时才会重新入队，这不建模。

## 已知缺口（不是代码的承诺）

`gaps/PoisonFailsJudgeCall.cfg` 期望失败。它说的是：一条候选让判断那次调用本身失败（超时、退出码非 0、CLI 输出读不出），#462 的上限管不到它，这种格式整个停住。最短路径：

1. 毒条目和另一个会话的一条候选入队，装进同一批（一批最多 30 条，跨会话）。
2. 准备成功，判断这一批：调用失败，`judgeBatch` 返回 1，这一轮到此为止，`judge_failures` 一笔都不记，后面的批和送出都走不到。这一轮按 `other` 失败算。
3. 下一轮同一批还排第一，照样失败。间隔 30 分钟、1、2、4 小时，之后一直 4 小时，两条都永远判不成。

#462 的上限只认调用正常返回、但答坏或漏判的情况。这条路径要求失败跟着内容走、每次都复现，比如某段原文每次都让模型 API 报错或输出失控到超时；现实里多常见没核（推断）。补的话，判断调用失败也给这一批的候选记一笔，或者失败的批不让整轮停下。

`gaps/TwoHookRace.cfg` 期望失败：`decide` 判间隔和 `enterLock` 建锁不是一步。两个钩子同时判了 `run`，前一个的整轮在后一个 `mkdir` 之前跑完、放了锁，后一个照样起一轮，不看刚写下的那份 `rounds/` 记录。窗口只有几微秒，前一轮要么一次调用都没有（开头的检查就失败），要么后一个进程恰好在这几微秒里被挂起；多起的那一轮多半没事可做，只花一次回执调用。不影响上面三条规则。

## 覆盖清单与同步提交

同步提交：`e37e9e59f7f30f43e0833195a03f10514b0288c0`。2026-11-23 在这个提交上确认过：模型描述的就是下列代码（这些文件最后一次改动是 `fe9533e1`，11/19）。

| 文件 | 函数 |
| --- | --- |
| `plugins/world-capture/launcher/round.go` | `decide`、`round`、`enterLock`、`releaseLock`、`run`、`makePlan`、`applyEffects`、`settle`、`judgeBudget`、`prepare`、`judgeBatch`、`sendBatch`、`reportRun`（只看它不改 `failure`） |
| `plugins/world-capture/launcher/rules.go` | 常量 `limitBatches`、`limitBatch`、`limitJudgeAlone`；`judgeAlone`、`planRound`（候选、`due`、装批）、`settleEffects`、`judgeEffects`、`judgeOutcomeOf`、`sendEffects`、`prepareOutcomeOf`、`classify`（登录类与别的类）、`gate` |
| `plugins/world-capture/launcher/capture.go` | `readIncrement`（入队） |
| `plugins/world-capture/launcher/main.go` | `worker`（先读增量、再 `decide`） |
