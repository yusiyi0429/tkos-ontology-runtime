---
status: accepted
date: 2026-11-28
---

# #163 怎么落：world 读隔离以域为单位，先上应用层读策略，再加库层栅栏

已接受。读隔离部分本人 2026-11-28 定了一件：公司域的正式内容对全员可读、只开到 formal 档、按 scope 可调（决定 3）。2026-11-29 本人确认了另外三项，都按设计稿的建议值：隔离单位是域（决定 1）、R3 的角色默认 CEO 与 DOMAIN_DRI（决定 4）、stub 给标题（决定 5）。后两项在策略内容里可按 scope 改。其余照《读隔离与遗忘路径设计稿》的 A1–A7（读隔离部分）写；遗忘另写 ADR。

## 为什么

world 读侧现在只有一道判断：调用者在 scope 内有任一生效指派，就能读这个 scope 的全部 world 对象、事件与快照（0.3 契约第 15.1 节）。于是这些内容对 scope 内每个人都开着：

- 兄弟单元的全部内容：对象、状态快照、事件、问题。
- 公司域的草稿与过程：Strategy 一轮的候选与各人的 Agreement、公司复盘快照、以 Company 为主体的委托事件。
- 间接通道：`referenced_by`、责任单元的战役引用投影、`open_issues`、别人的待记门清单、公司取材的排序结果。

契约第 20 节把单元级读隔离列为内核的事，与协议版本无关（#163）。ADR-0012 决定一第 3 条要求契约外的读接口在 #163 收窄时跟着收窄。

内核已有的域级读原语（`db.object_row` 经 `authorize_domain(..., "read")`）不能直接套用，原因有两条：

- 角色按域持有，单元成员在公司域没有角色。照域一刀切，Strategy 与 Company 都读不到，Why 链就断了。
- 写路径的校验本身要跨域读：周期目标承诺要核长期目标与公司复盘，问题可以路由给别的单元的人。所以隔离只加在「给调用者看什么」这一层，不加在内核的全部查询上。

## 决定

1. **隔离的单位是域**（`gov_domains`，即责任单元），单元内成员互相可读。对象上不加密级标签，敏感工作放进专项域。出现「同一域内只让部分人看」的需求时，再另议对象级标签。
2. **四档访问级。** none < stub < formal < full。none 回 404，与对象不存在的答复相同。几条规则同时给级时取最高的一级。

   | 规则 | 条件 | 级别 |
   | --- | --- | --- |
   | R1 本域成员 | 调用者在对象所在的域有任一生效指派 | full |
   | R2 主干上游 | 对象在公司域（Company 对象所在的域），快照除外 | 策略的 `upstream_level` |
   | R3 公司复盘 | 已确认的公司复盘快照，调用者持策略列出的角色 | 这一条快照 full |
   | R4 参与 | 问题当前的路由对象或承接人、Strategy 本轮被指定的人、跨链关系的对端 | 主受影响对象或 Strategy full；对端 stub |
   | R5 显式授权 | `gov_read_grants` 里发给调用者、没到期也没撤销的授权，范围是 scope、域或对象 | 授权写明的级别 |
   | R6 代读 | 持 `read_as` 授权的服务主体带 `X-TKOS-Reader` 头 | 那个人的级别与服务主体级别中较低者 |

   快照与主体同域（契约第 7 节），按 R1 与授权判，R3 是唯一的例外。事件跟着主体走：事件的任一主体对象是 full，这条事件才可见。
3. **公司域的正式内容对全员可读，只开到 formal 档，按 scope 可调。** 策略的 `upstream_level` 取 none、stub 或 formal，默认 formal，不收 full。开到 full 就把公司域的草稿与复盘全开了，否掉硬域隔离时要避免的正是这个结果。
4. **R3 的角色默认 CEO、DOMAIN_DRI**（策略的 `confirmed_company_review_roles`）。
5. **stub 给标题**（策略的 `cross_unit_reference.show_title` 默认 true）。
6. **读策略按 scope 安装、只追加**，做法同 `gov_structure_policies`（ADR-0022）：scope 有没有 `gov_read_policies` 的行，就是它开没开读隔离。没有行的 scope 照旧。策略内容是 `tkos.read-policy/0.1`，`mode` 取 shadow（只算不拦，把本应拒绝或降级的读记下来）或 enforce。判级只在 `governed/world_read_policy.py` 一处做，在拿到 scope 栅栏之后、同一事务里算，不跨事务缓存。所以撤销指派或授权一提交，之后开始的读就按新权限判，与撤权栅栏是同一保证。
7. **分两步交付。**
   - 第一步：应用层读策略。所有读面经 `world_read_policy` 判级、整形。MCP 与命令行是 HTTP 上的薄壳（ADR-0004），不放策略逻辑。
   - 第二步：RESTRICTIVE RLS 粗栅栏，在库层挡住兄弟域的行。另立 ADR。进入第二步的条件如下，数值是建议值，先定再量：
     - 泄漏矩阵连续两个发版为零；
     - 读授权表的形状一个月没改；
     - 开启策略后的读 p95 已有基线数字。
