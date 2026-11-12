# tkos.world/0.3 独立 API 验收矩阵

合成身份的真实 HTTP／PostgreSQL 验收（票 #176）：真 API 进程、隔离库、控制面命令、prepare 与 commit 驱动每个动作。业务成功只来自 `/v1/actions/prepare` 与 `/v1/actions`；SQL 只用于播种身份、独立核对与回滚的数据库探针；原地升级用控制面命令 `tkos-governed-control upgrade-world`（经安装后的命令入口）。每个拒绝用例都在它能到达的入口上核对 scope 的库快照不变。不运行真实模型。

参照 0.2 的独立矩阵（`acceptance/world_v02/`，锁版时的执行记录，本目录只导入它的安装函数，不改它）。契约以 `docs/contracts/tkos-world-0.3.md` 为准，原地升级以 ADR-0011 为准。是否锁版按登记的 `status` 判（`frozen` 为已锁版），钉定的修订与哈希一律从 `docs/contracts/world-profile-0.3.json` 与登记读，不写死。

## 判定规则

- 矩阵在 `matrix.py`，格由 0.3 登记（与升级要解释的 0.2 登记）推出，分票面十六项：
  - 每个动作（0.3 登记的 35 个）×{通过，拒绝}；每张 0.3 状态表（登记 `lifecycles` 与 `issue.lifecycle`）的每一行 ×{进入，拒绝，幂等}，定义同 0.2：进入是由「谁记」记下、读回进入状态与推出它的事件；拒绝是记录者不符，库快照不变；幂等是同键重放返回原回执、不写第二条，换键再记不再推进状态；
  - 每个守卫（登记 `guards`）×{成立时放行，不成立时拒绝}；
  - 升级的对照表：0.2 登记里每个类型的每个状态（加 Issue，39 个）升级后读成什么（契约第 1.3 节），另有干跑计数、带过去的一轮、升级不记事件、`upgraded_from` 的去掉与重现；
  - 其余各项（读侧、分界上的规则、没切的客户端、回执重放、控制面、数据库约束、跨版本查询、结构化字段、代记、计划改动的规则、Agent 面、同库回归）的主题格，能从登记枚举的就从登记推：0.2 的 32 个动作与它们在第 1.2 节的错误码、0.2 里能开一轮的类型、开在被映射状态里的一轮、形成期带候选的类型、0.2 与 0.3 各自独有的事件种类、0.3 才能代记的 0.2 种类、0.3 新增的组件类型与属性、两版的委托族。
- `CHECKS` 是「场景 → 检查名 → 它证明的格」的对照，场景就是报告里的组，每条检查只属于一个场景，可以不证明任何格，但必须列在里面。不适用的格在 `NOT_APPLICABLE` 写明理由（`round_complete`、`round_incomplete` 互补，「不成立时拒绝」不适用）。服务与契约不符的格记在 `DEVIATIONS`（格、期望、实际、复现），不配检查、算未覆盖；现在为空。
- `report.json` 的 `passed` 只有在全部检查通过、全部场景跑完、矩阵没有未覆盖的格、没有矩阵外或放错场景的检查、列了的检查都跑了、源码运行中不变时才为 true，此时退出码为 0。`world_v03_accepted` 只有在 `passed` 为 true、且用 `--commit` 钉定了提交时才为 true：开跑前与跑完后整个工作区都要与该提交一致，报告记下 `source_commit` 与钉定的七个文件的 SHA256（`frozen_files`）。不给 `--commit` 是开发运行。同目录的 `report.md` 是中文报告，已执行、跳过、未验证分开写；新建库上同库回归一项为空真，「未验证」里会写明。
- `tests/test_world_v03_acceptance_matrix.py`（无库）守着：格数由登记推出、每格被列了的检查证明或写明不适用或记为不符、各场景函数里的 `check(...)` 都列在它的场景下、判定逻辑、走法的记录者表、验收不导入被测实现。

## 场景与实际驱动的路径

按跑的顺序。演练 scope 按 world-02 的形态（`deploy/world-02/spec.example.json`）owner SQL 播种：公司域与 E&O、Agents、运营三个责任单元，CEO、三个单元的 DRI、两位 Mission DRI、Task DRI、两个单元的 IC、公司域的 IC、天枢的服务主体、Co-Agent、执行 Agent，另有一位之后会被撤掉指派的人。另起一个一直留在 0.2 的对照 scope。0.1 的写入已退役（#245），新建库上不再造 0.1 的 scope，0.1 的读历史在同库回归里核。

