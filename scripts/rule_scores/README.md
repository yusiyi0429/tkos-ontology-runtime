# world 写入的规则分

给 world 的每条写入（外部事件、状态快照修订）算四项确定性分数，挂到 Langfuse 生产项目 `tkos-prod-world-ontology`：

| 分数 | 过的条件 |
| --- | --- |
| `has_basis` | 事件 `content.refs` 或 `content.artifacts` 至少一项；快照各块的 `refs`、`artifacts` 至少一项 |
| `attached_right` | 主体是责任对象（`LongTermGoal`、`PeriodGoal`、`Mission`、`Task`、`Activity`）；写的人是主体的 DRI 或被指派人（还须在主体所在域持登记要求的角色），或写入时在主体所在域持生效指派；写入时主体没走到终态 |
| `later_read` | 写入后 7 天内出现在某次取上下文里（`gov_world_context_packs.plan.taken`，含形成时带入的） |
| `later_cited` | 写入后 7 天内被之后的事件或快照引用 |

`later_read` 可以排除给定的读取主体：冷问题回归（`scripts/cold_questions/`）在生产上用运维主体 `ops-verify` 取上下文，
每跑一次 `gov_world_context_packs` 都多几行，不排除就会抬高「被读到」。名单只放主体 id，不进仓库：`--exclude-readers <文件>`
（一行一个，`#` 起是注释）或环境变量 `RULE_SCORES_EXCLUDE_READERS`（逗号或空白分隔），两处取并集；都没给就和以前一样。
排除了几个主体、去掉几次读，写在基线的 `excluded_readers`。app-host-1 上把名单放 `ops/rule-scores/exclude-readers`（容器里 10001 要读得到：`0444`，或属主 10001、`0440`），`run.sh` 见到就挂进去。

判法细节见 `rule_scores.py` 的模块说明。`later_*` 写入满 7 天才打，不满的下次重跑补上；满不满按取数时刻算。

只给最近 30 天的写入打分（11/19 起）：Langfuse 生产 trace 满 30 天整条删（`scripts/langfuse_daily/`），更老的写入再打分，
`publish.py` 找不到它的 trace，会在 `rule-scores-backfill` 里把删掉的补建回来。起算日不再由命令行给：`extract.sql`
用取数时刻减 30 天算出 `since`，和取数时刻一起写进 `extracted` 那一行；给了 `-v since` 直接报错退出，没跟着改的旧
`run.sh` 会失败而不是照旧补建。`rule_scores.py` 只取判定时刻往前 30 天内的写入，事实的 `since` 晚于这个窗口的开头就拒绝。

起算日另有下限 2026-10-31 16:00Z（新加坡 11/01 0 点）：`since` 取「取数时刻减 30 天」与它里晚的那个，`rule_scores.py`
的窗口开头同样取晚的那个（`SINCE_FLOOR`，测试守着和 `extract.sql` 的字面量一致）。第一轮人标取样的母体只取 11 月，
第二轮标注抽样（E2）和健康基线（E1）也按这个口径，掺进 10 月的写入会改变这两份。12/01 以后减 30 天就晚于下限，
下限不再起作用，留着无害。删除那边（`scripts/langfuse_daily/expire.py`）不受影响，照旧按现在减 30 天。

`not_corrected`（7 天内没被更正）本人 11/17 定先不打：11 月库里一条更正都没有，恒为过。要恢复从 git 历史取回。

## 为什么放在这里

离线作业，不进服务镜像（`scripts/` 只进 sdist，不进 wheel）：取数只读、要等 7 天、两路写入（插件与直调 HTTP）
一视同仁，都不适合放在请求路径上。三段分开，每段可单独重跑：

1. `extract.sql`：只读取事实（id、类型、时刻、计数，不取正文与人名），输出 JSONL。
2. `rule_scores.py`：纯计算，事实 → `scores.jsonl` 与基线 `baseline.{json,md}`。测试在 `tests/test_rule_scores.py`。
3. `publish.py`：按回执 id 找 trace，没有的在环境 `rule-scores-backfill` 补建，再写分数；默认只出计划，`--apply` 才写。
   分数 id 由「写入 id + 分数名 + 挂在哪一份（main 或第一轮样本）」确定地生成，重跑覆盖、不重复；补建过的 trace 不再建。

## 跑一遍

取数在 app-host-1 上用只读备份身份连 app-host-4，SQL 从本机经 stdin 送过去，结果回到本机；密码只在主机上从文件读：

```bash
ssh prod-host 'cd /srv/app/apps/tkos-prod-world-ontology && PGPASSWORD="$(cat secrets/postgres-backup.password)" PGOPTIONS="-c default_transaction_read_only=on" PGCONNECT_TIMEOUT=5 psql -X -q -h 192.0.2.64 -U tkos_prod_world_ontology_backup -d tkos_prod_world_ontology -v scope=a92430fd-e1fc-4a42-8a04-bc2faa0a34cc -f -' < scripts/rule_scores/extract.sql | grep -v '^$' > facts.jsonl
```

```bash
uv run python scripts/rule_scores/rule_scores.py --facts facts.jsonl --out out
```

```bash
uv run python scripts/rule_scores/publish.py --scores out/scores.jsonl --eval-samples traces.json --out out
```

`traces.json` 是第一轮 40 条样本的对照表（本机 `artifacts/langfuse-eval-round1-20261113/prod/traces.json`）。
确认计划后加 `--apply` 写入；写生产前先经本人同意。

## app-host-1 上的定时任务

每天的定时任务按 `deploy/world-02/ops/rule-scores/run.sh` 装在 `ops/rule-scores/`。钥匙是给定时任务的那一对，不是服务容器那对
（`secrets/langfuse-secret-key` 不挂）：公钥放 `ops/rule-scores/langfuse-public-key`，私钥放 `ops/rule-scores/langfuse-secret-key`
（属主 10001、`0440`），只挂进一次性容器。和 `ops/langfuse-daily/` 用同一对还是各一对，在主机上定。
