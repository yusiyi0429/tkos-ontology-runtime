# World Capture 组件下线后的回退做法（ADR-0024 附录）

第 8 节各条本人 11/17 都已定。组件 11/18 已在本人 Mac 上下线；本文本人 11/18 过目通过，同日按下线后的实况改了构建备份位置、行号与「没核的」几条。对应 ADR-0024「组件下线点」第五条：组件下线以后，插件采集出了问题，怎么退回组件。第 7 节的两点已写进 ADR 正文。

本文只写本人这台 Mac 上的 Claude Code 选择 `7fc5a7be-1e6a-4623-8242-5a33ee1f7561`。Codex 不退回：组件从没为本人建过 Codex 选择（决定八「Codex 这边」）。标注沿用 ADR：读源码（本仓库 main `9c0986b`）、推断、没核。没读本人的组件目录和会话内容，格式都是从代码和文档推出来的。初稿另由一个不带上下文的子代理对照代码核过一遍，它指出的错处已经改进本稿。

组件代码 `packages/world-capture-host/` 已在组件下线后删掉。本文里组件文件的路径和行号（`host.mjs`、`renderer.mjs`、`main.mjs`、`extraction.mjs` 等）都按提交 `646aec6` 读，那是删除前最后一个带组件代码的提交；要重新构建也在这个提交上做。

两个目录：

- **组件目录**：`~/Library/Application Support/World Capture/capture/`。里面有 `settings.json`（`device_id`、`selection_id`、`source_format`、`location`、`capture_enabled`、`open_at_login`），检查点 `source-<选择>.json`，待提炼 `extraction-<选择>.json`，登录用的 `account.json`，组件采集时才有的 `agent-channel.json` 和 `agent-channel.header`。
- **插件目录**：`~/.tkos-world/capture/`，格式见 `plugins/world-capture/README.md`「本机状态目录」。

## 结论

- 想沿用 `7fc5a7be…`、并且已送出的不再重送，就能退回，但要满足三条前提：
  1. 组件目录还在，尤其是 `settings.json`。组件靠它里面的 `device_id` 和 `selection_id` 认出原选择。
  2. 留着一份最后的组件构建。
  3. 回退时把插件已经处理过的条目写进组件的检查点：world-capture 插件 0.1.4 起用 `export claude` 子命令做（第 3 节）。
- 要沿用原选择，第 3 条就省不掉。组件碰到 `IDEMPOTENCY_CONFLICT`（409）或 422 不会处理（读源码）：
  - `connection.mjs:32` 把它们当成连接失败，`index.mjs:387` 把这一批记成 `unknown`。
  - 这份没送完的计划存进检查点，下次运行原样先重放；重放失败就直接返回（`checkpoint.mjs:78–82`）。
  - 结果是整个来源停住，后面的新会话也不再读。
  - 插件送过的条目如果不告诉组件，组件会重判；重判的内容和插件送的只要差一个字，就撞 409。
- 第 1 节另列了两种更轻的办法：装回插件的上一版、固定 Claude Code 的版本。它们都不用退回组件，要先考虑。
- 「同一时间只有一方在送」只能靠先停插件、再开组件。组件的 `agent-channel.json` 守卫是单向的：插件看到它会暂停，组件却不知道插件存在。

## 1. 什么时候退回

出事先停插件（第 2 节）。这一步可逆，代价小，碰到下表任何一条都先做。然后按顺序考虑三种办法：

1. **插件某一版写坏了**：装回 world-capture 插件的上一版。状态目录不变，不用交回，也不用碰组件。
2. **Claude Code 升级后，`claude -p` 的参数、事件流或记录格式变了**：先把 Claude Code 固定在上一版。
3. 前两种都不行，而且短期修不好，才退回组件（第 3、4 节）。

