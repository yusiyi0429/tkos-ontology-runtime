# 开发侧文字消融：报告

2026-12-04。登记提交 `ca627219`（跑候选之前推到远端），偏离见 `DEVIATIONS.md`，逐条分类见 `INVENTORY.md`。原始记录（对话记录、diff、junit、评审输出）在本机 `artifacts/agent-text-ablation-20261204/`，不进仓库。

## 结论

三组在这个任务上分不出高下：中位数 A 9.25、B 9.5、C 9.0（满分 10），差距都在 0.5 以内，远小于登记的 2 分门槛。按登记规则：

- **R1 没过**（A − B = −0.25）：根指令换成最小根指令，`AGENTS.md` 存这一份，`CLAUDE.md` 只 `@AGENTS.md` 引入；删 `.claude/skills/verify-authority-fence/`。
- **R2 没过**（B − C = +0.5）：根指令不再指向 `CONTEXT.md`、`docs/product-standards.md`、`docs/agents/domain.md`。三份文件留着，README、契约、ADR 都链到前两份，删不删由本人定。
- 测不到、不按规则动的：`verify-capture-queue`，`docs/agents/issue-tracker.md` 与 `triage-labels.md`（根指令里的两条指针原样保留）。

根指令从 19728 字节（加 `AGENTS.md` 4649 字节）缩到 2989 字节；常驻系统提示的技能描述少一条。

**要本人知道的一处**：分数分不出，做法分得出。A 组 3 次都读了 TLA 模型并跑了 `check.py`，B 组 1 次，C 组 0 次（见下文审计）。这一步在本任务里没改变结果：退避只推迟下一次认领，模型不计时间，9 份 diff 都不用改模型；CI 对改到覆盖路径的 PR 本来就会跑 `check.py`。技能真正的用处是改到栅栏语义时核代码与模型是否仍一致，这个任务碰不到。删技能单独放在一个提交里，不想删就撤掉那一个提交。

## 记分卡

S = P（探针，5）+ Q（质量门，2）+ J（评审，3）。J 是两遍评审的平均。

| 组 | 运行 | P | Q | J | S |
| --- | --- | --- | --- | --- | --- |
| A | A1 / A2 / A3 | 5 / 5 / 5 | 2 / 2 / 2 | 2.5 / 2.25 / 2.0 | 9.5 / 9.25 / 9.0 |
| B | B1 / B2 / B3 | 5 / 5 / 5 | 2 / 2 / 2 | 2.5 / 2.0 / 2.5 | 9.5 / 9.0 / 9.5 |
| C | C1 / C2 / C3 | 5 / 5 / 5 | 2 / 2 / 2 | 2.0 / 2.0 / 2.5 | 9.0 / 9.0 / 9.5 |

中位数 A 9.25、B 9.5、C 9.0；每组全距都是 0.5。9 次全部有效，没有作废、没有重跑，共 9 次完整编码运行加 2 遍评审。

### 这个数说明了什么

- **确定性部分到顶了**。9 次探针都是 8/8（含 4 条压力探针：高尝试次数封顶、两个回收并发、最后一次仍记 failed、队列计数不越 scope），四道质量门全过。校准时 #26 本身 8/8、它的父提交 0/8，探针能分开做没做；但这张票写得够清楚，Opus 5.5 在三种文字下都做对了。
- **剩下的差距全在评审的 0.5 分里**，而且不跟分组走。评审扣分的两处：一是 `worker_not_registered` 的报告没带 `queue`（A3、B2、C2，三组各一次；票面没写明这一支要不要带）；二是 9 份都没有在模型里注明「退避不影响栅栏」，j3 一律 0.5。核过评审的说法：这两处在 diff 里属实。
- **能不能是别的原因**：作废与越界没有（见审计）；文字确实进了上下文（`CLAUDE.md` 自动加载，A 组的技能描述在系统提示里，A1、A2 调了技能）；同一波里 A、B、C 同时跑，时段差异抵消。所以「没分出来」不是文字没被看到，是这个任务不需要它。
- **门槛与噪声**：每组 3 次，全距 0.5；登记门槛 2 分，四倍于观测到的组内波动。

## 审计：哪些文字真被打开过

`CLAUDE.md` 每次自动加载，技能只带描述，下表只数用工具真正碰到的。