1. `migration`：0041 作为升级的一步应用、重复为空，库里应用过的迁移正好是源码的迁移；库里的 world 迁移逐个对得上源码（文件名与 SHA256）；事件约束分开管 0.2 与 0.3 的行；开跑前已有的事件都是 0.1、0.2 的行（同库回归时是 0.2 验收留下的），并记下开跑前每个 scope 的行指纹。
2. `seed`：两个 scope 经控制面 CLI 装 0.2（激活策略从登记现建，含验收通过、退回）；演练 scope 经 0.2 的 HTTP 把对象推到 0.2 的每一个状态（Strategy 草稿里指定的一轮、已达成判断、已生效且开了带候选的一轮；长期目标、周期目标各状态，含一轮与形成期候选；Mission 十三个、Task 十个、Activity 七个，含开在已成立、进行中、已交付、调整中的一轮与形成期候选；七个问题组件停在问题状态表的各状态；四个族的 0.2 委托与一条代记的取消；公司复盘已确认，之后的周期目标都以它为依据），留下几条 0.2 命令的请求体与回执；设了 `auto` 的 MCP 在升级前认出 0.2；升级前把每个对象读一遍。
3. `upgrade`：0.3 profile 的登记或契约字节不符整体拒绝、什么都不留；`upgrade-world` 经安装后的命令入口先干跑——计数、形成期候选与每个对象的映射与按 0.2 读出的状态算的一致，带过去的一轮等于 0.2 读投影 `business.round` 不为空的对象数（含 Strategy 草稿与已达成判断时的一轮），干跑不写库；`--to` 别的版本被拒（创建策略不默认 0.2 的 scope 被拒，在 `regression` 里对同库回归留下的 0.1 scope 核）；升级与干跑同数，写下的每一行同一个事务号（xmin），一条 `upgrade_world` 控制面事件带着计数；profile 钉住契约与登记字节，0.3 支持登记列齐 35 个动作，创建策略默认 0.3，各域激活策略是 0.3 的一版（写明契约版本、没有验收通过与退回），0.2 支持登记照旧列出动作、写开关关掉，每个对象追加第 2 版绑定到 0.3、旧行保留；第二次升级（干跑也一样）`WORLD_ALREADY_UPGRADED`、什么都不写；对照 scope 不动。
4. `mapping`：升级后、任何 0.3 写入之前再读一遍：39 个 0.2 状态逐个按对照表读成 0.3 状态，被映射的带 `upgraded_from`、推出它的事件不变；升级不记 world 事件、不写回执；版本、一轮、正式内容指针与写下的内容不变（块类与 0.3 新增的空块不算改动）；取事件逐条不变、按每行的版本解释（0.2 的验收通过、退回照常读出）；解释标签 `world_v0_3`；列对象头与取上下文写明升级前的状态。
5. `database`：owner 回滚事务里的探针（照 `acceptance/protocol_a1_independent/db_probe_specs.py` 与 `tests/test_migrations.py` 的两条 0041 用例）：重绑回 0.2、同版本重绑、跳号、重绑到哈希不符的 0.3 profile、新对象绑伪造的 0.3 profile、控制面关着（55000）、应用角色带上控制面设置（55000）、已在 0.3 的对象再重绑都被拒，核对 SQLSTATE 与信息；0.3 的行写 accept、reject，0.2 的行写 complete 等四个 0.3 种类，0.2 的行代记建对象、修订，都被对应的约束拒；对照：0.2→0.3 的下一版重绑放行，0.3 的行写 0.3 的种类、代记建对象放行。
6. `unswitched_clients`：请求声明 0.2，对升级后的对象记 0.2 登记的每一个动作（记录者与参数都是升级前能记成功的）：验收通过、退回 `FORBIDDEN`，其余有目标的 `PROTOCOL_BINDING_CONFLICT`，建对象、写快照 `PROTOCOL_NOT_SUPPORTED`，外部事件、委托、问题 `PROTOCOL_WRITE_DISABLED`；prepare 与 commit 两个入口上库快照都不变。
7. `boundary`：升级前记的门事件、生命周期事件不能撤回；0.2 开的一轮（Mission 开在已成立、已交付、调整中，周期目标，Strategy 草稿与已生效）由 0.3 的确认写回，一轮进行中 Mission DRI 确认完成即作废；形成期候选 0.3 确认接受时写回、退回即作废；升级时已指派的 Task 开始前要确认 Task 计划，已开始的直接确认完成；0.2 的门、指派、生命周期、议题四族委托升级后照常代记，不覆盖建对象族；0.2 写下的修订照样读回、0.3 的修订合并在上面；0.3 的写入引用升级前的版本与 0.2 事件。
8. `cross_version`：升级前标过的核心战役不能再标；升级前提出的问题接着路由、承接、处置；0.3 的更正指向 0.2 的外部事件；0.3 撤掉 0.2 的委托；升级前确认的公司复盘锚定升级后形成的周期目标（不带依据的被拒）；撤回 0.3 的确认完成回到映射出的状态，`upgraded_from` 重新出现。
9. `records`、`guards`、`structured_fields`、`delegation`（#169、#172、#173 的要点）：0.3 的建对象、修订、建关系、写快照、记外部事件各一条通过、一条拒绝，新对象直接绑 0.3；守卫成立放行、不成立 `INVALID_STATE`；0.3 新增的组件类型、属性与执行状态的里程碑块写入读回，不成立的取值 422，取上下文写成文字；0.3 的六个族各代记一条，Agent 自己不建对象、没有委托、委托不覆盖新对象的域、被代记的人本人没权限、带声明都被拒，撤销即时生效。
10. `plan_rules`（#170、#171）：Mission 计划成立后只有 Mission DRI 直接修订（RU DRI、CEO、下级、Agent 403，已承诺 409）；一轮带 Mission 计划与 Task 全景，写回时候选带了的块取「开轮时钉住的修订合并候选」，一轮中的直接修订不留；基线与差异、再确认前移基线、升级前成立的 Mission 以 0.2 的立项确认为基线；治理点变更由有权 DRI 记（判断人在 Task 之上的由 Mission DRI），一条确认放行一次删改；Task 计划确认与待确认改动的读侧，Mission DRI 确认改动之后 Task 能确认完成。
11. `agent_face`（#175）：MCP 设 `auto`，工具清单是登记 `agent_face` 的五读八写（升级后另有锁版契约之外的读，清单是 `agent_face.py` 的 `BEYOND`：事件检索 `world_find_events`，#201、ADR-0012；等我记的门 `world_pending_gates`，#204、ADR-0013；以及之后各票加的读），升级前写入声明 0.2、升级后 0.3，读到升级前的状态，执行 Agent 交付即关闭；命令行设 `auto` 读写都是 0.3；写死 0.2 的命令行写外部事件 `PROTOCOL_WRITE_DISABLED`、MCP 开始 `PROTOCOL_BINDING_CONFLICT`，库快照不变。
12. `state_cells`：0.3 状态表 73 行逐格（照 0.2 的走法复制再改：一行可以带多个守卫、重开与确认治理点变更是 `self_or_parent`、Task 开始与确认治理点变更前先确认计划、确认 Task 改动前先改工作结果），每个动作第一次出现时另核错期望版本、目标不是最新修订、内容引用不存在的版本。
13. `replay`：0.3 的命令同键重放返回原回执、同键不同请求 `IDEMPOTENCY_CONFLICT`、记录者失去指派后重放被拒；升级前提交的 0.2 命令（开始、三条验收通过、三条退回）升级后同键重放返回原回执、不写第二条；代记的那条在委托被 0.3 撤销后被拒。
14. `regression`：一直留在 0.2 的对照 scope 照常接受 0.2 的写入（含验收通过、退回）、照旧按 0.2 读、拒绝 0.3 的请求。0.1 的写入已退役（#245）：控制面给对照 scope 装 0.1 的 world profile 被拒（`PROTOCOL_NOT_SUPPORTED`，信息说 0.1 已退役、改用 `tkos.world/0.3`），控制面各表与库快照不变；对照 scope 与演练 scope 上声明 `tkos.world/0.1` 的建对象与修订（含不存在的目标），prepare 与 commit 都拿到同一个答复：409 `PROTOCOL_NOT_SUPPORTED`，信息说 0.1 不再接受、改用 `tkos.world/0.3`，库快照不变；不带凭证、带假凭证仍是 401。同库回归时另核 0.2 验收留下的 0.1 scope：声明 0.1 的建对象与修订、声明 0.3 的修订都拿到同一个退役答复，声明 0.3 的建对象 409 `PROTOCOL_NOT_SUPPORTED`（这个域没启用 0.3），库快照不变；`upgrade-world` 拒它（`PROTOCOL_NOT_SUPPORTED`，创建策略不默认 0.2），什么都不写；它的绑定都是 0.1，取对象与取事件读回与锁版副本逐字相同。新建库上没有这个 scope，这三条为空真，报告的「未验证」写明。开跑前已有 scope 的行跑完后逐个对得上，给了 `--regress-reads` 时再逐个比锁版副本升级前读回的取对象与取事件。