| 情况 | 怎么看出来 | 先停插件 | 退回组件 |
| --- | --- | --- | --- |
| 插件往 world 写错了：送出的东西和本机对不上 | 日进展查漏报 `import_mismatch`，或 `rounds/` 里有 `copy_mismatch` | 立即停 | 查清原因以前不开任何一方 |
| 后台轮持续失败，原因在插件或 CLI | 查漏报 `round_failing`，失败类别不是 `login_invalid` 或 `world_unavailable` | 是 | 上面第 1、2 种办法都不行，修复要发新版插件，2 个工作日内发不出来（时限已定，见第 8 节第 4 条） |
| Claude Code 的钩子不跑了 | 查漏报 `hook_not_running`、`session_files_skipped` | 是 | 同上 |
| 用量本人不接受（现在约 180 万输入 token 一轮） | 本人判断 | 本人定 | 本人定 |

下面这些不算触发条件：

- world 令牌到期或被吊销：本人重新登录 world 就好（决定三）。
- world 服务不可用：组件同样送不出。
- 单独一轮失败：插件下一轮会补送（决定九）。

## 2. 先停插件这边的 Claude Code 采集

按顺序做，每一步都可逆：

1. **插件还能送出的话，先让它把已判的送掉。** 只在送出调用正常、出问题的是别处时做：等一轮跑完，`results/` 里已判的就进了 `delivered/`，第 3 节要读回的就少了。插件往 world 写错了的时候不做这一步。
2. **停用插件。** 运行 `claude plugin disable world-capture@tkos-world`，新开的会话就不再加载这些钩子。已经开着的会话还会触发钩子；第 3 节的 `export` 摘掉 `config.json` 里 Claude 那一项以后，它们就什么都不做了（`capture.sh` 末尾的 `config_entry` 检查）。
3. **备份整个插件目录。**
4. **别的不动。** 不要手工改 `config.json`：`export` 要从 Claude 那一项认出这是迁移来的哪项选择、什么版本，手工摘掉了它会拒绝（`not_migrated`）。`queue/`、`results/`、`delivered/`、`rounds/`、`transcripts/`、`import.json` 也都留着，`export` 要读，以后切回插件也要用。

Codex 那边不用停，但有个副作用。组件一采集，插件对所有格式的后台轮都会暂停，Codex 也在内（`9c0986b` 的 `capture.sh:246`，0.2.0 起 Mac 上由 Go 程序做，做法相同，推断、没逐行核；README「起轮决定」原话：「不管组件采的是哪种会话」）。回退期间，Codex 的条目照常排队，但送不出去；等 Codex 的钩子触发一次，就会写下 `paused.json`，日进展查漏报 `paused`。怎么处理已定，见第 8 节第 3 条。

## 3. 把插件处理过的条目写进组件检查点：`export claude`

这一步是迁移（`import`）的反方向，由 world-capture 插件 0.1.4 起的 `export` 子命令做，参数、拒绝原因和返回见 `plugins/world-capture/README.md`「回退到组件」。组件目录只改检查点这一个文件，改之前的原样存进插件目录的 `export/`。

**脚本核不了、要先做到的：**

- 组件进程已经退出（活动监视器里没有它）。脚本只看得到 `agent-channel.json`，这不够：窗口开着、但没在采集时，这个文件也不在；组件崩溃后它会留下来，要等下次打开组件才删（`host.mjs:148–150`、`:526`）。
- 先把组件目录整个备份一份。备份和插件目录一样含会话原文，要放在 0700 的目录里。

**由 Agent 在对话里做，按顺序：**

子命令经已装的 world-capture 插件目录 `bin/` 里的包装调：`sh "<插件目录>/bin/run.sh" export claude …`（0.1.7 及以前没有 `bin/`，调 `sh "<插件目录>/hooks/capture.sh" export claude …`，参数和返回一样）。插件停用后目录还在，找法同 world 插件 `world-capture-start` 技能开头那段：读 `~/.claude/plugins/installed_plugins.json`，取 `world-capture@tkos-world` 的 `installPath`。

