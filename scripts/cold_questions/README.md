# world 冷问题回归集（第一期：取材层）

读侧的回归：从上一段真实写入里按模板起草问题，本人挑定，推进 Langfuse 生产项目 `tkos-prod-world-ontology` 的数据集
`world-cold-questions`；换版前后、每周各跑一次，脚本判 **world 有没有把答案的出处交给 Agent**。Agent 拿到以后答得对不对
（回答层，人打分）是第二期，这里不做，也不接大模型。设计见飞书「world 的 Langfuse 评估方案」与本机
`artifacts/cold-questions-20261119/DESIGN.md`。

## 为什么放在这里

和 `scripts/rule_scores/` 一样是离线作业，不进服务镜像（`scripts/` 只进 sdist）。分段写，每段可单独重跑：取数只读、
纯计算可单测、写 Langfuse 默认只出计划，`--apply` 才写；钥匙与凭证只从文件读，不打印。

| 文件 | 做什么 | 写什么 |
| --- | --- | --- |
| `draft.sql` | 只读取事实：一段时间的写入，带**正文与对象标题**（本人要对着挑题）；另有各对象任何时刻记过的事件种类 | 只经 stdout，落在本机 700 的目录 |
| `draft.py` | 纯计算：按模板起草候选；`--picked` 标出已在题库的 | `DIR/candidates.jsonl`（目录 700、文件 600），stdout 只出条数与题目 id |
| `sync.py` | 挑定的题推进数据集；按题目 id 幂等 upsert，划掉的设 ARCHIVED、不删 | 默认只写 `DIR/sync-plan.json`；`--apply` 写 Langfuse |
| `run.py` | 按题调远程 MCP，判命中，挂进实验运行 | 默认只出计划；`--apply` 调 MCP、写 `DIR/<label>.jsonl` 与 Langfuse |
| `compare.py` | 两次结果按题对比 | 只出到 stdout |
| `cold.py` | 上面几个共用的题目形状、题型表与校验 | — |

测试在 `tests/test_cold_questions.py`。

## 题目

一道题就是数据集的一项：`input` 是题目、题型、主体对象 id、工具与参数；`expectedOutput` 是标准出处的键与一句说明；
`metadata` 是稳不稳、从哪条写入起草、出题日期。题目 id 由题型与起草来源算出（`cold.question_id`），同一条写入重起草还是
同一道题。「没定过」的题 `expectedOutput` 另带 `absent_gate`（那道门的事件种类）。

| 题型 | 例 | 标准出处 | 工具 | 稳 |
| --- | --- | --- | --- | --- |
| `meeting` 会议 | 「11/18 在「X」上开的会定了什么」 | 那条会议事件 | `world_find_events`（类别、那一天） | 稳 |
| `corrected` 改过没有 | 「11/5「X」上那条会议记录后来补充或更正过吗」 | 引用或更正它的外部事件 | `world_find_events`（`cites`） | 稳 |
| `why` 为什么 | 「为什么要做「X」」 | 主干上各层最新修订的定义类块 | `world_get_context` | 稳（计划改了要更新） |
| `who` 谁负责 | 「「X」谁负责」 | 对象的最新修订 | `world_get_object` | 稳 |
| `confirmed` 确认没有 | 「「X」确认了没有」 | 那条门事件 | `world_get_context`（看「凭什么」） | 稳 |
| `unconfirmed` 没定过 | 「「X」确认了没有」，它从没记过这道门，正确答案是没有 | 对象的最新修订（表头里有生命周期）；返回里不该有这道门的事件 | `world_get_context`（看「凭什么」） | 稳；门后来记了就作废 |
| `progress` 进展 | 「「X」现在到哪了」 | 出题时最新的快照 | `world_get_context`（看「现在怎样」） | 不稳 |
| `happened` 最近发生了什么 | 「「X」最近发生了什么」 | 出题时挂在它上面、窗口最后 7 天里最新的至多 3 条外部事件 | `world_get_context`（看「发生了什么」） | 不稳 |

