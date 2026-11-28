---
name: verify-authority-fence
description: 用 TLA+ 模型核撤权栅栏、控制面停写和效果任务的租约：撤权一旦提交，治理动作不能再凭旧权限提交，外部效果也不能再凭旧权限发出；freeze-writes 一旦提交，在途的治理动作不能再凭停写前读到的支持登记落库；撤读授权一旦提交，之后的 world 读不能再凭它给出内容；租约过期的 worker 写不了任务状态。改了以下任一处时用：db.authenticate / acquire_fence 或栅栏的锁模式、任何撤权或改权限的路径（control.py、迁移 0043/0056 的 SQL 函数、revoke_assignment、revoke_read）、world_read_policy 的 load 或 reading（读策略与读授权在哪里读）、freeze_writes / set_registry / install_policy、protocol.py 的协议门或它在动作里的位置、登记表与策略表的外键、effects.governance_dispatch、repository.py 的认领/恢复/收尾、worker.run_once。评估把效果派发挪到栅栏外、加续租、跑多个 worker、读取改 FOR SHARE 时也用。
---

# 核撤权栅栏

模型在 `verification/authority_fence/`：`AuthorityFence.tla` 是规格，`AuthorityFence.cfg` 描述现有代码，`mutations/` 里每份配置关掉一道防线，`gaps/` 记录已知缺口，`check.py` 一次跑完全部配置。`freeze_lock_probe.py` 在真库上核停写那道防线依赖的锁行为（见下文）。

## 核的是什么

主规则：撤权一旦提交，之后不会再有治理动作凭被撤的权限提交，也不会再有外部效果凭被撤的角色发出。撤权包括吊销凭证、撤角色、换激活策略、改 source service 授权。
坏了会怎样：被撤权的人或 Agent 还能写进治理记录和回执，或者还能让效果接收端执行外部动作。

ADR-0006 的承诺是「撤权提交之后开始的事务，一律按新权限判定」「效果要按当前权限派发」。代码的做法是：每个治理事务和每次效果派发都先锁 `gov_scopes` 里这家公司那一行，锁住之后再读权限；每条撤权路径也先锁这一行，再改权限。

读授权规则（ADR-0029）：撤读授权（`revoke-read`）一提交，之后开始的读就不再凭它给出内容，与撤指派是同一保证。代码的做法同上：`world_read_policy.reading` 在 `db.authenticate` 取了栅栏之后、同一事务里 `load` 读策略与读授权，不跨事务留；`revoke_read` 先 `_advance_epoch` 锁 scope 行，再写撤销行。撤销提交前已取到栅栏的读按旧授权读完，它先于撤销提交。

停写规则：`freeze-writes`（以及用 `set-registry` 关写、用 `install-policy` 关建）提交之后，没有治理动作再凭停写之前读到的登记或策略提交。ADR-0008 的转正窗口先对每个 scope 停写、紧接着备份，靠的就是它：停写一返回，经协议门的写入就不会再落库。
这道防线代码里没有写明。三个命令都只调 `_require_scope`，不加锁，也不推进 `auth_epoch`。实际起作用的是迁移 0018 里登记表、策略表的 `scope_id REFERENCES gov_scopes`：命令 INSERT 时，外键检查对 `gov_scopes` 那一行取 `FOR KEY SHARE`，而栅栏是 `FOR UPDATE`，两者冲突。于是停写的 INSERT 要等在途的动作提交；INSERT 之后，新来取栅栏的动作要等停写提交，取到栅栏后读到的已是关掉的登记。栅栏改成 `FOR NO KEY UPDATE` 或 `FOR SHARE`，或者这两张表去掉外键，窗口就悄悄打开。

规则、守它的代码、关掉那道防线后会失败的变体配置：