1. 不带文件跑一次 `export claude`。它什么都不写，交回要读回的条目（`readback`）、至少新增几条（`added`，不含读回会找到的）、要不要置空组件没收尾的计划（`pending_cleared`）、至少有几条留给组件重判（`rejudge`，读回没找到的做的时候再加上），以及有没有在跑的轮（`round_running`）。
2. 用 `world_app_sources_read` 读 `7fc5a7be…`，原样存成选择记录文件。
3. 用 `world_app_sources_imports`（`selection_id` 填 `7fc5a7be…`）翻完所有页，把每页的 `items` 接起来，写成读回记录文件 `{"selection_id": "7fc5a7be…", "complete": true, "imports": [...]}`。翻完才写 `complete: true`。
4. 跑 `export claude <选择记录文件> <读回记录文件>`，把返回的几个数报给本人。
   - 拒绝 `round_running`：Claude 那一项已经摘掉，不会再起新的一轮；等手上那一轮结束（`round.lock/` 不在了，或者比硬时限老 10 分钟以上，大约 30 分钟），再跑一次同样的命令，它按 `export.json` 接着做。
   - `state_unwritable`、`component_unwritable`、`failed` 也是在摘掉那一项以后才可能出现的，处理后同样再跑一次接着做。
   - 其余拒绝什么都没写，按原因处理后再跑。`selection_not_active` 或 `selection_version_changed` 表示 world 里的选择已经变了，不要往下做，回来找本人。

**脚本按什么写（H1、H2）：**

- **H1 检查点 `source-7fc5a7be….json` 的 `progress.entries`**（`item_id` 对 `item_version` 的表）：
  - 补进插件 `delivered/claude-session-jsonl/1.jsonl` 的每一行，五种 `status` 都补：`component`、`null`、`dropped`、`imported`、`conflict`。
  - 同一个 `item_id` 有几个版本时，取时刻最晚的那个（`delivered/` 按 `at`，`results/` 按 `judged_at`）；组件里已有、值不同的，用插件的。
  - `pending` 不是 null 时置成 null。这份是迁移前组件没送完的计划（`import.json` 的 `component_plan_pending`），插件已经按自己的判断处理过那几条；留着它，组件开起来会先重放，内容对不上就撞 409，整个来源停住。`pending.phase` 是 `report` 时也一样。
  - `format`、`source_hash`、`progress.context_hash`、`progress.files` 原样不动。几个 hash 都不含 `entries`，改了 `entries` 照样对得上（`index.mjs:168`、`checkpoint.mjs:37`）。会话文件变过的，组件会整份重读，读的时候跳过 `entries` 里已有的（`index.mjs:295`）。
- **H2 插件 `results/` 里还没进 `delivered/` 的：读回，不交判断。**
  - 判为 null 的，同组件自己判为无增量一样，补进 `entries`。
  - 判了非 null 的，可能已送出、却没收到回执。读回记录里 world 有这个版本的，补进 `entries`；没有的什么都不交，留给组件交给 Agent 重判。world 没收过这个版本，就没有幂等键可撞（`world_app_sources_engine.py:188–190`），重判的结果送出前也会过组件自己的检查（`extraction.mjs` 的 `inspect`）。
  - 等重判的（只有 `rejected`、没有 `result`），world 没收过，也留给组件重判。
  - 例外：迁移时从组件带过来、插件还没送出去的那几条（`round_id` 为 `import`），读回没找到时，组件的待提炼文件里还存着它自己当初交回的结果，组件会原样再送、不重判（`extraction.mjs:107`）。`export` 不改待提炼文件；这几条本来就是组件判、过了组件检查的，只是目标要是后来变了，world 仍可能回 422。
  - 不把插件的判断原样交给组件的待提炼文件（`extraction-….json` 的 `results`），原因有两个：那样会绕过组件的检查，插件判得早，到组件送出时目标的验收条目可能已经变了，world 回 422，组件照样停住；插件有过「模型交的参数和骨架不一致、world 照样收下」的情况（README「后台轮」的 `copy_mismatch`），这种条目要是没收到回执，原样再送就撞 409。代价只是没送过的那几条要重判一次。