8. **契约字节不改。** 0.3 契约第 15.1 节「可读全部」在装了策略的 scope 上被内核收窄，没装的 scope 照旧。这一收窄写进《tkos.world/0.3 接口变化清单（给天枢）》，并入 0.4 契约正文。登记、profile 与绑定门都不动。
9. **控制面。** 迁移 0069 加三张只追加的控制面表：`gov_read_policies`、`gov_read_grants`、`gov_read_grant_revocations`。三张都 FORCE RLS，scope 内可读，只有控制面能写，应用角色只有 SELECT。表里记的是操作人自报的名字，与 `gov_structure_changes` 的控制面通道一致；RU DRI 自己授权的入口等有真实需求再开。`tkos-governed-control` 加五条命令：

   | 命令 | 做什么 |
   | --- | --- |
   | `install-read-policy` | 装一版策略，推进 `auth_epoch`，记控制事件 `install_read_policy`。只接受有 0.3 支持登记、world 对象当前都绑在 0.3 的 scope |
   | `grant-read` | 发一条读授权，到期时刻必填。`--read-as` 只给 scope 级授权、只给 Agent。只放宽，不推进 `auth_epoch` |
   | `revoke-read` | 撤销一条还在生效的读授权，推进 `auth_epoch` |
   | `list-read-grants` | 列出生效、到期与撤销的授权，每条带 `status` |
   | `read-policy-report` | 只读预演：每个主体在各域的级别，以及 enforce 时会失去读权限的主体 |

## 第一个 PR 合什么、不合什么

合：迁移 0069，`world_read_policy` 的数据形状（`Access`、`ReadPolicy`、`ReadScope`）、R1、R2、R5 的纯函数 `access`、装事实的 `load`，以及上面五条命令。

不合：任何读面的改动。合入后所有 scope 都没有策略行，行为与现在相同。R3、R4、R6、按级整形、`X-TKOS-Reader`、`governed_read` 运行日志与授权的 TLA+ 模型随接读面的下一步。`read-policy-report` 因此只算 R1、R2、R5，给的是下限。`list-read-grants` 暂时不能按「多少天没用过」筛，因为读面还没接读授权，库里没有使用记录。

## 第二个 PR（直接读面）合什么、不合什么

合：R3、R4a、R4b（`participation`，静态规则给不到 full 时才查，一个事务一次）、R4c、按级整形与运行日志 `governed_read_policy`，
以及接上的直接读面：取对象、取状态、取事件、取子对象、列对象、事件检索、等我记的门、取回执、Task 回写的取 Task。一次读开一个
`Reading`（`world_read_policy.reading`），读面只调它，判级与整形都在 `world_read_policy`。防漏改的两道测试与泄漏矩阵见
`tests/test_read_isolation_routes.py`、`tests/test_read_isolation_db.py`。

不合：取上下文、公司全局会议取材、代读（R6、`X-TKOS-Reader`）、凭授权读的审计行、读授权的 TLA+ 模型，与写入口旁回显 world 内容的准备与核对
（Task 回写与应用入口 Task 修改的 prepare、verify，本人动作的 verify，归类测试里列为「后接」）：这些做完之前不在任何 scope 上切
enforce。

与设计稿不同的几处：formal 视图里的门事件只给 `records.lifecycle` 里推出当前状态的那条事件，没另给「让它成为正式的那条门事件」
的时刻与记录者；关系与 referenced_by 的对端仍是钉定引用，不另内联 stub 的标题与责任人，`cross_unit_reference.show_title` 暂时
不起作用（第三个 PR 起作用，见下）；状态快照按 id 取、列对象里都只认 full（formal 不带快照）。

## 第三个 PR（2b）合什么

做完这一步，第一步的读面就全接上了，代码上不再挡 enforce。在试用 scope 上切 enforce（上线顺序第 4 步）之前仍要先跑 shadow；
开头一段的三项建议值本人已于 2026-11-29 确认。

- **取上下文**（设计稿 A6，`world_v03_context._shaped`）：出发对象要 full，从快照出发时它的主体也要 full，否则 404。同单元的
  上层照旧；公司域的上层与多取的一跳按 formal 给：读正式内容指针那一修订，只给已成为正式内容的定义类块，尚未正式的只给表头
  （表头本来就写「正式内容：尚未确认」）；看不见的上层连同它以上的各层只计层数。跨链关系的对端按 R4c，投影项只留 full 的，
  事件的 cited_by 只留可见的。形成时带入的公司复盘只给能 full 读它的人（R3），其余记缺口并写明因权限未取到。扣下的条目写进
  检索计划的 `withheld`（`{kind, level, count, reason}`，块另带 `ref`，形成时带入另带 `item`），六问缺口补「另有 N 处因权限
  未取到」。包里只有调用者看过的内容，所以 ADR-0030 的索引行与引用清单也只有这些。