| 规则 | 一句话 | 守它的代码 | 变体（`mutations/`） |
| --- | --- | --- | --- |
| `NoCommitAfterRevoke` | 撤权提交之后，没有动作凭被撤的凭证或角色提交 | `db.authenticate` 取栅栏后重读凭证、主体、角色 | `RecheckUnderFence` |
| | | 撤权路径先锁 scope 行（`_advance_epoch`，或 `FOR UPDATE`） | `RevokeTakesFence` |
| `NoEffectAfterRevoke` | 撤角色提交之后，没有 POST 凭被撤的角色发出 | `governance_dispatch` 在栅栏内重查主体与 `required_assignment_ids` | `DispatchRechecksAuthority` |
| | | `client.post` 在派发连接的 `with` 块里，栅栏还没放 | `PostUnderFence` |
| `NoReadAfterRevoke` | 撤读授权提交之后，没有读凭它给出内容 | `world_read_policy.reading` 在取栅栏之后、同一事务里 `load` 读授权 | `ReadScopeUnderFence` |
| | | `control.revoke_read` 先 `_advance_epoch` | `RevokeReadTakesFence` |
| `NoWriteAfterFreeze` | 停写提交之后，没有动作凭停写之前读到的登记或策略提交 | 停写的 INSERT 等栅栏：登记表、策略表的 `scope_id` 外键（迁移 0018），加上栅栏用 `FOR UPDATE` | `FreezeWaitsForFence` |
| | | 协议门在取栅栏之后读登记与策略：都在 `execute_action` 里调，`db.authenticate` 已取了栅栏；证据上传第二段在新取的栅栏内重查 | `GateUnderFence` |
| `OnlyLeaseHolderFinalizes` | 只有持有当前租约的 worker 能写任务状态 | `succeed_task`/`fail_task` 按 owner、token、未过期做 CAS | `FinalizeChecksLease` |
| `AttemptBound` | 尝试次数不超过 `max_attempts`，每次尝试至多一次 POST | `fail_task` 只在 `attempt < max_attempts` 时回 retryable | `RetryChecksAttempts` |
| `TerminalIsFinal` | succeeded、failed 之后不再变 | `claim_task` 只认领 queued、retryable | `ClaimOnlyOpen` |
| `SucceededMeansDelivered` | 记为 succeeded 的效果，接收端一定应用过 | `governance_dispatch` 检查 2xx，且回执里 `effect_key` 相符 | `AckChecked` |
| `EffectSettles` | 入队的效果最终会落到终态 | `run_once` 每轮先跑 `recover_expired_tasks` | `WorkerRecovers` |

`SucceededMeansDelivered` 要紧，是因为反馈的独立验收（`record_acceptance` 经 `service.resolution_scope`）要求相关效果全部 succeeded。

## 1. 先看改动碰没碰覆盖的代码

```bash
git diff --stat 45a22d8d4907e55e4a2494198f3fbd41282cd10c -- src/memory_service_runtime/governed/db.py src/memory_service_runtime/governed/service.py src/memory_service_runtime/governed/control.py src/memory_service_runtime/governed/protocol.py src/memory_service_runtime/governed/routes.py src/memory_service_runtime/governed/effects.py src/memory_service_runtime/repository.py src/memory_service_runtime/worker.py src/memory_service_runtime/governed/world_structure.py src/memory_service_runtime/governed/world_read_policy.py deploy/world-02/change_roles.py src/memory_service_app/migrations
```

命令里的路径就是 `verification/authority_fence/covered-paths.txt` 那一份（命令里写全，是为了能原样粘贴运行）。覆盖清单加减文件时三处一起改：那份文件、这条命令、CI 的触发路径（`.github/workflows/authority-fence.yml`）；`tests/test_authority_fence_ci.py` 守着三处一致。

这条命令里的提交就是下面「覆盖清单」记的同步提交。它拿工作区（已提交加未提交的改动）和同步提交比，看不到还没 `git add` 的新文件。有输出时，对照覆盖清单看改的是不是清单里的函数。迁移目录只能追加：新迁移用 `CREATE OR REPLACE` 改写清单里的 SQL 函数，也算碰到了。