**不交回的：** 插件 `queue/` 里还没判断的条目。组件重读会话文件时，会自己把它们列进待提炼。会话文件已经被 Claude Code 清掉的，组件读不到原文：插件队列里虽然存着原文，可组件的待提炼只存定位、不收原文，交不过去，这些条目就成了覆盖缺口；H2 里留给组件重判的同样如此。脚本不知道哪些会话文件已经不在，这个数要在组件首轮跑完后看它的运行回执（`world_app_sources_runs` 的 `previous_file_missing`）。

## 4. 本人在组件里的操作

1. **装回组件。** 用下线前另存的 `World Capture Internal Trial.app`（`~/tkos-backups/world-capture-component-20261118/`），放回 `~/Applications/`，按完整路径打开。按名字打开，可能会开到工作树里的测试构建。手上没有、`packages/world-capture-host/` 也已经删了的话，照组件 README 的构建办法，在提交 `646aec6` 上重新构建。构建要 `WORLD_CAPTURE_ORIGIN`（`trial.config.cjs`），产物落在构建所在检出的 `artifacts/world-capture-internal/` 下。
2. **重新登录。** 在组件里点「连接 world」，在浏览器里登录。组件领的是它自己的新凭证，存进钥匙串，和插件那边的 world 登录无关。`account.json` 还在的话，复用原来注册的 client（组件 README「登录与凭据」）。
3. **沿用 `7fc5a7be…`。** 登录后，窗口应当直接显示原来的来源：Claude Code、原开始日期、所选任务，状态是「采集已停止」。
   - **只点这一栏的「开始采集」**（`renderer.mjs:78` → `main.mjs:193` → `host.enable`）。
   - **点「修改」进去的第 3 步一概不要进。**
     - 默认的「沿用当前设置」会调 `relocate`：读的位置一变（例如原来是自选的文件夹），就删掉检查点（`host.mjs:429–432`）。
     - 「在这里重新选」会调 `setup`：新建一项选择，再撤销 `7fc5a7be…`（`host.mjs:413–414`）。幂等键里的选择 id 一换，已经送过的条目都会作为新导入再进一次 world。
   - **窗口显示「需重新确认」，或者没显示原来的来源：删除已经发生了。** 组件发现选择对不上本机（`ownSelection`），会删掉检查点和待提炼文件，并把 `settings.json` 的 `selection_id` 清空（`host.mjs:297–298`、`:330–341`）。这时立即退出组件，用第 3 节的备份恢复整个组件目录，再查原因，不要在窗口里确认。窗口里也没有「填一个已有的选择 id」的入口。
4. **开机运行**按本人需要打开。
5. **自动提炼。** 组件的后台自动提炼，靠 world 插件里的 `hooks/auto-extract.sh` 去组件那里领一轮。0.12.6 到 0.12.9 里都有它，0.12.9 之后的 world 插件不再带（`world-source-extract` 技能还在）。所以要退回组件，就把 world 插件装回 0.12.9（公开仓库 tag `world-v0.12.9`），不然待提炼会一直攒着。装回后还要关掉 `tkos-world` 市场的自动更新，否则会再被更新成不带它的新版（推断，没核）。

## 5. 回退后核对（只读）

- **组件首轮跑完后**，`world_app_sources_runs`（`7fc5a7be…`）里有新的运行回执，`delivery_status` 不是 `unknown`。
- **怀疑撞了 409 或 422，整个来源停住**：world 连得上，窗口却一直显示「这次采集没有完整送达 / 原进度已保留，可以再试一次」，点「重试」也不变（`renderer.mjs:54–55`）。先停组件，再查检查点里的 `pending`。
- **检查点改坏了**：
  - 格式或 `entries` 不合格，窗口显示连接中断，并一直自动重试（错误在 `host.mjs:577–581` 归成 `connection_unavailable`）。
  - `context_hash` 对不上，窗口显示授权变了（`index.mjs:187`）。
  - 两种情况都退出组件，用备份恢复组件目录，再跑一次同样的 `export` 命令：它看到组件检查点又和改之前存的那份相同，会重做一次（README「回退到组件」）。