- **公司取材**：继承列对象与取对象的判级与整形；formal 级的对象不带事件，`gaps` 记 `access_withheld` 与 `withheld_count`；
  enforce 时 `inventory_complete` 是「调用者看得见的范围内完整」，`retrieval.inventory_range` 写 `visible`。
- **读式 POST**：Task 回写的准备与核对、应用入口的 Task 修改准备与核对、本人动作的核对，要调用者对 Task 或目标 full，否则 404；
  事件的 cited_by 只留可见的；本人动作核对回读的其余对象只给能 full 读的，另计条数。
- **#7 核验发现的四处**：
  - formal 级只给已成为正式内容的：取对象只读正式内容指针那一修订（`?version=N` 不是它就 404），属性只给正式与服务端写的，
    还没正式的只给标题与责任人。别的读面同样：列对象的表头（标题、修订序号与 id）取那一修订、不给活动属性 `external_refs`，
    按外部引用查找只找能 full 读的；公司取材读那一修订；取子对象时只到 formal 的子对象给那一修订的标题、修订序号与 id，按那一
    修订的 parent_ref 认是不是这个对象的子对象；等我记的门的上游简头、取上下文 formal 层往上走的引用字段（`walked`、`hops` 的
    `pinned`）都取那一修订。正式内容指针跟着活动内容的修订走：活动属性改了之后的修订也是正式内容指针那一修订，活动属性在
    formal 级照样不给。没有按正式修订改的两样：列对象表头的 `object_version`（对象行的并发版本，每次写入都加一），与
    referenced_by 里来源的版本、修订 id（来源最新修订的）；它们只透露「之后又有过写入、有过新修订」，不带内容。
  - 等我记的门在等的上游，调用者列不出来的去掉、只计条数。
  - 事件检索的迟记只比调用者看得见的事件。
  - 0.3 的写入口：被拒（403、409、422）而目标、期望版本或执行类按 id 找到的引用对象（快照的主体、问题所在的快照）是调用者
    看不见的，答成对象不存在（`refusals_as_not_found`，404，与它们不存在时相同）；期望版本里有看不见的对象时，在比版本之前就
    按不存在答（`WorldExecution.check_versions`）。钉定引用（`subject_refs`、`content.refs`、关系的引用等，`WorldExecution.pin`）
    指向看不见的对象或事件，按引用不存在拒（422）。这几处保证的是答复（状态码与消息）与对象或引用不存在时相同，引用看不见的
    对象写不成功；不保证耗时等侧信道。参数里别处（例如正文）出现的 id 不是引用，不算点名。状态快照只有一个例外：主体调用者能
    full 读，而这条快照是主体的最新状态快照时，整条与它的块、组件都能引；只是带着一个还没处置的问题组件（按组件 id 认）时，
    只能引整条，或 `#issues/<它带着的、还没处置的那个问题组件>`，别的块与组件（存在与否、已处置的问题组件）一概按引用不存在
    答：组件 id 是调用方自取的易猜字符串，不然能拿这条快照试出别的组件在不在。问题的承接人凭 R4a 读主受影响对象，承接、处置
    时引用的是路由当时钉的那条快照，问题组件之后可能已被更新的快照带下去；不带还没处置的问题的历史快照整条按看不见答。外部引用在 scope 内唯一：冲突的对象调用者不能 full 读时（看不见，或只到 formal：外部引用是活动属性，
    formal 级看不到，同列对象按外部引用查找只找能 full 读的），409 的消息不写是哪个对象，但「这个 (system, id) 已被别的对象
    占着」本身仍会告诉他，这是唯一性约束的代价。代价：
    enforce 下单元成员不能再给看不见的别的单元的对象建跨链关系、在外部事件里挂它，要由两边都看得见的人（例如 CEO）或持授权的
    人建。
- **代读（R6）**：经读策略的读面（`world_read_policy.WIRED`）收请求头 `X-TKOS-Reader: <人的 principal id>`。调用者要持生效的
  scope 级 read_as 授权，被代的要是本 scope 有生效指派的人，否则 403；级别取两者中低的。别的路由（写入口与不经读策略的读）
  带了这个头一律 422（`routes.ReadAsHeader`）。取上下文在检索计划里另记 `read_as`，包仍按调用者落表。