还要找新增的改权限路径，下面这条搜索连新文件一起搜。每处命中都必须在改权限之前锁 scope 行，或者本来就跑在一个已经取了栅栏的治理事务里：

```bash
rg -n -i "revoked_at\s*=|expires_at\s*=\s*LEAST|SET active\s*=\s*false|INSERT INTO (public\.)?gov_(activation_policies|world_source_services|role_assignments)|UPDATE (public\.)?gov_(principals|role_assignments)" src deploy
```

在同步提交上，命中的每一处都核过：`control.py`、两份 SQL 函数、`world_structure.py`（`commit` 里先 `_lock_scope` 再推进 `auth_epoch`，结构接口与 `structure-apply` 共用）和 `deploy/world-02/change_roles.py` 都先锁 scope 行；`service.py` 的 `revoke_assignment` 跑在动作自己的栅栏里；`bootstrap.py`、`deploy/remote-production/db_admin.py`、`deploy/world-02/provision.py`、`deploy/world-lab/provision.py` 是建新 scope 时的初始写入，`world_structure._write` 的建域与授角色只增不撤，都不算撤权。

停写那道防线靠锁模式和外键，再搜两样。第一条在同步提交上命中 4 处（`db.authenticate`、`governance_dispatch`、`control._require_scope`、`world_structure._lock_scope`），之后控制面加的 `set_company_name`、`rename_tenant`（A27）又各命中 1 处，都只锁 scope 行、不改权限；每一处都必须是 `FOR UPDATE`；第二条在同步提交上没有命中，有命中就要看是不是动了那两张表的外键：

```bash
rg -n "FROM gov_scopes WHERE scope_id=%s.*FOR (NO KEY UPDATE|UPDATE|SHARE|KEY SHARE)" src/memory_service_runtime
rg -n -i "(ALTER|DROP)\s+TABLE\s+(IF EXISTS\s+)?(ONLY\s+)?(public\.)?gov_protocol_(support_registry|policies)\b" src/memory_service_app/migrations
```

新增改登记或改策略的写法（新命令、SQL 函数，或把现有命令改成 UPDATE、换表），要么 INSERT 进带 `scope_id` 外键的这两张表，要么先锁 scope 行。两样都不是，就等于 `FreezeWaitsForFence = FALSE`。协议门的调用挪到 `db.authenticate` 之前，就等于 `GateUnderFence = FALSE`。

改了锁模式、这两张表的外键，或者 PostgreSQL 升了大版本，除了跑模型，还要在真库上跑 `freeze_lock_probe.py`：

```bash
.venv/bin/python -m acceptance.isolated_db.database create --env-file .runtime-acceptance/env.json --private <新目录>/private --output <新目录>/out
.venv/bin/python -m acceptance.isolated_db.database upgrade --env-file <新目录>/private/env.json --output <新目录>/up
.venv/bin/python verification/authority_fence/freeze_lock_probe.py <新目录>/private/env.json
```

它要 `infra.py up` 起的隔离验收栈，不连 Clark 联动栈。六组：栅栏照代码时，三个命令都被在途动作挡住；栅栏换成 `FOR NO KEY UPDATE` 时都不等（对照组，对应 `FreezeWaitsForFence` 的反例）。最后一行是「全部符合预期」才算过。

没碰到覆盖的代码，就到此为止。

## 2. 跑

```bash
uv run python verification/authority_fence/check.py
```

大约 20 秒。最后一行是「全部符合预期」才算过。PR 或 main 改到上面那份路径清单、模型或本说明时，CI 自动跑这一条，并在 PR 上列出改到了哪些被覆盖的文件。CI 过了只说明模型自洽：第 1 步的对照、第 3、4 步的判断仍要人做。`--trace` 打出每个失败配置的反例；在后面加配置名，只跑那几份，比如 `check.py --trace AuthorityFence PostUnderFence`。

工具是钉死版本的：TLC 2.19（`tla2tools` 1.7.4，带 sha256 校验）和 Java `zulu-21.50.19.0`，都经 mise 取。脚本不会自己安装；找不到时会打印 `mise install` 命令，要不要装由本人决定。