## 没有驱动的路径与口径

- 0.2 的主题格（重复与迟记、组件与引用、分组读投影、列对象与外部引用、Issue 流转的其余各格）不在本矩阵重新铺格：0.3 的这些模块逐字复制自 0.2，差别逐个列在 `tests/test_world_v03_copies.py`，由 0.2 矩阵锁版时验收。
- 升级命令中途失败的回滚没有故障注入（库测试 `tests/test_world_v03_upgrade_db.py` 注入过）；升级期间请求排队、等太久 503 没有驱动。并发写、API 进程重启、最终复核里权限在判权与提交之间失效，同 0.2 没有驱动。
- 取上下文里待带入问题的跨版本失效判断、0.1 对象在 0.3 读侧的视图没有在 HTTP 上驱动。
- 同事机器上已装的客户端与 skill 的升级、Codex 桌面版的定时任务、Windows 没有驱动。world-02 的 scope 与任何主机都没有跑。
- 确认治理点变更换掉目标修订时，`checkpoint_ref` 不再指向目标，服务按参数错（422）先于过期拒绝，走法接受 `STALE_DEPENDENCY` 或 `INVALID_REQUEST`。
- 结构化字段读回按写下的属性比（0.3 的存储模型把组件类型的每个属性都存下来，没写的读成 null）。