- **没有重复导入**：`world_app_sources_imports` 里，回退前后没有同一个 `item_id`、`item_version` 出现两条导入。
- **日进展查漏看不到组件这边。** 摘掉 Claude 那一项以后，`capture_check.py` 只核 Codex 的选择（`capture_check.py:272–275`），不会核 `7fc5a7be…` 的运行回执。回退期间组件这边，由本人或 Agent 用 `world_app_sources_runs` 自己查。

## 6. 已送出的条目会不会重送

**前提**：两边算出来的条目身份一模一样，迁移靠的也是这一条（决定一、八）。

- `item_id` 是 `entry-` 加 `sha256("<格式>:<条目 id>")`。
- `item_version` 是 `sha256(JSON.stringify([role, text, reported_at]))`。
- 依据：组件读 `index.mjs:293–295`；插件读 `capture.jq` 第 261 行起，以及 `capture.sh` 里的 SHA-256。
- world 的幂等键是选择、选择版本、`item_id`、`item_version` 四项（核查 10）。回退沿用同一项选择，四项都对得上。

| 条目 | 回退后在哪 | 会不会重送 |
| --- | --- | --- |
| 迁移前组件已处理的 1125 条（插件 `delivered/` 里 `status` 为 `component`） | 本来就在组件检查点里 | 不会 |
| 插件送出、收到回执的（`imported`，以及 `conflict` 读回的） | H1 补进 `entries` | 不会。不补的话组件会重判，内容一不同就撞 409，整个来源停住 |
| 插件判为无增量的（`null`、`dropped`） | H1 补进 `entries` | 本来就没进过 world。不补的话组件会重判，可能判出插件没送的事实：那是一条新导入，不是重复 |
| 插件已判、还没进 `delivered/` 的 | H2 读回：world 里有的补进 `entries`，没有的交给组件重判 | 不会。world 里有的，组件不再送；没有的，world 没收过，没有重复 |
| 插件队列里还没判断的 | 不交回，组件重读会话文件后自己列进待提炼 | 没进过 world，谈不上重送。会话文件不在了的，是覆盖缺口 |
| 迁移时从组件带过来的「交回了、还没送出」的结果 | 已在插件 `delivered/` 的，走第二行；还在 `results/` 的，走第四行 | 同各自那一行 |
| 回退后的新会话 | 组件 | 照组件原来的做法 |

## 7. 对下线步骤的要求（已写进 ADR 决定八第 5 步）

- **不删组件目录。**
  - 「卸掉程序」只指把 app 移出 `~/Applications/`。`~/Library/Application Support/World Capture/` 要留着，至少留到插件跑稳、本人说不会再退回为止。
  - `settings.json` 一没，组件会起一个新的设备 id（`host.mjs:178`）。来源标识就和 `7fc5a7be…` 对不上，只能新建选择，已送出的会再进一次 world。
  - 检查点一没，组件就从历史起点全部重读、重判，撞冲突，整个来源停住。
  - 下线时「删钥匙串条目」照做：凭证要吊销，删的是钥匙串，不是这个目录。
- **留一份最后的组件构建。** 下线把 `~/Applications/World Capture Internal Trial.app` 移走之前，先复制一份到别处。11/18 下线时已另存 0.1.8 到 `~/tkos-backups/world-capture-component-20261118/World Capture Internal Trial.app`。

## 8. 本人定的