每一行是一份配置：

- `AuthorityFence.cfg`：现有代码，期望 `pass`。3 个 worker，`MaxAttempts = 3`，约 27 万个状态（`check.py` 以前报的是 TLC 第一条进度行里的数，不是最后的总数）。
- `mutations/*.cfg`：期望 `violates <规则>`。只有关掉的那道防线守着这条规则时，它才会失败。
- `gaps/*.cfg`：已知缺口，期望 `violates`，见下文。

读每份结果（包括通过的）都用 pstack 的 `/statechart` skill（Claude Code 里是 `/pstack:statechart`）。它把每条违反画成最短路径，用平实的话写出来；配置通过时，它画出状态之间怎么走。变量名对读者没有意义，要按它的说明写一个视图，箭头上的字可以照第 3 步的步骤表写。把它的输出交给本人，不要直接贴 TLC 原文。

## 3. 分清真 bug 和模型错

- **`AuthorityFence.cfg` 失败**：拿反例逐步对照下面的步骤表，在代码里走一遍。每一步代码都允许，而且顺序也允许，就是真 bug：用代码的话报告这条路径，不要削弱规则，也不要为了让检查通过去改模型。只要有一步代码不允许（比如模型让撤权在别人持有栅栏时提交了），就是模型错了：把那个动作的使能条件改得和代码一致，再重跑。
- **某份 `mutations/` 配置变成 `pass`**：模型已经察觉不到这道防线被拿掉。通常是有人合并了步骤，或者改了动作的条件。要修的是模型，不是变体。
- **`gaps/` 配置变成 `pass`**：缺口可能已经补上了。先在代码里确认，再把期望改成 `pass`，把这条规则挪进 `AuthorityFence.cfg` 的 `INVARIANTS`。

步骤表（模型里的动作 → 代码）：

| 动作 | 代码 |
| --- | --- |
| `ActLookup` | `db.authenticate` 取栅栏之前，按摘要查 `gov_credentials` |
| `ActFence` / `ActBusy` | `db.acquire_fence`；超过 `GOVERNED_LOCK_TIMEOUT_MS` 答 `SERVICE_BUSY` |
| `ActRecheck` | 读（`act.kind = "read"`）：`world_read_policy.reading` 的 `load` 读读策略、读授权与撤销，不经协议门。取栅栏后：`authenticate` 重读凭证与主体，`_assignments`、`authorize_domain`；`execute_action` 的各步（`authorize` 判权之后、`add_dependency`、建对象）调协议门（`gate_target_action`、`gate_dependency`、`resolve_creation`、`gate_world_action`），读对象绑定、创建策略、支持登记；`service.recheck_final_barrier`（只重查权限，不再读登记） |
| `ActCommit` | `service.finish` 写回执，`_enqueue_effects` → `enqueue_task`，同一事务提交；读：读面出完投影，事务提交后交出答复 |
| `RevFence` / `RevCommit` | `control._advance_epoch` 或 `FOR UPDATE gov_scopes`，然后写 `revoked_at`、`active=false`、新策略版本或读授权的撤销行（`revoke_read`），提交 |
| `FrzInsert` | `control.freeze_writes` / `set_registry` / `install_policy` 的第一条 INSERT（`gov_protocol_support_registry` 或 `gov_protocol_policies`）：外键检查对 `gov_scopes` 那一行取 `FOR KEY SHARE`，等在途的栅栏持有者提交；之前的 `_require_scope`、读当前登记都不加锁 |
| `FrzCommit` | 记 `gov_protocol_control_events`，提交，放掉 `FOR KEY SHARE`；CLI 这时才返回 |
| `Recover` | `repository.recover_expired_tasks` |
| `Claim` | `repository.claim_task` |
| `Fence` / `FenceBusy` | `effects.governance_dispatch` 里的 `db.acquire_fence`；超时是可重试的 `governance_effect_unavailable` |
| `Recheck` | `governance_dispatch` 重查主体、`required_assignment_ids`、对象绑定、`authorize_domain` |
| `Post` | `client.post`，带 `Idempotency-Key: <receipt_id>:<task_id>` |
| `Release` | 派发连接的 `with` 块结束：提交，放栅栏 |
| `Finalize` | `repository.succeed_task` / `fail_task` |
| `Crash` / `Expire` | 进程或连接死掉，未提交的事务回滚；`lease_expires_at` 到期（不续租） |