## 前提

- 隔离验收栈正在运行（项目 `tkos-ontology-runtime-acceptance`），不连 54350/54351。基础 env 为仅本人可读的 `.runtime-acceptance/env.json`（下面写作 `$BASE_ENV`），不要打印 env、DSN 或令牌。
- 库用 `acceptance.isolated_db.database` 新建：迁移到这份源码的全部迁移，私有 env 与 `upgrade.json` 交给跑器。开跑前库里不能有 0.3 的行（第 1 场景的检查），所以每次运行换一个新库（同库回归除外）。
- 输出放在被忽略的目录（`.runtime-acceptance/`、`artifacts/`），不提交。

## 建库并运行

```sh
STAMP=$(date +%Y%m%d-%H%M%S)
.venv/bin/python -m acceptance.isolated_db.database create --env-file "$BASE_ENV" \
  --private .runtime-acceptance/world-v03-db-$STAMP --output artifacts/runtime-acceptance/world-v03-db-$STAMP
.venv/bin/python -m acceptance.isolated_db.database upgrade --env-file .runtime-acceptance/world-v03-db-$STAMP/env.json \
  --output artifacts/runtime-acceptance/world-v03-db-$STAMP-upgrade
.venv/bin/python -m acceptance.world_v03.run \
  --env-file .runtime-acceptance/world-v03-db-$STAMP/env.json \
  --upgrade-evidence artifacts/runtime-acceptance/world-v03-db-$STAMP-upgrade/upgrade.json \
  --private .runtime-acceptance/world-v03-$STAMP --output artifacts/runtime-acceptance/world-v03-$STAMP \
  [--commit $(git rev-parse HEAD)]   # 钉提交的正式运行（工作区必须与它一致）
```

## 同库回归

0.2 的跑器断言 0039 是最新迁移，在本分支上不能原样复跑。做法：在一个库上先按锁版时的源码跑 0.2 独立矩阵，再把同一个库升级到本分支、跑 0.3 矩阵，核对 0.2 留下的行与读回不变。

```sh
LOCKED=<临时目录>/locked-0.2
git worktree add --detach "$LOCKED" d4a43d4          # main 上 0040 之前的最后一个提交：world_v02*、0.2 登记与两版验收都同 main
(cd "$LOCKED" && uv sync --frozen --extra s3)
DB=$PWD/.runtime-acceptance/world-v03-regress-db; OUT=$PWD/artifacts/runtime-acceptance
(cd "$LOCKED" && .venv/bin/python -m acceptance.method_v05.database create --env-file "$BASE_ENV" --private "$DB" \
   --output "$OUT/regress-db" \
 && .venv/bin/python -m acceptance.method_v05.database upgrade --env-file "$DB/env.json" --output "$OUT/regress-db-upgrade" \
 && .venv/bin/python -m acceptance.world_v02.run --env-file "$DB/env.json" --upgrade-evidence "$OUT/regress-db-upgrade/upgrade.json" \
      --private .runtime-acceptance/world-v02-regress --output artifacts/runtime-acceptance/world-v02-regress)
IDS=$LOCKED/.runtime-acceptance/world-v02-regress/identities.json
# 库升级之前，用锁版副本的源码读回 0.2 scope 与 0.1 scope 的每个对象（取对象、取事件）
.venv/bin/python -m acceptance.world_v03.regress capture --env-file "$DB/env.json" --identities "$IDS" \
  --source "$LOCKED/src" --private .runtime-acceptance/regress-capture --output "$OUT/regress-capture"
# 应用库里最新迁移（0039）之后本分支的全部迁移，重复为空，按发布规则授权
.venv/bin/python -m acceptance.world_v03.regress upgrade --env-file "$DB/env.json" --output "$OUT/regress-upgrade"
.venv/bin/python -m acceptance.world_v03.run --env-file "$DB/env.json" \
  --upgrade-evidence "$OUT/regress-upgrade/upgrade.json" \
  --regress-reads .runtime-acceptance/regress-capture/reads.json --regress-identities "$IDS" \
  --private .runtime-acceptance/world-v03-regress --output "$OUT/world-v03-regress"
git worktree remove "$LOCKED"
```