- **运行日志 `governed_read`**：调用者持生效读授权的读、与代读，每次一行：授权 id、两个主体、判过级且看得见的对象与事件
  条数，不记正文。「凭授权的读」按调用者持不持生效授权算，不逐条看哪条判级用到了授权：宁多记，不漏记。被拒的代读（没有
  read_as 授权、被代的不是本 scope 有生效指派的人）也记一行，`refused` 写原因，只有 id。
- **`list-read-grants` 仍不能按多少天没用过筛**：使用只记在运行日志，不进库，控制面读不到；要筛得另立使用记录（同凭证的
  `last_used_at`，要一列与迁移），等有真实需求再做。
- **enforce 的硬门**：`world_read_policy.UNWIRED` 记还没接读策略的读面，现在为空；不为空时 `install-read-policy` 拒绝 enforce
  （`READ_SURFACES_UNWIRED`），只能装 shadow。路由归类测试把它当作「后接」清单，并核对 `WIRED` 与泄漏矩阵覆盖的路由相同：新加
  一个读面，要么接上并进泄漏矩阵，要么登记进 `UNWIRED`、挡住 enforce，要么写明不变的原因，三样都不做测试就失败。
- **stub 给标题**（决定 5）：只凭 R4c 看见的对端（取对象的关系与 referenced_by、取上下文的跨链关系）另带它正式内容指针那一
  修订的标题，还没有正式内容的不给标题；`show_title` 为假时只给钉定引用。剩下的代价：对端已正式的标题本身可能透露别的单元的
  项目名（设计稿已写）；关系在开 enforce 之前建的、或由两边都看得见的人建的，照样给出对端的 id、版本与正式标题。
- **Task 回写准备 depends_on 时照样回显整条关系**：`task_writeback.prepare_change` 的 `before`、`after` 与命令里，depends_on
  的引用不按 `cross_unit_reference.level` 整形，`none` 时也给对端的 id 与版本。原因：建关系（`world_relate`）按整列写，命令要
  带着当前的整列，滤掉看不见的对端，提交时就悄悄删了那条关系。准备要调用者对这个 Task full（它在自己的 Task 上），回显的只是
  这个 Task 自己关系字段里的钉定引用，不带对端的标题与内容。
- **读授权进撤权栅栏模型**（`verification/authority_fence/`）：动作可以是一次凭读授权的读，撤权可以是撤读授权；
  `NoReadAfterRevoke` 在现有代码的配置上成立，读策略在栅栏前读（`ReadScopeUnderFence`）或撤读授权不锁 scope 行
  （`RevokeReadTakesFence`）各一份变体，都会失败。

还没做：A7 写的「开了追踪时这类请求全记，不按 2% 抽样」没改追踪的抽样；`X-TKOS-Reader` 只收读面，等我记的门不给 principal
时仍算调用者本人（代读时要写明 `principal`）。

## 上线顺序

1. 合入代码与迁移 0069。所有 scope 没有策略行，行为与现在相同。
2. 在一个试用 scope 装 shadow 策略，跑两周，每周看一次 `read-policy-report` 与本应拒绝的读。
3. 给服务主体与运维主体签发授权，把天枢要的代读接上。
4. 切到 enforce，一周内每天看 404 与 withheld 的计数。
5. 其余 scope 逐个重复第 2 到 4 步。
6. 满足决定 7 的三个条件后，另立 ADR 做第二步。

回退不换镜像、不迁移，再装一版 `mode` 为 shadow 的策略即可。仍在 0.2 的 scope 装不上，先原地升到 0.3。

## 没选的

- **硬域隔离。** world 读侧改用 `db.object_row`，在该域持角色才可读。改动最小，但会切断 Why 链；要保住 Why 链，只能给所有人公司域的角色，公司域的草稿和复盘又全开了。
- **一步到位上 RLS。** 策略语义还没被真实使用检验过。RLS 走只追加的迁移，改错的代价比改 Python 高。迁移 0061 已经记过 jsonb 运算符不是 leakproof、按对象查事件退化成扫全 scope 的坑。

## 代价

- 第二步之前只有一层防线，漏改一个读路径就泄漏。下一步要配两道测试：按 OpenAPI 列出全部读操作、没进泄漏矩阵就失败；读模块里直接查业务表的语句要进允许清单。
- trace 里有答复正文，所以能看 Langfuse trace 的人绕过了读隔离。项目访问收到运维。
- 依赖全量读的对接方（天枢、Nexus 的服务主体，只读运维主体 ops-verify）在开启前要签 scope 级授权。

## 与旧决定的关系

- 0.3 契约第 15.1 节「不做单元级读隔离」：字节不改，在装了策略的 scope 上被本 ADR 收窄，0.4 收进正文。
- ADR-0012 决定一第 3 条：契约外的读接口按本 ADR 一并收窄，随接读面的下一步做。
- ADR-0022：同一手法，scope 有策略行就是交接了。