## 4. 有意改了行为时，让模型跟上

- **拿掉或换掉表里的一道防线**：在 `AuthorityFence.cfg` 里把对应开关设成 `FALSE`，跑 `check.py AuthorityFence`，看哪条规则失败。失败的那条就是这次改动的代价，要交给本人定，不能删规则。如果改动换上了另一道防线，就在 `.tla` 里写出新防线的步骤，并加一份 `mutations/` 配置，证明关掉新防线时规则会失败。
- **新增一条撤权路径**：它要么先锁 scope 行（对应 `RevFence`），要么跑在已经取了栅栏的治理事务里。两样都不是，就等于 `RevokeTakesFence = FALSE`。
- **把停写的防线写明**（比如三个命令改成 `_require_scope(..., lock=True)`，或先 `_advance_epoch`）：模型不用改，`FrzInsert` 照样与栅栏互斥，只是锁拿得更早；`FreezeWaitsForFence` 的注释与上面「核的是什么」改成指向新代码。之后外键与锁模式就不再是这道防线的唯一依据。
- **改了步骤顺序或事务边界**（比如按 ADR-0006 第 5 条把效果调用挪到提交之后，或者加续租）：改 `.tla` 里对应的动作，让每个不可分的步骤仍是代码里一个不可分的步骤。注释里写明它对应的代码。
- 每份配置第二行的 `\* expect:` 写着期望结果，`check.py` 就按这一行判。新加配置也要写这一行。
- 确认模型仍然描述新提交的代码之后，再把下面的同步提交挪到那个提交。没确认就不要挪。

## 范围与假设

核过的：现有代码的配置是 3 个 worker、`MaxAttempts = 3`、一个治理动作或一次凭读授权的读（两种都穷举；动作带一条 `governance.dispatch` 效果）、一次撤权（凭证、角色或读授权，三种都穷举）、一次停写（`freeze-writes`；`set-registry` 关写、`install-policy` 关建的步骤相同）。在这个范围内，所有交错都查过，包括崩溃、等锁超时、任意时刻的租约过期，以及接收端的各种答复（应用了但响应丢失、5xx、4xx、回执不对）。一次通过只说明这个模型在这个范围内成立，不代表整个系统都对。

假设：

- PostgreSQL 的隔离级别是 READ COMMITTED（默认，治理路径没有改）。取栅栏之后的每条语句都能看到之前已经提交的撤权与停写。
- 行锁 `FOR UPDATE` 在事务结束时释放；进程死掉时，数据库回滚它的事务。
- 外键检查对被引用的行取 `FOR KEY SHARE`，它与 `FOR UPDATE` 冲突，与 `FOR NO KEY UPDATE` 不冲突。这是 PostgreSQL 的行锁规则。2026-11-10 用 `freeze_lock_probe.py` 在隔离验收栈（PostgreSQL 17.10）、当时的同步提交 `62935a1` 的源码上测过：三个命令都等在 `Lock/transactionid` 上，阻塞者是在途动作，卡住的是那条 INSERT。之后栅栏的锁模式和这两张表的外键没有改过，没有重跑。
- 模型把停写与撤权也当成互斥。代码里 `FOR KEY SHARE` 与 `_advance_epoch` 的 UPDATE 并不冲突，模型只少了两者同时持锁的交错，它们改的东西互不相干。
- 接收端按 `Idempotency-Key` 持久去重，这是部署要求（`docs/deployment.md`），模型没有核接收端。

没覆盖的：