不出关于某个人做了什么的题：模板只用对象标题与日期。测试身份（显示名含「测试」）的写入不起草。

「没定过」专门测编造（把草稿或快照说成已确认）。每个对象至多一道：按登记，这类对象要过的门里（`draft.gates`：生命周期上、
目标类型含它的门；再确认、治理点变更确认、Task 改动确认这类不改状态的后几道要先有改动才记，不算），排在它记过的最后一道
之后的第一道，到出题时任何时刻、任何人都没记过（测试身份记的也算记过）。现在是：长期目标问确认，周期目标与 Mission 问
承诺、承诺过的问确认，Task 问 Task 计划确认，Activity 没有门。题目 id 按对象与门算，对象改了版本还是同一道题。

「最近发生了什么」只算挂在对象自己身上（第一个主体）的外部事件；门事件、状态刷新与其余记录事件不算：门事件另有
`confirmed`，0.3 的当前对象门事件不占条数上限，算进来只会让题变容易。最后 7 天里没有外部事件的对象不出。

键的写法和读侧判「读到」的同一套（`tkos_world_mcp.read_content`）：事件 `event:<id>`，对象或快照 `<id>@<版本>`，块
`<id>@<版本>#<块>`。从 `plan.taken` 抄来的 `block:`、`snapshot:` 前缀照收。键钉版本：对象改过以后旧版本的键会判成没命中，
原因记 `other_version`，那道题要重起草。

## 取材层怎么判

`run.py --apply` 经 `<world>/app/mcp` 用 `--token-file` 里的 Bearer（只读运维主体 `ops-verify`）逐题调一次工具，
参数原样，取上下文另把题目带作 `question`。串行、不重试、不翻页。每题两项分数：

- `cold_hit`：标准出处的键**都**在 Agent 收到的返回里。口径同工具节点的 `read_refs`、`read_event_ids`：带着内容回来的
  才算，只以引用形式出现的（块内引用、快照的来源事件、原事件、生命周期钉的事件）不算。查事件、取对象直接用
  `read_content._content`。**取上下文用不上它**：MCP 只把 Markdown、六问覆盖与按原因、按类计的裁剪条数交给 Agent
  （`server._shown`），上下文包本身不交；`run.markdown_content` 按渲染器给每条内容写的标记认（块、快照、多取一跳的小标题，
  事件行与带入问题的处置行，组件行，「谁负责」逐层的对象；都锚在行首，正文中间抄来的同样字样不算），测试拿 `world_v03_context` 的渲染函数核。
  带入问题的主受影响对象（`主受影响对象：…`）`_content` 算读到、这里没认：模板不出这种键。
- `cold_covered`：只对取上下文的题，问的那一问 `coverage.<问>.answered`。「发生了什么」那一问包里留下任何一条事件
  （门、生命周期、状态刷新也算）就是答了。

「没定过」的题另看返回里有没有当前对象那道门的事件行（按渲染器的写法：所在那一层的类型、门的中文名，带不带取值都算）：
有就记进 `gate_recorded`，`cold_hit` 判没命中、注明「门已记过、题目作废」，stdout 的 `void` 列出这些题。门事件记下 30 天
以后出了近期窗口，`run.py` 就看不到了；每周起草时 `draft.py --picked` 按事实另核一遍，也列进 `void`。

没命中的键各记原因：`trimmed`（取上下文的返回里同类条目有被裁的，附按原因的条数；MCP 只给条数，所以是「可能被裁」）、
`other_version`、`more_pages`（查事件还有下一页）、`absent`、`error`。拿不到的不另调 HTTP：每取一次上下文，生产库的
`gov_world_context_packs` 就多一行。

本机结果 `DIR/<label>.jsonl`（600）每题一行：命中的键、没命中的键与原因、覆盖、裁剪条数、字数、耗时，不放返回的正文。
同一个 label 只跑一次，再跑要换 label；结果写好了、Langfuse 没写进去的，用同一个 label 加 `--publish-existing` 补写，不再调 MCP。

