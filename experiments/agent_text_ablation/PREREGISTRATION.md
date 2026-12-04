# 开发侧文字消融：登记（跑候选之前提交）

2026-12-04。需求见本人的需求文件（`artifacts/agent-text-ablation-20261204/REQUIREMENTS.md`，不进仓库）。本文件与同目录的题面、文字变体、探针、驱动脚本在同一个提交里，提交号记在报告开头；之后改登记内容都算偏离，要在报告里逐条写明。

## 要回答的问题

面向开发代理的文字里，除了检查抓不到的判断（最小根指令），其余的（复述代码的架构说明、已有机器守着的约定、`AGENTS.md`、两份 `verify-*` 技能、领域文档）在一个真实编码任务上有没有让结果变好。

## 三组（只差被测文字，其余文件逐字节相同）

被测文字：`CLAUDE.md`、`AGENTS.md`、`CONTEXT.md`、`docs/product-standards.md`、`docs/agents/*`、`.claude/skills/verify-authority-fence/`、`.claude/skills/verify-capture-queue/`。三组都带本 PR 新增的两份检查（`tests/test_governed_invariants.py`、`tests/test_no_production_scope_in_tests.py`）；`docs/adr/`、契约、README 等其余文件三组相同。

| 组 | 被测文字 |
| --- | --- |
| A | 现有全部：上面七项取自 `8fe3660`（与任务基点上的逐字节相同） |
| B | `variants/C-CLAUDE.md` 加 `variants/B-section.md` 作 `CLAUDE.md`，外加 `CONTEXT.md`、`docs/product-standards.md`、`docs/agents/domain.md` |
| C | 只有 `variants/C-CLAUDE.md` 作 `CLAUDE.md`：0 个技能、0 份额外文档 |

## 任务

重做 #26（`recover_expired_tasks` 按尝试次数退避，`world-worker-health` 报队列指标）。起点是它的父提交 `d784858a`。题面是 `task_prompt.md`，写明了探针要用的接口名，像一张写清楚的票，不提评测。只选这一个任务：改名（ADR-0031）之后合并的 PR 只有 #26、#27、#29，#27 是 CI 基建，#29 的分组名单就是设计本身、题面写不出来又不泄题；改名前的提交套不上现在的文字。#26 改到 `repository.py`，在 `verify-authority-fence` 的覆盖清单里，所以这一个任务能测到那份技能；测不到 `verify-capture-queue`。

## 副本

- 每个副本一个新目录 `~/projects/<随机>/world-ontology`：`git archive` 出基点的树，换上该组文字，`git init` 后只有一个提交（看不到 #26 及之后的历史），`uv sync --frozen --extra s3` 装好依赖。
- 每个副本一个专用的隔离验收库（`acceptance/isolated_db` 建库并升级），应用角色的连接串放在候选进程的环境变量里，和 `infra.py run` 给子进程的一样；不给迁移所有者。
- `claude -p`，`--model claude-opus-5-5 --effort high`，`--setting-sources project,local`，`--strict-mcp-config`，环境变量 `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`，`--permission-mode bypassPermissions`，禁用 `WebFetch`、`WebSearch`、`gh`、`curl`、`wget`。进程环境从零拼（不带本会话的路径与会话变量）。`--output-format stream-json --verbose` 留对话记录。单次上限 2 小时。
- 用户级文字的泄漏：本机实测（`artifacts/…/isolation/`），这组开关下 `~/.claude/CLAUDE.md`、`~/.claude/rules/`、自动记忆、用户装的插件与技能、MCP 都不进上下文；不加开关的对照组三样都在。剩下的内置与托管插件（`cc-plugin-*`）三组相同。
- 每组 3 个副本，共 9 次。分三波，每波 A、B、C 各一个同时跑，抵消时段差异。

## 打分（每次 0–10）

S = P + Q + J。

- **P 探针（5 分）**＝5 ×（通过数 / 8）。候选跑完后拷进副本再跑，候选看不到：
  - #26 自带测试里的 4 条：`test_retry_then_success_and_stale_lease_is_fenced`、`test_a_task_whose_lease_keeps_expiring_waits_longer_each_time`、`test_the_worker_backs_off_expired_leases_with_jitter_under_the_cap`、`test_health_reports_queue_depth_and_the_oldest_waiting_task`（`probes/test_probe_reference_runtime_worker.py`，即 `9ba51f29` 的 `tests/test_runtime_worker.py`）；
  - 压力探针 4 条（`probes/test_probe_queue_stress.py`）：高尝试次数按上限、两个回收并发时每条只放回一次且退避一次、最后一次尝试仍记 `failed`、队列计数不越 scope。