- 自然到期，即 `expires_at`、`valid_to` 到点。这种到期不经过栅栏，代码靠 `recheck_final_barrier` 在提交前再查一次；从这次复查到提交之间的窗口不在模型里。控制面的 `set-credential-expiry`（ADR-0028）只把当前有效凭证的到期取消，或定到至少一天以后，提交时不收回权限，也属于这一类，所以不推进 `auth_epoch`。迁移 0068 改写 `gov_oauth_exchange` 只改了新凭证的 `expires_at`，吊销同 client 旧凭证那一段（先锁 scope 行、推进 `auth_epoch`）原样保留。
- 对象绑定的改动（`backfill-legacy`、`upgrade-world` 的重绑）。`upgrade-world` 先推进 `auth_epoch`，本身与在途事务串行；`backfill-legacy` 只给没有绑定的对象补绑定，这些对象原本就写不进去。
- 效果派发那一侧的停写：`gate_effect_dispatch` 在栅栏内也查 `can_write`，派发的栅栏同样是 `FOR UPDATE`，按同样的道理与停写串行。这一步没进模型，派发端的 `Recheck` 不看登记。
- 不读支持登记的写入。停写本来就拦不住它们，冻结之前之后都照写。按代码搜索（没逐条跑过）：本人应用的工作项与草稿（`gov_world_app_work_items`）、来源导入与选择、来源运行记录、来源通知的绑定与订阅、workspace 的事件与回执、取上下文的留痕（`gov_context_snapshots`、`gov_world_context_packs`）、凭证使用记录、登录与 OAuth 的 SQL 函数。它们落成治理记录的那一步才走协议门。所以 ADR-0008 窗口里的「全实例只停写」对这些行不成立：窗口内若靠整库恢复回退，窗口里写进来的这些行会一起丢。
- 时间：租约秒数、重试间隔、超时上限都不计，任何时刻都可能过期或超时。
- 一个动作带多条效果、多次撤权、跨公司的连接池争用。
- 读接口里读授权以外的权限变化（读策略换版、指派到期）与读面怎么判级；证据两段上传（ADR-0006 第 3 条）、source notification 等别的任务类型。
- 吊销凭证拦不下已经入队的效果：派发时复查的是回执里主体的角色，不查提交动作用的那枚凭证（代码如此，`CLAUDE.md` 也这样写），模型照此建模。

## 已知缺口（不是代码的承诺）

`gaps/NoPostAfterTaskFailed.cfg` 期望失败。它说的是：任务已经记为 failed，一个还在半路的 worker 照样会把 POST 发出去。原因是派发前不复核租约，租约也不续。最短路径（`MaxAttempts = 2`）：

1. 动作提交，效果入队。
2. worker 甲认领（第 1 次）。
3. 甲的租约到期，比如甲卡住超过 30 秒。
4. 甲取到栅栏。
5. worker 乙跑 `recover_expired_tasks`，把任务放回 retryable，再认领（第 2 次，已到上限）。
6. 乙等栅栏超时（栅栏在甲手里），按可重试失败收尾。次数已到上限，任务记为 failed。
7. 甲复核权限通过，照样 POST。接收端执行了这条效果，回执里它却是 failed，而 failed 是终态。

这条路径要求两个 worker 连着同一个库（一个 worker 领整库所有 scope 的任务，部署默认只有一个），或者旧进程卡住期间新进程接手。它没有越过撤权栅栏，主规则仍然成立。如果有人加了续租，或者在 POST 之前复核租约，这份配置可能变成 `pass`，见第 3 步。

## 覆盖清单与同步提交