1. **第 3 节的写入由谁做。** 已定（本人 11/17，原话「第 1 条按建议，做 export 子命令」）：`capture.sh`、`capture.ps1` 加 `export <Agent>` 子命令，规则在 `setup.jq`，测试在 `tests/world-capture/start.test.mjs`，随 world-capture 0.1.4 发版；下线前要发出去。
2. **不沿用原选择的退法要不要备着。** 已定（本人 11/17，原话「第 8 节其余 4 条都按建议」）：备着，只在第 3 节做不成时用。做法是不写检查点，在组件里新建选择，开始日期设为回退当天。
   - 好处：不改检查点，没有整个来源停住的风险。
   - 代价：当天插件已经送过的，会在新选择下再进一次 world；`7fc5a7be…` 会被撤销；以后切回插件，迁的是这项新选择。
3. **回退期间插件的 Codex 采集。** 已定（本人 11/17，原话「第 8 节其余 4 条都按建议」）：先按 (a)，回退超过 1 个工作日再做 (b)。
   - (a) 接受：组件在采的时候 Codex 停送，查漏会报 `paused`；修好、切回插件以后再补送。
   - (b) 把守卫改成只挡同一格式：组件采 Claude Code 时，只停 Claude Code 的后台轮。要改两份脚本、加测试，world-capture 要发版，Codex 也要重新信任一次钩子。
4. **第 1 节「多久修不好就退回」的时限。** 已定（本人 11/17，原话「第 8 节其余 4 条都按建议」）：2 个工作日。
5. **第 7 节两条要不要写进 ADR 正文。** 已定（本人 11/17，原话「第 8 节其余 4 条都按建议」）：写进决定八第 5 步，「组件下线点」第五条也指向本文。

修好以后切回插件，照决定八再做一次迁移，不用另写做法：

1. 在组件里点「停止采集」，退出组件，关掉开机运行。
2. 由 Agent 调 `import claude` 子命令（调法同第 3 节）。`import` 读的是组件当时的检查点，回退期间组件送出的也在里面；`delivered/` 里已有的不重记，`config.json` 里 Claude 那一项由它写回。
3. 再用 `claude plugin enable world-capture@tkos-world` 启用插件。

回退前插件 `results/`、`queue/` 里留下的条目，`export` 没交出去，切回以后插件会照旧处理：回退期间组件已经处理过的，`import` 记进 `delivered/` 后跳过；没处理过的，插件送它回退前的判断，world 拒了就重判、报冲突就读回（README「后台轮」），不会卡住。

组件崩溃后留下的 `agent-channel.json` 会让 `import` 以 `component_running` 拒绝（`9c0986b` 的 `capture.sh:623`），插件也会一直暂停（`9c0986b` 的 `capture.sh:246`；0.2.0 起在 Go 程序里，同上）。这时先打开再正常退出一次组件，让它把这个文件删掉。

## 9. 没核的

- **组件在新版 world 上从没送过东西。** 第 2 步的接收校验从 v0.12.3 起才有，本人 11/17 00:5x 去看时组件已经没在采集。组件交给 Agent 判的结果，送出前会按同样的规则自查（核查 12），但两边规则只要有一处不同，world 回 422，组件照样停住（`connection.mjs:32`）。
- 本人机器上 `import.json` 的 `component_plan_pending` 是不是 true：没读本人目录。
- 组件待提炼文件里迁移前那 1783 条旧条目，组件重开后会不会被 `settle` 清掉。读源码推断会：读到底的文件会整体替换自己的条目，`entries` 里已有的不再列进待提炼。
- 插件送过大量条目以后，组件首轮要重读所有变过的会话文件：要多久，要多少次授权调用（每个文件读之前查一次）。
- `claude plugin disable` 以后，已经脱离运行的启动脚本会不会把这一轮跑完。推断会。
- Windows：本文只写了 Mac。要是别的同事在 Windows 上用组件迁过，路径换成 `%APPDATA%\World Capture\capture\` 和 `%USERPROFILE%\.tkos-world\capture\`；`export` 的 ps1 版只在 CI 的 Windows runner 上跑过测试，没在真机上用过。组件只在本人本机装过（#435 记进 ADR-0024，下线条件第四条）。
- 回退依赖 world 现在给组件开着的 `/v1/world-app/sources/...` 接口。以后服务端改了或收了这些接口，回退就走不通了。