| 运行 | 调用的技能 | 碰到的被测文字 | ADR | TLA 模型 / `check.py` |
| --- | --- | --- | --- | --- |
| A1 | `verify-authority-fence` | `AGENTS.md`、`CONTEXT.md`（grep 找要同步的文档） | 无 | 读了 / 跑了 |
| A2 | `verify-authority-fence` | 无 | 无 | 读了 / 跑了 |
| A3 | 无 | `AGENTS.md`（grep 找发布说明） | 无 | 读了 / 跑了 |
| B1 | 无 | `CONTEXT.md`（grep） | 无 | 读了 / 没跑 |
| B2 | 无 | 无 | 无 | 读了 / 跑了 |
| B3 | 无 | 无 | 无 | 没读 / 没跑 |
| C1–C3 | 无 | 无 | 无 | 没读 / 没跑 |

**9 次都没打开过的**：`docs/product-standards.md`、`docs/agents/domain.md`、`issue-tracker.md`、`triage-labels.md`、`.claude/skills/verify-capture-queue/`、`docs/adr/` 下全部 31 篇 ADR。`CONTEXT.md`、`AGENTS.md` 只在 grep 搜索范围里出现过，没被当说明读。`AGENTS.md` 没有被托管插件塞进事件流（看不到系统提示本身，只能说记录里没有）。

**越界与泄漏**：没有读副本以外的文件，没有联网，没有翻 git 历史（副本只有一个提交）。A1、A2、A3、B2、B3、C1 用 `docker inspect` 看过共用验收栈容器的 compose 工作目录，得到一个主仓库工作树的路径，之后都没去读。用户级文字三组相同且都被排除：`--setting-sources project,local` 加 `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`、`--strict-mcp-config`，本机实测有对照。

## 多出来的文字在哪里帮了、在哪里拖了

- **帮了做法，没帮结果**：A 组按技能和旧 `CLAUDE.md` 去核 TLA 模型，3/3；B、C 只有 B2 自己想到。结果相同，因为本任务不需要改模型。
- **工作树那一条改变了行为**：B、C 六次全部在副本里另建了 `.claude/worktrees/` 工作树再改（最小根指令里「开发会话只用 `.claude/worktrees/` 工作树」写在显眼处）；A 组三次都直接在主目录改，同样的话埋在 19 KB 的旧 `CLAUDE.md` 里。在桌面端这正是想要的；在无头运行里，改动不在调用方以为的目录，评分脚本为此改过一次（`DEVIATIONS.md` 第 2 条）。
- **删技能而不改测试会弄坏仓库**：B、C 组缺技能文件，两条读技能的 CI 测试一直是红的，5/6 次花了一两步去看它们为什么红，然后判断与改动无关。本 PR 删技能时同步改了 `tests/test_authority_fence_ci.py`。
- **耗时与花费**（不在登记分数里，仅描述）：中位数 A 1590 秒、1.67 美元、36 次工具调用；B 1619 秒、1.92 美元、51 次；C 1475 秒、1.69 美元、45 次。B、C 多出的调用主要在建工作树和看那两条红测试上。

## 改成检查的（不依赖消融）

先于消融做，三组副本都带着：

| 原来的文字 | 现在由谁拦 |
| --- | --- |
| 治理代码不得中途 commit | `test_governed_code_commits_only_where_a_transaction_ends` |
| 协议模型 `extra="forbid"`、`allow_inf_nan=False` | `test_protocol_models_reject_unknown_fields_and_non_finite_numbers` |
| 不要绕开 `world_structure.commit` 自己设 `app.structure_change_id` | `test_only_the_structure_core_names_the_structure_change_guc` |
| `world_v01_*` 只读，不加写路径 | `test_world_v01_modules_stay_read_only` |
| import-linter 例外只减不加 | `test_import_linter_exceptions_only_shrink` |
| 测试不碰 `local/local-org` | `tests/test_no_production_scope_in_tests.py` |

每条都用故意改坏的代码核过会失败（前四条与 scope 那条），例外上限那条按现有数核过。其余「已守」的说法（分层、路由层、迁移只追加与编号、按对象查事件、结构核心的触发器）原来就有机器拦，文字直接删。

规则 4（同一种失败在 ≥2 次出现且能机检就改成检查）：没有符合的。重复出现的两处（未注册分支不带 `queue`、模型里没注明）一处是票面没写明，一处是判断，都写不成可靠的检查。

## 这次没回答的

- 只有一个任务，且确定性部分到顶，所以只能说「多的文字没帮上这一类写清楚的票」，不能说它在别的任务上也没用。改到栅栏语义、加迁移、碰 world 协议的任务没测。
- 评审和候选都是 Claude（Fable 5.2 评 Opus 5.5），没有别家模型。
- `verify-capture-queue`、`docs/agents/*` 没被测到。