同步提交：`45a22d8d4907e55e4a2494198f3fbd41282cd10c`。2026-11-28 公开版改写历史后原同步提交不存在，换成它在改写后历史里的对应提交（同为 #408 的压缩合并），被覆盖文件与原提交只差公开版重钉的契约哈希，和迁移 0065、`control.py` 里企业邮箱域名换成 `example.com` 的脱敏（登录账号匹配，不碰栅栏、登记表与策略表），没有挪同步点。上次在这个提交上确认过：模型描述的就是下列代码。2026-11-17 从 `62935a1` 挪过来，模型不用改：#245 退役 world 0.1 写入、Method、A2、A3，协议门删掉这几家的分支，开头加了只查编译期常量的 `refuse_retired`，留下的路径照旧在栅栏内读登记与策略；`acquire_fence`、`_governed` 只改了计时与追踪的记法；Worker 的新连接先核库名与身份（`db.check_identity`），`run_once` 没动；控制面新增的 `add-login-account`、`link-feishu`、`unlink-feishu` 先锁 scope 行，不改权限；迁移 0064、0065 不碰登记表、策略表和下表的 SQL 函数。

2026-11-29 读授权进模型（ADR-0029 读隔离 2b）：动作可以是一次凭读授权的读，撤权可以是撤读授权，加了 `NoReadAfterRevoke` 与两份变体。对照代码核过：`world_read_policy.reading` 在 `db.transaction` 的 `db.authenticate` 取栅栏之后调 `load`（与代读的 `read_as`），读授权不跨事务留；`control.revoke_read` 先 `_advance_epoch` 再写撤销行；迁移 0069 起读授权三张表没有改。#5、#7 加的命令与读面在同步提交之后，同步提交没有挪：要挪到合进 main 之后的那个提交，届时再对一遍。

| 文件 | 函数 |
| --- | --- |
| `src/memory_service_runtime/governed/db.py` | `authenticate`、`acquire_fence`（栅栏的锁模式 `FOR UPDATE`）、`_assignments`、`authorize_domain`、`set_timeouts`、`_governed` |
| `src/memory_service_runtime/governed/service.py` | `ActionExecution.authorize`（协议门在判权之后）、`finish`、`_enqueue_effects`、`recheck_final_barrier`、`revoke_assignment`、`execute_action` |
| `src/memory_service_runtime/governed/protocol.py` | `current_registry`、`creation_policy`、`_check_registry`、`gate_target_action`、`gate_world_action`、`gate_dependency`、`resolve_creation`、`evidence_protocol_fields`；`service.py`、`world_v02.py`、`world_v03.py` 的执行类在 `execute_action` 的各步里调这些门 |
| `src/memory_service_runtime/governed/routes.py` | `evidence_create`（第二段在新取的栅栏内重查登记） |
| `src/memory_service_runtime/governed/control.py` | `_require_scope`、`_advance_epoch`、`revoke_credential`、`rotate_credential`、`install_activation_policy`、`upgrade_world`、`configure_source_service`、`disable_source_service`、`freeze_writes`、`set_registry`、`install_policy`（`_append_policy`、`_append_registry`）、`install_structure_policy`、`structure_apply`、`revoke_read` |
| `src/memory_service_runtime/governed/world_structure.py` | `_lock_scope`、`commit`、`_write`、`apply_as_control_plane` |
| `src/memory_service_runtime/governed/world_read_policy.py` | `reading`、`load`、`read_as`（读策略与读授权在取栅栏之后、同一事务里读） |
| `deploy/world-02/change_roles.py` | 停用指派之前推进 `auth_epoch`（只用在没交给结构核心的 scope） |
| `src/memory_service_app/migrations/0018_method_protocol.sql` | `gov_protocol_support_registry`、`gov_protocol_policies` 的 `scope_id REFERENCES gov_scopes` |
| `src/memory_service_app/migrations/0043_credential_invites.sql` | `gov_claim_credential` |
| `src/memory_service_app/migrations/0056_oauth_device_clients.sql` | `gov_oauth_exchange`（改写了 0044 的同名函数）、`gov_oauth_revoke` |
| `src/memory_service_runtime/governed/effects.py` | `governance_dispatch` |
| `src/memory_service_runtime/repository.py` | `enqueue_task`、`claim_task`、`recover_expired_tasks`、`succeed_task`、`fail_task` |
| `src/memory_service_runtime/worker.py` | `RuntimeWorker.run_once` |