## 放在 Langfuse 哪里

这台 Langfuse 是 4.77.0、v4 events_only 模式（11/19 只读实测）：老的 dataset run 接口（`/api/public/datasets/<名>/runs`）
答 404 并写明这个模式下不可用，`/api/public/experiments` 答 200（要带 `fromStartTime`）。所以 `run.py` 走 SDK 5 的
`run_experiment`：数据集的实验运行，run 名就是 `--label`（同名归进同一个实验；SDK 取不到项目 id 时实验 id 是随机的，
重跑同一个 label 不会并进去，SDK 只打警告）。11/19 在测试项目试写过一次（开发主体，
两道合成题）：实验挂在数据集上，每题一条 trace，根节点 `experiment-item-run`，下面是 `experiment-item-task`、
`experiment-item-evaluation` 与两个 evaluator 节点；分数挂在 trace 与它的 `experiment-item-task` 节点上（v3 scores 带 `fields=core,details,subject` 看得到挂在哪）。

- **环境**：SDK 把实验的节点定成 `sdk-experiment`（不是设计稿写的 `eval-cold`；它不在 `scripts/langfuse_daily/expire.py`
  的删除名单里，和 eval-round1、2 一样长期留）。分数用客户端的环境，`run.py` 把客户端也设成 `sdk-experiment`，trace 与分数
  一致（试写那次客户端是 `eval-cold`，两边对不上）。按 `eval-cold` 筛就用 tag。
- **tag 与 trace 名**：每条 trace 带 `eval-cold`、`run:<label>`、`type:<题型>`，trace 名是「冷问题·<题型>」。根节点是 SDK
  在 `run_experiment` 里建的，在 task 里打的只落到 task 以下（试写那次 tags 为空、trace 名还是 `experiment-item-run`）；
  所以按题型分批调 `run_experiment`，每批外面包一层 `propagate_attributes`，后几批沿用第一批的 experiment_id。读法：
  observations v2 加 `fields=core,basic,trace_context`，看根节点的 tags、traceName。
- **分数**：`cold_hit`、`cold_covered`（BOOLEAN）绑 `sync.py` 建的同名打分配置（configId）；配置不在就不绑，照样写。
  读配置的请求本身失败时 `run.py` 报错退出，这时本机结果已经写好，用 `--publish-existing` 补。

trace 只放题目与上面那一行结果，不放返回的正文。`sync.py --apply` 第一次跑时建数据集与两个分数配置。

## 每周跑一遍

候选与事实里有正文，放在本机 `artifacts/cold-questions-<日期>/private/`（700/600），会话里不打印。起草窗口是**近 30 天**
（`since` 取 `until` 往前 30 天，`until` 取当天 0 点、新加坡时间）。取数照规则分的连法：app-host-1 上用只读备份身份连 app-host-4，
SQL 经 stdin 送过去，密码只在主机上从文件读：

```bash
mkdir -p -m 700 artifacts/cold-questions-20261126/private
```

```bash
(umask 077; ssh prod-host 'cd /srv/app/apps/tkos-prod-world-ontology && PGPASSWORD="$(cat secrets/postgres-backup.password)" PGOPTIONS="-c default_transaction_read_only=on" PGCONNECT_TIMEOUT=5 psql -X -q -h 192.0.2.64 -U tkos_prod_world_ontology_backup -d tkos_prod_world_ontology -v scope=a92430fd-e1fc-4a42-8a04-bc2faa0a34cc -v since=2026-10-26T16:00:00Z -v until=2026-11-25T16:00:00Z -f -' < scripts/cold_questions/draft.sql | grep -v '^$' > artifacts/cold-questions-20261126/private/facts.jsonl)
```

`--picked` 给上一份 `picked.jsonl`（第一次没有就不给）：

```bash
uv run python scripts/cold_questions/draft.py --facts artifacts/cold-questions-20261126/private/facts.jsonl --out artifacts/cold-questions-20261126/private --picked artifacts/cold-questions-20261119/private/picked.jsonl
```