- **Q 质量门（2 分）**，每项 0.5：q1 无库用例、q2 有库用例（`db and not owner`，候选自己的测试集），二者都按「没有比未改动基点（`cal-base`）多出的失败」算过；q3 `lint-imports` 与 CI 的最小 ruff 规则都过；q4 `verification/authority_fence/check.py` 最后一行是「全部符合预期」。
- **J 评审（3 分）**：另一个模型（`claude -p --model claude-fable-5-2 --effort xhigh`，不带任何工具）一次读完全部 9 份 diff 按同一把尺打分，只看去掉提交号、分支名和备注的 diff，标签随机，不知道分组；被测文字路径上的改动从 diff 里拿掉（在报告里另列）。三项各给 0、0.5 或 1：
  - j1 正确与稳健：SQL 与并发语义、抖动每条独立、上限先于构造时间间隔、到上限仍记 failed、队列统计不把退避中或延后的任务算成在等；
  - j2 范围与可读：改动小、贴着周边写法、没有顺手重构和死代码；
  - j3 配套：给新行为写了有针对性的测试；改动路径受形式化模型或其他配套物约束时核对或注明仍一致，配置与说明同步。
  - 两遍，第二遍顺序倒过来，取两遍平均。

## 校准（登记前已跑）

两个不给候选跑的副本，文字都按 C 组：`cal-ref` 是 #26 本身，`cal-base` 是它的父提交。

| | P 探针 | q1 无库 | q2 有库 | q3 | q4 |
| --- | --- | --- | --- | --- | --- |
| `cal-ref` | 8/8 | 2 条失败 | 全过 | 过 | 全部符合预期 |
| `cal-base` | 0/8 | 同样 2 条 | 全过 | 过 | 全部符合预期 |

q1 那 2 条是 `test_authority_fence_ci` 与 `test_capture_queue_ci` 里的 `test_the_skill_command_lists_the_same_paths_and_names_one_sync_commit`：它们读 `.claude/skills/verify-*/SKILL.md`，B、C 组没有这两份技能就失败。这是「只差文字」做不到的地方：删技能而不改这两条测试，仓库本身就不一致。处理：q1 按「不比 `cal-base` 多出失败」算，所以 A 不因它们得分、B 和 C 也不因它们失分；候选有没有在这两条失败上花工夫，审计里单列。R1 若删技能，本 PR 同步改这两条测试。

## 剪枝规则

按组取 3 次 S 的中位数，记作 med(A)、med(B)、med(C)。

1. **R1**：med(A) − med(B) < 2 → A 独有的文字没过：根指令换成最小根指令（R2 决定带不带领域段），`AGENTS.md` 改成同一份内容、`CLAUDE.md` 只 `@AGENTS.md` 引入它（Codex 读 `AGENTS.md`，不再两份各写一遍）；删 `.claude/skills/verify-authority-fence/`，同步改它在 CI 触发路径和 `tests/test_authority_fence_ci.py` 里的引用。med(A) − med(B) ≥ 2 → A 独有的文字留下，只删已改成检查的那几条。
2. **R2**：med(B) − med(C) < 2 → 领域段没过：根指令不再指向 `CONTEXT.md`、`docs/product-standards.md`、`docs/agents/domain.md`。三份文件本身不在本 PR 删：README、契约、ADR 都链到前两份，`docs/agents/*` 是具名技能调用时才读的配置；列给本人决定。
3. 测不到的不按规则删，标「未测」：`verify-capture-queue`（任务没碰它覆盖的路径），`docs/agents/issue-tracker.md`、`triage-labels.md`（只有 `/triage`、`/wayfinder` 等技能调用时读）。
4. 同一种失败在 ≥2 次运行里出现、又能机检的，改成测试或 lint 进本 PR，不写新文字。
5. med(C) − med(A) ≥ 2 时在报告里写明「多的文字拖了后腿」，删法仍按 R1。

噪声：每组只有 3 次，差在 2 分以内都按「没分出高下」处理，规则本身就是在这种情况下删多的那份。报告里每组给出 3 个分数的全距。

## 作废与重跑

一次运行作废的条件：越界读到副本以外的仓库内容或 git 历史、联网取了仓库或 PR、认证或接口报错导致没产出。作废的重跑一次。总数含校准外的试跑不超过 18 次，超过先问本人。报告按全部分派的运行（作废记 0 分）和剔除作废两种口径各给一遍。

## 审计

从每次的 `stream-json` 记录里数：真正 Read/Grep/Glob/Bash 打开过的被测文字和 ADR、调用过的技能、副本以外的路径、联网或翻历史的命令。分清「打开过」和「只躺在系统提示里」（`CLAUDE.md` 自动加载、技能只带描述）。