报告的 `same_database` 写开跑前已有的 scope 数、事件数、比过的读回数与不一致的对象，另写其中 0.1 scope 的个数与读回数（`scopes_0_1`、`captured_reads_0_1`）。读回只比 0.2 验收留下身份的两个 scope（0.2 scope 的 outsider、0.1 scope 的 CEO）；0.2 验收里实验 E、B、R 另建的 scope 只核对行没被改写。锁版副本里还没有 `acceptance/isolated_db/`，建库用它当时的 `acceptance.method_v05.database`。0.1 独立矩阵已退役（`acceptance/_retired/world_v01/`），同库回归里的 0.1 只有 0.2 验收留下的 0.1 scope；0.1 的写入退役（#245）以后，新建库上不再造 0.1 scope，0.1 的读历史只在这条路径上核（读回逐字相同、0.1 与 0.3 的写入被拒、`upgrade-world` 拒它，见 `regression`）。

## 执行记录（开发运行，不钉提交）

- 2026-10-15，world/0.3 的 2ec45d1 之上（本票的提交），新建库：17 个场景跑完，511 项检查全过，517 格覆盖 515、不适用 2、未覆盖 0，`passed` 为 true；同库回归一项为空真。
- 同日同库回归：锁版副本 d4a43d4 上 0.2 矩阵 985 项全过（449 格覆盖 444、不适用 5）；锁版源码读回 0.2 scope 208 个、0.1 scope 3 个对象；升级应用 0040、0041、重复为空；同一个库上 0.3 矩阵 511 项全过、517 格覆盖 515、不适用 2；开跑前已有 6 个 scope、1,257 条 0.1/0.2 事件，行指纹不变，211 个对象的取对象与取事件读回逐个相同。
- 2026-10-15，锁版（#177）后的正式运行，钉提交 `4b7813f`、工作区干净：
  - 新建库：511 项全过，517 格覆盖 515、不适用 2、未覆盖 0，`world_v03_accepted: true`；
  - 同库回归：锁版副本 d4a43d4 上 0.2 矩阵 985 项全过；用锁版源码读回 211 个对象；同一个库升级（只应用 0040、0041）后跑 0.3 矩阵，511 项全过、`world_v03_accepted: true`；开跑前已有 6 个 scope、1,257 条事件的行指纹不变，211 个对象读回逐个相同。
  - 两次的 `frozen_files` 与 `docs/world-v03-freeze-checkpoint.md` 的七个哈希逐个相同。
- 第一阶段的查出：干跑与升级的 `open_rounds` 不计 Strategy 草稿与已达成判断时指定本轮开的一轮（契约第 10.1、1.4 节称它为一轮）；主会话在 2ec45d1 改为按 `world_v03_strategy.current_round` 计，现在是一条正常检查。
- 2026-11-11，`retire/world-v01`（0.1 的写入退役，#245）上本次的提交，新建库：17 个场景跑完，515 项检查全过，520 格覆盖 518、不适用 2、未覆盖 0，`passed` 为 true；同库回归的几条（含之前留下的 0.1 scope 的三条）为空真。
- 同日同库回归：锁版副本 d4a43d4 上 0.2 矩阵 985 项全过（449 格覆盖 444、不适用 5）；锁版源码读回 0.2 scope 208 个、0.1 scope 3 个对象；升级应用 0040 至 0063 共 24 个迁移、重复为空；同一个库上 0.3 矩阵 515 项全过、520 格覆盖 518、不适用 2、未覆盖 0，`passed` 为 true；开跑前已有 6 个 scope、1,257 条 0.1/0.2 事件，行指纹不变，211 个对象的取对象与取事件读回逐个相同（其中 0.1 scope 3 个）；0.1 scope 上声明 0.1 的建对象与修订、声明 0.3 的修订都拿到 409 的退役答复，声明 0.3 的建对象 409 `PROTOCOL_NOT_SUPPORTED`（这个域没启用 0.3），`upgrade-world` 拒它，什么都没写。