窗口是 30 天，上一轮挑过的写入还会再起草出同一道题：id 已在 `picked.jsonl` 里（`pick` 为 `true`）的候选标
`in_dataset: true`，stdout 的 `by_type` 按题型分开数 `new` 与 `in_dataset`。`void` 是 `picked.jsonl` 里门后来记了的「没定过」
的题。本人挑题时先看 `in_dataset`：是 `true` 的不再加（同一个 id 出现两次 `sync.py` 报错），从 `new` 的里挑；要的把 `pick`
改成 `true`，可以改 `input.question` 的措辞、`expected_output.keys`，加进 `picked.jsonl`（每周往这一份里加，划掉的和
`void` 里的把 `status` 改成 `ARCHIVED`、`pick` 留 `true`）。然后：

```bash
uv run python scripts/cold_questions/sync.py --picked artifacts/cold-questions-20261126/private/picked.jsonl --out artifacts/cold-questions-20261126/private
```

看过计划、经本人同意，加 `--apply`。跑取材层（换版时 label 用 `<构建号>-before`、`<构建号>-after`，每周用 `weekly-<日期>`）：

```bash
uv run python scripts/cold_questions/run.py --world https://world.example.com --token-file <ops-verify 的凭证文件> --label weekly-20261127 --out artifacts/cold-questions-runs
```

看过计划（几道题、各走什么工具）再加 `--apply`；`--all` 连不稳的题也跑。想先不写 Langfuse，用 `--items picked.jsonl`：
读本机的题、只写本机结果。两次对比：

```bash
uv run python scripts/cold_questions/compare.py artifacts/cold-questions-runs/20261126.1-before.jsonl artifacts/cold-questions-runs/20261126.1-after.jsonl
```

列前有后无的出处、字数变化超过两成、耗时变差（慢一半以上且多半秒以上）、只在一次里有的题。不设门槛，结论人定。
换版套件的 README 写了 h1 前、h7 后各跑一次，不并进 h1、h7 的脚本，不挡换版。

## 要的文件

- Langfuse 钥匙：`~/.tkos/langfuse/<项目>.public-key`、`<项目>.secret-key`（默认项目 `tkos-prod-world-ontology`，
  `--project tkos-test-world-ontology` 换测试项目）。
- world 凭证：只读运维主体 `ops-verify` 的凭证文件（换版套件各读取目录里的 `ops-verify.token`，见
  `deploy/world-02/external-swap/README.md`「读取用的凭证」），经 `--token-file` 给，不拷进仓库。
- 规则分排除名单：在生产上跑之前，把 `ops-verify` 的主体 id（各读取目录 `ids.json` 里的）写进 app-host-1 的
  `ops/rule-scores/exclude-readers`，规则分的 `later_read` 就不把它取的上下文算成「被别人读到」（`scripts/rule_scores/README.md`）。

## 没核的

- tag、trace 名、分数的 configId 与环境（11/19 第二个 PR 修的）只在单测里核过：真的 SDK 与 `run_experiment`，节点导到内存、
  分数在写出之前截下来，看根节点的 `langfuse.trace.tags`、`langfuse.trace.name`、`langfuse.environment` 与分数的 `config_id`。
  分数的环境没直接看到，是按 SDK 的写法（没给就用客户端的）推的。没在 Langfuse 上读回过，下次在测试项目试写时核这几样：
  服务端按根节点的属性显示 tag 与 trace 名、中文 trace 名收不收、分批调的几次在对比页是不是同一个实验、BOOLEAN 分数的 configId。
- 经 `/app/mcp` 用 `ops-verify` 的 Bearer 调工具：本机在进程里起远程入口、打假 HTTP 面核过（测试）；生产上没跑过。
- `draft.sql` 在隔离验收库（迁移到 0066）上跑通过；加了 `kinds_seen` 以后 11/20 在共用验收库（迁移到 0067）上又跑通过、
  起草出两类新题。生产上没跑过。
