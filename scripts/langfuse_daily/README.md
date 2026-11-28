# Langfuse 生产数据：每日汇总与满 30 天删除

world 的 Langfuse 生产项目 `tkos-prod-world-ontology` 只留 30 天（11/19 本人定，原来是 90 天）。两个脚本：

| 脚本 | 做什么 | 写 Langfuse 吗 |
| --- | --- | --- |
| `daily.py` | 取一天（新加坡自然日）`production` 的节点（不取 io），按接入方、客户端、工具名或路由模板分组，记调用数、按错误码的失败数、耗时 p50/p95、空读、取上下文、回执，一天一行写进 `summary-YYYY-MM.jsonl` | 只读 |
| `expire.py` | 整条删满 30 天的 trace：全部节点和分数都在 `production`、`rule-scores-backfill` 里，全部节点都早于「现在减 30 天」 | 默认只出计划，`--apply` 才删 |

判法细节见两个脚本的模块说明，共用的常量（项目、钥匙目录、时区、`RETENTION`、文件名）在 `lf_common.py`。

## 为什么这样

- 取上下文的整包在 world 库 `gov_world_context_packs` 里留保留期（默认 90 天，ADR-0030），长于这里的 30 天，
  效用分（`later_read`）从库里算，Langfuse 不必长期留全文；
  接入方健康要看长期趋势，所以删之前每天留一行只含计数的汇总。汇总不带 userId、principal、名字、trace id 和任何正文。
- 自建的 Langfuse 不能按项目自动删（企业版功能），只能调 `DELETE /api/public/traces`，由它的 worker 删掉 events、scores
  与 `blob_storage_file_log` 记过的 S3 文件。
- 环境白名单写死在 `expire.py`，命令行改不了：`eval-round1` 和以后的样本环境一律不删。`DELETE /api/public/traces` 删的是整条 trace
  的全部节点和分数，所以一个 trace 只要有一个节点或分数在别的环境，或有一个节点不早于阈值（runtime-api 把客户端带来的
  X-Request-ID 直接当 trace id，同一个 id 后来可能又有新根），就整条留；计划的 `keep` 按这几种原因分开列。
- 删之前核汇总：`production` 要删的每一天，`--data` 里都要有那天的一行，且那一行的 `traces` 不少于这次要删的那天的条数；
  缺行或条数不够（含 0）就停（退出码 3），一条都不删，计划的 `uncovered_days` 写明是哪种。`daily.py` 不重算已进删除范围的日子，
  免得拿删了一半的数据盖掉原来那一行，所以停在这里的日子要人来看。11/11 那天的汇总要在 12/11 0 点（新加坡）之前补完。
- 规则分（`scripts/rule_scores/`）同步改成只给最近 30 天的写入打分，否则删掉的 trace 第二天会被它在 `rule-scores-backfill` 里补建回来。
  三处的 30 天由测试守着一致。

## 跑一遍

钥匙从 `~/.tkos/langfuse/tkos-prod-world-ontology.{public,secret}-key` 读，不打印。

```bash
uv run python scripts/langfuse_daily/daily.py --data DIR                                    # 昨天
uv run python scripts/langfuse_daily/daily.py --data DIR --from 2026-11-11 --to 2026-11-18  # 补跑，含两端；重跑替换同一天
uv run python scripts/langfuse_daily/expire.py --data DIR                                   # 只出计划
uv run python scripts/langfuse_daily/expire.py --data DIR --apply                           # 删，往 DIR/deleted-YYYY-MM.jsonl 记一行
```

两个脚本的参数都不收缩写（`--app` 不等于 `--apply`），给错了退出码 2。`expire.py` 的退出码：

- 0 正常；
- 3 有要删的 `production` 日子汇总缺行或条数不够，什么都没删；
- 4 删除接口回了非 2xx 或抛了异常（连不上、答复读到一半断了……），停在那一批，那一批也记进删除记录；
- 5 钥匙所属的项目不是 `tkos-prod-world-ontology`，什么都没取、没删（只出计划时也一样）。`daily.py` 取数前也核这一条，
  同样退出码 5、什么都不取不写。

删除是 Langfuse 异步做的，没删掉的下次还会列出来，再删一次无害。

## 装到 app-host-1

运行脚本的模板在 `deploy/world-02/ops/langfuse-daily/run.sh`（规则分的在 `deploy/world-02/ops/rule-scores/run.sh`），写法同规则分：
用正在跑的 runtime-api 镜像起一次性容器，私钥只挂进容器，代码只读挂进去，`data/` 是唯一可写的目录。crontab 不在仓库里改。
两份 `run.sh` 都只认不带参数（真跑）和 `--dry-run`，别的参数打印用法、退出码 2，什么都不做。

每晚的 `run.sh` 汇总最近 7 天（新加坡日期，到昨天），重跑覆盖同一天：主机漏跑一两晚、晚到的数据，第二天都补上。

首次装的顺序：

1. 把本目录的 `lf_common.py`、`daily.py`、`expire.py`、`README.md` 拷到 `ops/langfuse-daily/code/`，生成 `code/SHA256SUMS`；
   公钥放 `ops/langfuse-daily/langfuse-public-key`，私钥放 `ops/langfuse-daily/langfuse-secret-key`（属主 10001、`0440`）。
   这对钥匙是给定时任务的，不是服务容器那对（`secrets/langfuse-secret-key` 不挂）；和规则分用同一对还是各一对，在主机上定。
2. 先补跑 11/11 起的汇总（命令在 `run.sh` 头注释里，套着 `flock`，不和定时任务同时写），核 `data/summary-*.jsonl` 每天一行。
3. `run.sh --dry-run` 看删除计划：项目名、要删的条数、时刻范围、按原因保留的条数、有没有汇总没覆盖的日子。
4. 第一次真删之前经本人同意，再装 crontab：新加坡时间 01:30，要在规则分 05:20 开始之前跑完（删除落在规则分取数和
   `publish.py` 查回执之间时，30 天边上刚删掉 trace 的写入会被补建进 `rule-scores-backfill`）。

规则分那边同时换上新的 `scripts/rule_scores/` 和去掉 `-v since` 的 `run.sh`：只换一边的话，`extract.sql` 会报错退出，不会悄悄补建。
