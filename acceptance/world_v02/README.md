# tkos.world/0.2 独立 API 验收矩阵

合成身份的真实 HTTP／PostgreSQL 验收：真 API 进程、隔离库、控制面 CLI 安装、prepare 与 commit 驱动每个动作。业务成功只来自 `/v1/actions/prepare` 与 `/v1/actions`，SQL 只用于播种身份与独立核对；每个拒绝用例都在它能到达的入口上核对 scope 的库快照不变。不运行真实模型。

票 #49 立起骨架，之后每张 0.2 票往 `run.py` 或按场景命名的模块里追加自己的检查，票 #65 汇总成矩阵。契约与登记已于 2026-09-30 锁版（#86，ADR-0009 的锁版记录）：`--commit` 钉定提交的运行才能写 `world_v02_accepted: true`，钉定哈希与验证门的数字见 `docs/world-v02-freeze-checkpoint.md`。

## 判定规则

- 矩阵在 `matrix.py`，格由登记推出，分票面十项：每个已实现动作（支持登记）×{通过，拒绝}；每张状态表（登记 `lifecycles` 与 `issue.lifecycle`）的每一行 ×{进入，拒绝，幂等}；其余八项（重复与迟记、撤回与一轮重走写回、组件与引用、分组读投影、列对象与外部引用、代记、Issue 流转、控制面安装）的主题格，能从登记枚举的就从登记推（去重规则、可补记的事件种类、撤回的 never 清单、各类型的一轮、引用形式、委托的动作族）。
  - 进入：从起始状态由「谁记」记下，读回进入状态与推出它的事件（自环不换推出事件）。
  - 拒绝：同一起始状态、同一动作，记录者不符（FORBIDDEN）或守卫不成立（INVALID_STATE），库快照不变。
  - 幂等：同键重放返回原回执、不写第二条事件；换键再记不再推进状态（进入状态有同一动作的自环就照记、状态与推出事件不变，否则 INVALID_STATE）。
- `CHECKS` 是「场景 → 检查名 → 它证明的格」的对照。场景就是报告里的组（`mandatory_groups`），每条检查只属于一个场景，可以不证明任何格（迁移、上下文包、MCP 日志这类），但必须列在里面。不适用的格在 `NOT_APPLICABLE` 写明理由（长期目标不单独开轮，没有「进行中的一轮」的五格：三格来自 #65，终止时作废与撤回终止时恢复两格来自 #69），不算未覆盖。
- `report.json` 的 `passed` 只有在全部检查通过、全部场景跑完、矩阵没有未覆盖的格、没有矩阵外或放错场景的检查、列了的检查都跑了、源码运行中不变时才为 true，此时退出码为 0，否则非 0。`world_v02_accepted` 只有在 `passed` 为 true、且用 `--commit` 钉定了提交时才为 true：开跑前整个工作区（改过的与未跟踪的文件，忽略的产物目录不算）必须与该提交一致，跑完再核对一次，不一致就记为源码变过；报告记下 `source_commit` 与锁版钉定的七个文件的 SHA256（`frozen_files`），`scope` 写锁版的 profile 修订与 `canonical_hash`、契约与登记的 SHA256。不给 `--commit` 是开发运行，矩阵可以跑通，但不写验收通过。报告另有 `matrix`（总格数、已覆盖、不适用、未覆盖，按十项分列）、`required_checks`、`groups`、`action_coverage`、`lifecycle_coverage`、`topic_coverage`、`not_applicable`、`unlisted_checks`、`missing_checks`、`unverified`、`deviations`；同目录的 `report.md` 是中文报告，已执行、跳过、未验证分开写。
- 新加检查时同一处列进 `CHECKS`：`tests/test_world_v02_acceptance_matrix.py` 解析各场景函数里的 `check(...)`，没列进矩阵或列在别的场景下就失败；它也守着格数由登记推出、每个格被某条检查证明或写明不适用、判定逻辑（无库）。

## 实际驱动的路径

- 迁移：0039 作为升级的一步应用、重复为空，它是最新的迁移；库里的 world 迁移逐个对得上这份源码（文件名与 SHA256，取库的迁移记录），本次升级应用的就是源码里排在库原有迁移之后的那些（#103）；事件表带上 0.2 的全部字段；库里已有的事件（同库回归时是 0.1 验收留下的）都是 0.1 行，且没有任何 0.2 字段。
- 控制面：0.2 scope 的每个域装激活策略；0.2 profile 的登记字节或契约字节（#103）与钉定不符时整体拒绝、什么都不留；装上的 profile 钉住契约与登记字节，scope 默认契约为 `tkos.world/0.2`，支持登记只列已实现的动作与类型。另一 scope 装 0.1 作对照。
- #49 Company：
  - CEO 经 HTTP 以 0.2 建 Company，回执写明契约版本。
  - 取对象按 `business`、`identity`、`records` 三组读回：类别、块类别、「企业身份与长期意图」块里的组件（业务定义、愿景）与组件台账、外部引用、正式内容指针，没有投影项；责任人按角色 CEO 解析；Company 的记录层为空。解释状态为 `world_v0_2`。块与组件按方法侧 Content Pact（#79、#80，`docs/world-v02-content-pact-mapping.md`），Company 没有约束块，空块标准句在 #50 按登记逐块核对。
  - 恰好一条 0.2 的 `object.created`（记录事件，不带阶段）指回回执，恰好一张回执，绑定经 0.2 闸门钉定 0.2 profile。
  - scope 级读规则、另一 scope 404、回执按 world 规则可读；取子对象按 0.2 读（#93，此前返回 409），Company 此时还没有子对象，另一 scope 取它的子对象是 404。
  - 同键重放返回原回执，同键换命令被拒。
  - owner 回滚事务里的三个探针：伪造 profile 的 0.2 绑定被绑定门拒绝；事件表拒绝带阶段的 0.2 事件、带 0.2 字段的 0.1 事件、代记的建对象（不可代记的记录事件；记录事件里只有 Issue 的承接、处置与退回形成可以代记，#71）。
- #50 业务对象、组件与引用：沿主干建出 Strategy、责任单元、公司级与单元级长期目标、周期目标、Mission、Task、Activity，每类读回块、组件、组件台账与钉定关系，恰好一条 0.2 的 `object.created`。
  - 组件 id 由写入者给或由服务生成，台账从建对象起记下每个组件的类型、所在块与出现的版本。
  - 四种引用：对象（关系字段、组件适用范围）、块（0.1 的整块写法）、组件（责任单元的架构引用、结果逐条引用上层）、事件，都读回业务形式与钉定结构。
  - 人带的写入声明按 Agent 的规则校验，场景可以是责任单元或周期目标；计划条目的责任人只作记录；Activity 是正式类型，不标候选；按属性解析的责任人在指派前为空。
  - Content Pact 的块（#80）：Strategy 的战略、商业模式与成立逻辑（关键假设、战略约束）、战略责任结构，责任单元的责任定义（贡献、关键约束），长期目标与周期目标的定位与承接、目标定义（结果、成功 / 验收标准、时间边界、实现逻辑），Mission 的战役定义、Mission 计划（关键约束与依赖）与 Task 全景，Task 的任务定义（贡献、工作结果、验收标准）与 Activity 全景。计划条目四个新属性（预期产出、质量标准、执行主体、人 + Agent 分工）都可选：Task 的一条带齐写入读回，Mission 的一条只带责任人，没写的读回为 null。七类对象逐块核对：没写的块是空块、标准句是登记的块显示名加「：暂无」（显示名可以带空格，如「Task 计划：暂无」），写了的都不空。
  - 取子对象（#93，契约第 15.1 节「同 0.1」）：Company 列出 Strategy 与公司级长期目标、责任单元列出单元长期目标、Mission 列出 Task、Task 列出 Activity，按建立先后，形状同 0.1，`parent_ref` 给钉定结构（含 `component: null`）与业务形式；Activity 没有子对象；周期目标没有子对象（Mission 挂它走 `goal_ref`，不是 `parent_ref`）。
  - 投影项（#79，契约第 15.1 节）：Mission 在建 Task 之前读是空的，之后读到 Task 任务定义块里的工作结果与成功 / 验收标准（贡献不投影），组件引用钉到 Task 的修订；Mission 的版本不动，存下的修订里没有投影项；责任单元的「战役引用」同理列本域的 Mission（只有对象引用，没有组件）；其余类型为 null。
- 拒绝（错误码与库快照）：IC 与 Agent 建 Company、授权先于协议错误、多余字段、空内容块、身份块不收的组件类型（#80 起业务对象里已没有不收组件的块，那一条挪到 #52 的快照块上）、缺 id 的外部引用、建对象写状态快照、0.2 还没实现的动作、第二个 Company、错期望版本、0.2 请求打到默认 0.1 的 scope。
- #50 拒绝（放在 0.1 对照之后跑，要用到另一 scope 的对象与事件）：指向不存在的对象、版本、块、组件、事件，指向 scope 外的对象与事件；架构引用不指向责任单元条目；同一对象内组件 id 重复、块不允许的组件类型、计划条目的责任人不是本 scope 的主体、组件适用范围不是对象形式、周期目标的依据复盘指向 Company 而不是状态快照、场景不是对象形式；Agent 建对象；IC 建 Task；放错域；一个域第二个责任单元。
  - #103 补 0.1 的同名检查：判权先于放置错误——单元 a 的 DRI 在单元 b 建责任单元、单元 b 的 DRI 建责任单元（只由 CEO 建）、单元 b 的 DRI 把 Mission 挂到单元 a 的周期目标下，都是 `FORBIDDEN`；放置——Strategy 不在公司域、责任单元在公司域、Mission 与它的周期目标不在同一单元；目标类型——公司级长期目标挂在责任单元上、公司级长期目标带 `goal_ref`、单元级长期目标分解单元级长期目标、周期目标推进公司级长期目标、Task 挂在 Task 下；人带的写入声明的验收人是 Agent、在 scope 里没有角色、不存在，都是 `INVALID_REQUEST`。
- #51 修订与建关系（放在 #50 拒绝之后跑）：
  - 合并修订：Mission 改写战役定义里的验收标准与计划条目不换 id、未提到的字段与块（Mission 计划）保留，追加带 id 的计划条目；旧版本按版本号仍读回原样；有门草稿没有生效修订，无门对象的生效修订随修订移动。
  - 引用稳定：Task 里指向 Mission 版本 1 的组件引用仍钉在版本 1 的修订，新写的引用在版本 2 里按同一 id 找到。Task 出了新修订，Mission 的投影项跟到它的最新修订，Mission 自己不出修订。
  - 台账：删除一条计划条目记删除版本号；块给 null 清空，其中的组件记删除。拒绝：复用已删 id、组件换块（含同一次修订里删了再在别的块加）、删除本块里不存在的组件。
  - 每次修订恰好一条 0.2 的 `object.revised` 与一张回执，事件钉到新修订；同键重放返回原回执。
  - 修订链与跨链关系（#93，契约第 6 节沿用 0.1）：Mission 到了版本 4，取最新与按版本取 3、2、1，`business.supersedes` 依次钉到上一修订，版本 1 为空；周期目标建关系（`depends_on` 指向另一周期目标与 Mission 的版本 1）并修订到版本 3 后，被指向的两端的 `business.referenced_by` 各列一条，源是周期目标的最新修订（版本 3），目标仍钉在版本 1（Mission 已到版本 4）；周期目标自己的为空。
  - 周期目标的 `depends_on` 指向周期目标与 Mission，`relate` 事件钉住新修订与列表里的对象，之后的修订保留这条关系。拒绝：指向自己、同一对象两次、指向 Task、周期目标没有 `contributes_to`。
  - 权限：非责任人修订与建关系、持 DRI 角色的 Agent 修订周期目标被拒；Agent 建关系不在 Agent 面上。改挂建对象时写的关系、写只由服务写的字段、错期望版本、目标不是最新修订，各一条拒绝。
  - Agent 修订的声明：不带声明被拒；触及正式块或正式属性而不要求人工验收，在判责任人之前就被拒；只触及活动块与活动属性、不要求人工验收的，过了声明规则，因为不是责任人被拒。
  - Mission 的跨链关系（#103 补 0.1）：CEO 按 Strategy 的第二个单元条目建单元 b，单元 b 的 DRI 建单元长期目标；主干周期目标下新建两条 Mission 与一条 Task（不动主干 Mission）。`depends_on` 指向另一条 Mission、`contributes_to` 指向单元 b 的长期目标，读回钉在持有它的对象上，另一端不出修订；`depends_on` 整体替换为空、同键重放不变，另一端的 `referenced_by` 随之为空。拒绝：`contributes_to` 指向本单元的周期目标、指向公司级长期目标；建关系的错期望版本、目标不是最新修订、引用不存在的版本。Task 的 `parent_ref` 改钉到同一 Mission 的新版本；按版本号取不存在的版本是 404。
- #52 状态快照、外部事件、迟记与更正（放在 #51 之后跑，时点都取在 Mission 已有事件之后）：
  - 先由单元里的 Agent 记一条外部事件作来源（带写入声明），再写五种 payload 各一条：Mission 的执行状态（进展条目带本期条目、问题组件）、周期目标的目标状态、责任单元的单元状态（均由单元 Agent 写，场景分别是周期目标与责任单元），Strategy 的战略状态（公司域的 Agent），Company 的公司复盘（CEO）；单元 DRI 为 Task 写快照不带声明。每条读回时点、payload 类型、来源事件、生成者（等于写入凭证的主体）并标明未经确认；每条恰好一条 `state.refreshed`，发生时刻等于 `as_of`，钉住快照与主体。
  - 新状态块（#79，都可缺省）：目标状态写上当前状态、关键偏差（`variance` 组件）与关键风险，公司复盘写上整体经营状态与问题（`issue` 组件），读回如写；其余快照不写新块。五种快照的块序同登记，没写的块（执行状态的当前状态，单元状态的当前状态与关键风险，战略状态的战略有效性、关键假设状态与关键战略风险，公司复盘的关键风险等）都是空块、标准句是登记的块显示名加「：暂无」；执行状态的阻塞块显示名是「关键风险与阻塞」。
  - 拒绝：payload 类型与主体不符、缺来源事件或为空、来源事件在 scope 外、`as_of` 在将来、请求里给生成者、问题组件缺核心判断问题（HTTP 上补验 #50）、Agent 不带声明、不在主干上的人、在主体所在域不持 AGENT 的 Agent、以快照为主体、不收组件的快照块（关键风险与阻塞、当前状态）里放组件、同一主体同一时刻换一种时区写法的第二条（`INVALID_STATE`）。同键重放返回原回执。
  - 补记：scope 里另一个域的人补记一条早一天的外部事件，单元 DRI 补写一条时点更早的快照；取事件按发生时刻升序，两条都标迟记，其余不标；按起始时间过滤；每条带类、记录者、产生它的动作与回执 id。取状态按时点返回对应那条，读投影 `records` 给按 `as_of` 最新的一条。
  - 更正：更正外部事件，原事件行不变，读取给出被更正关系；更正建对象事件、状态刷新事件、另一 scope 的事件被拒。外部事件在将来、缺类别、Agent 不带声明、没有主体，各一条拒绝。写快照与记外部事件的错期望版本（写在 `expected_versions` 里，提交时核对）与主体引用不存在的版本各一条拒绝（#103）。快照里的问题组件以组件形式作事件主体。
  - 库约束（owner 回滚事务探针）：外部事件的发生时刻晚于记录时刻被拒，补记的外部事件可以写入，其余种类补记被拒；本 scope 已写的全部 0.2 事件都满足这两条。
- #53 指派与 Task、Activity 的生命周期（放在 #51、#52 之后跑，#51 的检查假定主干 Mission 还没被指派）：
  - 逐级指派：CEO 指派责任单元的 DRI（只记事件、不出修订，事件 `detail` 写被指派者）；周期目标的 DRI 指派 Mission 的 Owner（出新修订写 `responsible`，`identity` 注明责任人来自属性）；Mission 的 Owner 指派 Task；Task 的责任人指派 Activity（执行者是 Agent）。拒绝：越级（另一单元的 DRI、单元里的 IC、Mission 的 Owner 指派 Activity）是 `FORBIDDEN`；被指派者不持对应角色、不是本 scope 的身份是 `INVALID_REQUEST`；Agent 指派是 `FORBIDDEN`。
  - Task 与 Activity 状态表的十六格各经 HTTP 走一条：指派（含已指派、进行中、已交付、调整中四个自环，状态与推出它的事件不变）、开始、交付两格、验收通过、退回、重开、从五个状态取消。每一步读回 `records.lifecycle` 的状态与推出它的事件；交付事件是 0.2 的生命周期事件，钉到当前最新修订，内容里的引用已钉定。
  - 未列出的组合是 `INVALID_STATE`：未指派直接开始、已关闭再交付、已关闭或已取消再指派、已取消再取消。
  - Agent 作为 Activity 的责任人开始、交付，不带写入声明被拒；Agent 或 Mission 的 Owner 验收被拒（`FORBIDDEN`），只有 Task 的责任人能验收；Task 的责任人与另一单元的 DRI 不能验收 Task。
  - 撤回：撤回最近的交付回到进行中，这一段改由撤回事件推出，原事件保留，取事件给出被撤回关系；撤回更早的开始、撤回撤回事件是 `INVALID_STATE`；不由原角色记的撤回是 `FORBIDDEN`。
  - #51、#50 的补验：Agent 被指派成 Activity 的责任人后修订它，声明要求人工验收，场景是周期目标。
- #54 有门对象的承诺与确认、一轮重走与块类别的修订规则（放在 #53 之后跑，对象都新建，不动前面场景的主干）：
  - 周期目标：DRI 承诺、撤回承诺、再承诺、CEO 退回（理由写在事件内容）；带候选承诺（目标定义块的文字加一条验收标准），候选随事件 `detail` 留存、新组件的 id 先定下；已承诺时正式属性不能直接改，外部引用（活动属性）照改；CEO 接受时写回候选出新修订，目标定义里原有的组件保留、新组件追加，外部引用取写回时的当前值，正式内容指针（对象行的状态与生效修订）挪到写回的那一版；撤回这条确认收回正式内容，再确认时同一份候选原样写回（组件同一批 id）。
  - 一轮重走：有正式内容后正式块直接改被拒、不带候选的承诺被拒；带候选承诺开轮（目标定义里加一条实现逻辑组件），生命周期与推出它的事件不变，读投影 `business.round` 给开轮事件、所在段与候选；一轮未完再开被拒、开轮的承诺不能撤回；CEO 退回则本轮作废、什么都不写回；再开一轮（定位与承接整块写上，目标定义追加实现逻辑与时间边界）由 CEO 接受写回，原有组件与块文字不动，状态不变；此后撤回让它成为正式的那条确认被拒（登记 `formal_confirm_after_write_back`）；没有进行中的一轮时确认被拒。
  - 长期目标：CEO 退回（草稿自环，推出事件不变）；带候选接受写回并成为正式；撤回收回正式内容；草稿里修订后不带候选接受，正式内容是当时的最新修订；已确认时正式属性直接改被拒、外部引用照改（生效修订随之移动）；已确认时不带候选的确认与退回被拒；带候选的确认一步写回、状态不变；此后撤回让它成为正式的确认被拒。
  - Mission 立项：父周期目标未确认时 Owner 承诺被拒；承诺之后父目标的确认被撤回，DRI 接受被拒、退回照常。Owner 承诺、撤回、DRI 退回；带候选承诺后 Owner 改 Task 全景（执行计划），DRI 接受时写回 Mission 计划（原打法）、Task 全景取当前值。已成立后 Owner 与 Agent 直接改 Mission 计划被拒；Co-Agent（单元里持 AGENT 的 Agent）直接改 Task 全景、声明不要求人工验收；下级责任人（Mission 下 Task 的责任人）直接改 Task 全景，改 Mission 计划被拒。Owner 带候选开轮（Play 核心路径变化），状态不变，一轮未完再开被拒，重走期间 Owner 改 Task 全景，DRI 接受写回后 Mission 计划与战役定义里的验收标准按候选、Task 全景是写回时的当前值、Owner 不变；此后撤回立项确认被拒。
  - 撤回由原事件的同一个门动作记（#103 补 0.1）：Mission 承诺之后，DRI 用确认动作撤回这条承诺是 `INVALID_STATE`，生命周期不变。
  - 判权：门只由人记——持 DRI 角色的 Agent 承诺周期目标、确认 Mission 都是 `FORBIDDEN`；周期目标、长期目标只由 CEO 确认，Mission 只由 DRI 确认，单元里另一位 OWNER 与 DRI 都不能承诺别人的 Mission。门不带写入声明、确认不带结果、候选含活动属性或挪动组件都是 `INVALID_REQUEST`。同键重放门命令返回原回执，一条门命令恰好一条事件。
  - 周期目标的形成锚定（#60 起生效）：主干的单元长期目标还是草稿时，挂在它上面的周期目标承诺被拒（`INVALID_STATE`，守卫 `formation_anchors`）；CEO 确认它之后放行。这时 scope 里还没有已确认的公司复盘，本场景与之后各场景的周期目标都不带 `review_ref`（第一个周期）。
- #56 取上下文（放在 #54 之后跑）：在主干 Mission 下建一条 Task（任务定义里两条验收标准、Task 计划里一条执行上下文与约束、Activity 全景里一条计划条目）与它的 Activity（执行目的与要求引用 Task 的一条验收标准与那条计划条目，带贡献与时间边界两个组件），逐级指派，Agent 开始执行、记一次以 Task 的验收标准与 Activity 为主体的评审、写两条快照；Agent 从 Activity 出发取上下文。
  - 沿主干取到 Company，每层读最新修订；每一块都钉到所读的版本，空块的文字是登记的块显示名加「：暂无」、也写进 Markdown（#103 补 0.1）；责任单元的架构引用在检索计划里是组件形式；返回与包都写明契约版本 0.2；跨链关系（周期目标的 `depends_on`、Mission 被它引用）只列引用，不展开。
  - Task 的验收条件以组件引用返回，钉到所读的修订，正文与按版本读回的一致，Markdown 里逐条写出，是「凭什么」的依据；事件以事件引用返回，以多层对象为主体的只出现在最近的一层；表头的生命周期以事件引用指出推出它的事件。
  - 包里每一条钉定的引用（对象、块、组件、快照与事件）都能按版本读回，事件是本 scope 的 0.2 事件，各层的事件在取事件里都有。
  - 最新快照是外壳视图并标明未经确认；生命周期、正式内容与责任人（注明来源）逐层与 0.2 读投影一致；六问全部答上，依据都在包里。
  - 取上下文角色（#79，契约第 4、15.3 节）：「凭什么」沿主干逐层（不含多取的一跳）取带约束与验收角色的组件，精确到组件引用——Activity 的时间边界、Task 的两条验收标准与执行上下文与约束、Mission 的验收标准与关键约束与依赖、周期目标的验收标准与时间边界、责任单元的关键约束、Strategy 的战略约束，恰好这十条、按层与块的顺序；都计入覆盖，「凭什么」一节逐字等于验收按登记的 `context_role` 从包里自己拼出的清单，六问指引列出同一串引用。当前对象的贡献组件是「为什么」的第一条依据、指引以它开头，不计入「凭什么」；上层的贡献组件不进清单。
  - 预算（#70，契约第 15.3 节、补 48 与决 18）：默认 100000 字符，每个对象 10 条事件、近 30 天同 0.1，Mission 超出的事件记为 `over_level_cap`。收紧到一半与 10 字符时按补 48 的四步裁：先由远及近裁上层不在 Why 链上的块，再裁最旧的事件，再由远及近裁跨链关系与上层的快照，Why 链上的项最后才裁；Why 链上的项由验收按包里读回的字段自己算（上层定义类块、多取的一跳、被层号更小的块值或组件引用钉到的上层块）。当前对象的块与最新快照不裁。覆盖随裁剪变（#103 补 0.1）：一半与 10 字符时，六问的依据都是包里留下的引用、没有裁掉的，答不上的给缺口；10 字符时「发生了什么」只剩当前对象的事件。
  - Why 链留到最后：预算只比整包少一个字符时，只裁上层不在 Why 链上的块、从最远层起，事件与 Why 链上的项都在（0.1 会先裁最旧的事件）；10 字符时 Why 链上的项在其余一切之后才裁，最后三条依次是 Task 的 Activity 全景、Task 计划与任务定义。Activity 的执行目的与要求引了 Task 的计划条目，Task 的 Activity 全景（计划类）因此在 Why 链上；没被引到的 Mission 的 Task 全景在第一步裁。#80 起约束不再单独成块、正式块都是定义类，上层不在 Why 链上的只剩没被引到的计划类块，「最远层」按它们算。10 字符时上层都裁掉，「为什么」只剩当前对象的贡献组件。
  - 每对象只留一条时，各层留最新的那条，当前对象另外留下最近一次指派（Task 的责任人指派给 Agent）与推出它当前生命周期的开始，这两条不计入上限；近 1 天的窗口只取窗口里的事件。
  - 每次调用恰好落一行，行里存的就是返回的包、计划、覆盖与预算；同一世界状态下两次调用（换一个 scope 里的读者）包、计划与覆盖相同；从较早的一条快照出发，状态取这条快照；owner 也改不了包的行。
  - 拒绝：另一 scope 的身份与不存在的对象 404、空问题与超范围的窗口 422，都不落行；另一 scope 的 0.1 对象仍取 0.1 的上下文（不带契约版本，带六问指引，下文按层分节）。
- #55 Mission 的执行生命周期与关注标记（放在 #56 之后跑，Mission 都挂在本场景新建并确认的周期目标下，Owner 是 `owner_a`，DRI 是单元 a 的 DRI）：
  - 状态表的每一格经 HTTP 各走一条，每步读回 `records.lifecycle` 的状态与推出它的事件：立项三格（在主线上再走一遍）、开始（Owner 的 Agent 与 Owner 各一条）、交付两格、验收通过、退回、重开；取消与关注标记从六个非终态各走一条（每个状态一个新 Mission，先标记、再取消）。生命周期事件是 0.2 的 `start`／`deliver` 等，钉到当前最新修订，内容里的引用已钉定。
  - 开始：Owner 的 Agent（单元里持 AGENT 的 Agent）带写入声明记开始，事件记录者是 Agent、回执不经 `responsible` 属性；不带声明是 `INVALID_REQUEST`。DRI、单元里另一位 Owner、IC、持 DRI 角色的 Agent 记开始都是 `FORBIDDEN`。
  - 交付只由 Owner：Owner 的 Agent 与 DRI 交付被拒；验收通过、退回、重开、取消只由 DRI：Owner 的 Agent（不在 Agent 面上）、Owner、单元里另一位 Owner、另一单元的 DRI 验收被拒，Owner 退回、取消被拒（`FORBIDDEN`）。
  - 未列出的组合与重复（`INVALID_STATE`）：已成立时交付、验收、重开，草稿开始，重复开始、重复交付，调整中验收，已关闭时交付、取消、开轮、标记与再指派，已取消时再取消、重开、开始、标记。
  - 撤回同 #53：Agent 撤回自己记的开始回到已成立，原事件保留，取事件给出被撤回关系；DRI 撤回开始、Owner 撤回验收是 `FORBIDDEN`；撤回撤回事件、撤回更早的交付是 `INVALID_STATE`；DRI 撤回验收回到已交付、撤回取消回到进行中。
  - 上层不改变下层（补 19）：Mission 下两条 Task 都关闭后 Mission 仍在进行中、推出事件不变；Mission 验收关闭、取消之后，下面进行中的 Task 与已关闭的 Task 都不变。
  - #54 转来的补验：进行中、已交付、调整中各由 Owner 带候选开轮（`business.round` 给出开轮事件与所在段）、DRI 接受写回，生命周期与推出它的事件不变，执行计划取当前值，正式内容指针挪到写回的修订；已关闭、已取消时 Owner 修订执行计划与外部引用、Co-Agent 修订执行计划都是 `INVALID_STATE`。
  - 关注标记：只由 CEO 本人记——DRI、Owner 是 `FORBIDDEN`，单元里持 CEO 角色的 Agent 也是 `FORBIDDEN`；标记出一个新修订只置 `core_battle`（读投影 `business.attributes.core_battle` 为真），生命周期、推出它的事件与责任人不变，草稿时正式内容指针不动、已成立时生效修订随新修订移动；事件是一条 `core_battle.marked` 记录事件，记录者是 CEO，钉到新修订，内容写进事件。第二次标记是 `INVALID_STATE`（守卫 once），带撤回参数是 `INVALID_REQUEST`（记录事件不撤回）；同键重放返回原回执、只有一条事件。一轮重走进行中标记，DRI 写回之后标记仍在，Owner 照常开始。
  - 一轮进行中进入终态（#69，补 47）：已交付时 Owner 带候选开轮，DRI 验收通过进入已关闭，这一轮作废（`business.round` 为空，版本、正式内容指针与 Mission 计划都不变），DRI 再确认接受是 `INVALID_STATE`；DRI 撤回验收回到已交付，这一轮连同候选原样回来，DRI 确认接受照常写回。进行中时开轮后取消，这一轮作废；撤回取消回到进行中、一轮回来；再取消又作废，确认接受是 `INVALID_STATE`。
- #62 代记（放在 #55 之后跑，周期目标、公司级长期目标、Mission 与 Task 都新建；服务主体 `tianshu` 在公司域与单元 a 持 AGENT）：
  - 登记委托：CEO（门，单元 a）、Mission 的 Owner（指派，单元 a）、Task 的责任人（生命周期，单元 a）各给 `tianshu` 登记一条，单元里另一位 IC（之后被撤掉指派）也给 `tianshu` 登记一条生命周期委托，Task 的责任人另给单元里的 Agent 登记一条八秒后到期的。登记是一条以 Company 为主体的 `delegation.granted` 记录事件，钉住 Company 的当前修订，`detail` 写受托人、动作族、域与按 UTC 规范化的有效期，记录者是委托人本人。拒绝：Agent 登记（`FORBIDDEN`），受托人是人或不是本 scope 的主体、动作族含待决的建对象、域在 scope 外、有效期已过、登记本身带 `on_behalf_of`（`INVALID_REQUEST`）。
  - 读投影 `identity.delegations` 给委托范围覆盖对象所在域的当前有效委托（登记事件、事件引用、委托人、受托人、动作族、域、有效期、登记时刻）；公司域的长期目标没有覆盖它的委托，为空。
  - 代记通过：`tianshu` 代 CEO 确认周期目标（接受，生命周期与正式内容指针同 CEO 本人记，回执用到的指派是 CEO 在单元 a 的 CEO 指派）、代 CEO 标 Mission 为核心战役（#55 的关注标记）、代 Mission 的 Owner 指派 Task（回执经 Mission 的 `responsible` 属性成立，用到的是 Owner 的指派）、代 Task 的责任人开始与交付（不带写入声明）。事件行的记录者是 `tianshu`，`on_behalf_of`、外部记录 id 与外部确认时刻按请求写入，确认时刻不晚于记录时刻，发生时刻等于记录时刻；回执的记录者是 `tianshu`，结果里有被代记的人、外部确认记录与用到的那条委托；取事件给出记录者（Agent）、被代记的人与外部确认记录。同键重放代记命令返回原回执、只有一条事件。
  - 撤销：Owner 撤销自己的委托，记一条引用登记事件的 `delegation.revoked`（主体同为 Company，不用 `supersedes_event_id`），读投影随即不再列它；此后代 Owner 再指派被拒，Owner 本人照样能再指派；原来的代记命令重放不成功（`FORBIDDEN`）。再撤一次是 `INVALID_STATE`；撤别人的委托、Agent 撤销是 `FORBIDDEN`；撤不存在的事件或不是登记的事件是 `INVALID_REQUEST`。登记与撤销的错期望版本（主体 Company，写在 `expected_versions` 里）各一条拒绝，委托人本人撤不存在的事件被拒（#103）。
  - 代记拒绝（`FORBIDDEN`，库快照不变，并核对拒绝说明是委托不在还是记录者不符）：委托已过期（到期后读投影不再列它）、已撤销、动作族不在范围（CEO 只委托了门，代他指派责任单元）、域不在范围（代 CEO 确认公司域的长期目标）、委托人不再是 scope 内有效的人（撤掉他唯一的指派后读投影不再列它）、被代记的人自己无权（代 Task 的责任人验收 Task）；记录者是人、不是受托人的 Agent、代一位没有委托给它的人。代记带写入声明、外部确认时刻在将来、给不可代记的动作（修订）带 `on_behalf_of` 是 `INVALID_REQUEST`。
  - 本人撤回：Task 的责任人本人撤回代他记的交付，回到进行中，撤回事件的记录者是他、不带代记信息；之后再代记交付，Mission 的 Owner 本人验收关闭——生命周期按被代记的人算。
  - 议题族（#71，补 49）：单元 a 的 Co-Agent 在代记 Mission 的执行状态快照里提出一个问题、路由给 ic_a。ic_a 只委托了生命周期族时，天枢代他承接是 `FORBIDDEN`（委托不在，库快照不变）；天枢以自己的身份承接也是 `FORBIDDEN`（承接只由人记）。ic_a 给天枢登记单元 a 的议题族委托后，天枢代他承接（已路由到已承接）、退回形成（已承接到形成中）；再提出、路由后 ic_a 本人承接，天枢代他处置（本层处理，进入已处置）。三条代记事件的记录者是天枢，被代记的人、外部记录 id 与外部确认时刻按请求写入，发生时刻等于记录时刻；回执带被代记的人、外部确认记录与那条议题族委托，用到的是 ic_a 的指派；读投影 `records.open_issues` 给出每一步的状态、推出它的事件与承接人，处置后不再列出；取事件给出记录者与被代记的人。处置的同键重放返回原回执、只有一条事件。
- #57 MCP 端到端（放在 #62 之后跑，对象都新建）：`tkos-world-mcp` 经安装后的命令入口启动，`TKOS_WORLD_CONTRACT_VERSION=tkos.world/0.2`，以单元里 Agent（`agent_a`）的凭证打真 API；场景是新确认的周期目标下一条已成立的 Mission、其下指派给 IC 的 Task（两条验收条件）与指派给该 Agent 的 Activity。
  - 工具清单恰好是 0.2 Agent 面的五读八写（列对象随 #63 加入，提出问题、路由问题、退回形成随 #61 加入；下面的四读指取对象、取事件、取状态、取上下文，五写指经 MCP 驱动的五个）。
  - 四读：取对象分三组、写明契约版本 0.2；取事件列出经 MCP 记的开始、外部事件与交付；取状态返回经 MCP 写的快照及其来源事件；取上下文只交出包 id、Markdown、覆盖与预算四项，包按 id 在落表的那一行里核对（记录者是 Agent、契约版本 0.2、Markdown 逐字相同）。
  - 五写经 prepare 再 commit，每次写之前重新取对象、目标取 `business` 组：Agent 开始 Activity、记一条以 Activity 与 Task 验收条件（组件形式）为主体的外部事件、写一条以它为来源事件的执行状态快照（带问题组件）、修订 Activity 的执行指令（触及正式块，声明要求人工验收）、交付 Activity，再作为 Owner 的 Agent 开始 Mission。回执与事件的记录者都是 Agent、契约版本 0.2、事件种类逐条对上；Activity 读回已交付、Mission 读回进行中，推出它们的正是这两条事件。
  - 拒绝：缺写入声明的外部事件由 HTTP 面拒绝，经 MCP 拿到的错误体与直接打 HTTP 的逐字相同；#103 补 0.1 的三个写工具：外部事件的声明缺 scene、trigger、human_acceptance 各一条，写快照与修订不带声明各一条，同样逐字相同；带 `on_behalf_of` 的交付、验收通过、指派与 Mission 承诺在发请求之前就返回 `INVALID_ARGUMENTS`；这些拒绝前后库快照不变。
  - 运行日志：每次调用一行、序号连续、不含凭证；组件引用整条记下（取对象、取事件的 `refs`，取状态与取上下文的 `read_refs` 里的问题组件与验收条件），事件引用 `event:<id>` 记下（取状态的来源事件、取上下文）；写入都带幂等键。
- #63 列对象、外部引用与 0.1 对象的 0.2 视图（`listing.py`，放在 #57 之后跑，对象都新建）：先核对迁移 0039 建了外部引用的查找索引；单元 a 的 DRI 建两个周期（`2031-07`、`2031-08`）的周期目标，各挂 Mission，7 月的 Mission 下挂 Task 与 Activity、8 月的下挂 Task，两个 Mission 各有一条快照（带周期），7 月的周期目标与 Mission 带外部引用。
  - 每种筛选各一条，期望取独立的只读 SQL（本 scope 的对象按域、类型，按建立时刻与 id 排序）或本场景播种的对象：`period` 列出该周期的周期目标、它的 Mission、Task、Activity 与该周期的快照（Mission 按其周期目标的周期被筛到，另一周期的不在）；`unit_id` 列出单元所在域里的对象（含单元本身）；`domain_id`；`type`（含 StateSnapshot，类别是时间记录）；组合筛选；`external_system` 与 `external_id` 查回唯一对象，查不到为空；只给 `external_system` 列出带该系统引用的对象；Agent 读到的相同。
  - 对象头逐项对着取对象核对：类型、中文名、类别、标题、`version`、`revision_id`、`object_version`、生命周期（等于 `records.lifecycle`）、域、外部引用与契约版本，键恰好是这些。
  - 分页：单元 a 的全部对象按 `limit=7` 顺着 `next_cursor` 取完，顺序与 SQL 一致、不漏不重，每页 7 条、最后一页余数；游标换了筛选、换了凭证或乱写都是 `INVALID_REQUEST`。
  - 拒绝：`unit_id` 与 `domain_id` 同给、`unit_id` 不是责任单元、坏的 `period`、`type`、只给 `external_id`、不认识的参数、`limit` 越界是 `INVALID_REQUEST`；随机或别的 scope 的 `unit_id`、别的 scope 的 `domain_id` 是 `NOT_FOUND`；别的 scope 里按本 scope 的外部系统查不到东西。
  - 外部引用唯一（按各对象的最新修订）：另建一个带同一 `(system, id)` 的 Task、修订另一个 Task 加上它，都是 `INVALID_STATE`，错误信息写出已占用它的对象，prepare 与 commit 两个入口上库快照不变；同一对象的列表里同一对写两次是 `INVALID_REQUEST`。Mission 被指派出新修订后按外部引用仍只查回它一个；Mission 修订去掉它之后，另一个 Task 修订加上它成功，查找随之改指。
  - 0.1 视图（另一 scope，装 0.1）：0.1 的 CEO 经 HTTP 建一条公司级长期目标（块内引用 Company）与它的一条快照。默认读仍是 0.1 形状（取对象、取快照、取状态都不变）；带 `view=tkos.world/0.2` 时按三组给出：`business` 的键同 0.2（含 #79 的 `projection`，0.1 视图为 null；#93 的 `referenced_by`、`supersedes`；0.2 对象的对象头核对时另核 `business` 的键集合），内容按 0.1 登记（属性、三个块，块类别为 null、没有组件与台账），0.1 的引用读成 0.2 的对象形式（钉定结构补上 `component: null`），`identity` 是按角色解析的 CEO、没有委托，`records` 的生命周期等于 0.1 读到的、推出它的是 0.1 的 `object.created`；最新快照是只读的 `legacy_0_1`（`progress`、`issue`、`artifacts` 三块，生成者是写它的 CEO，没有来源事件，未经确认）。按 id 读快照、取状态（含按时点取到空）都给同一个视图，`version` 参数照常；0.2 对象带不带参数读到的相同；`view` 取别的值是 `INVALID_REQUEST`。列对象在 0.1 的 scope 里列出这三个 0.1 对象，契约版本 0.1，长期目标的生命周期按 0.1。之后 0.1 的 CEO 把长期目标修订一次（#93）：0.1 视图的 `supersedes` 与 `referenced_by` 同 0.1 自己读到的（版本 1 为空、版本 2 钉到版本 1，补上 `component: null`；没有指向它的跨链关系）。
- #61 Issue（`issues.py`，放在 #63 之后跑，对象都新建）：单元 a 里一条已开始的 Mission（Owner 是 `owner_a`）与它下面指派给 `ic_a` 的 Task；单元里的 Co-Agent（`agent_a`，MF）先记一条每周同步的外部事件，再以它为来源事件写 Mission 的三条执行状态快照，问题组件都在 `issues` 块里，身份是（Mission，组件 id）。
  - 状态表的十三格经 HTTP 各走一条，每步核对回执给出的 Issue 状态与读投影 `records.open_issues`（状态、推出它的事件、当前路由的承接人、已承接的承接人）：MF 提出（未提出→待路由）、MF 路由给人、Mission 的 Owner 改路由（已路由自环，推出它的事件不变）、承接人本人承接、承接人退回（已承接→形成中）、Owner 不带声明再提出（形成中→待路由）、MF 作为路由者退回（已路由→形成中）；六类处置各一条，`no_action_close`、`current_layer_action`、`roll_forward`、`immediate_reopen` 进入已处置、`route_escalate` 回到待路由、`pushback` 进入形成中，事件带 `disposition` 与理由。
  - 事件与回执：每个动作恰好一条 0.2 的 Issue 记录事件，`subject_refs` 是问题组件的组件引用与 Mission 当前版本的对象引用，发生时刻等于记录时刻，路由的 `detail` 写承接人，内容里的引用已钉定；回执不带目标、不改任何对象版本；同键重放返回原回执、只有一条事件。取事件：Mission 的事件列出全部 Issue 事件（带产生它的动作与处置），快照的事件列出指向它组件的那几条。
  - 同一问题跨快照：后续快照带同一个 id 仍是同一问题（再提出是 `INVALID_STATE`），读投影改指最新那条快照里的组件；用较早快照的组件引用承接也指同一问题。
  - 业务对象不变：处置前后与全部 Issue 动作之后，Mission 的生命周期（进行中，推出它的仍是开始）、Mission 与 Task 的对象行都不变，整场只多出两条快照的修订。
  - 拒绝（prepare 与 commit 两个入口上库快照不变）：待路由、已路由、已承接时重复提出与已处置的再提出、再路由（`INVALID_STATE`）；前一位承接人、Owner、单元里另一位 Owner 承接、处置或退回（`FORBIDDEN`），改路由后前一轮的承接人既不能承接也不能退回；`agent_a` 与单元里持 CEO 的 Agent 承接、Agent 处置（`FORBIDDEN`，不在 Agent 面上）；Task 的责任人（不在 Mission 主干上）与单元里另一位 Owner 提出、在单元 a 没有角色的 Agent 与人提出（`FORBIDDEN`）；状态表没列的组合（待路由时承接、退回、处置，已路由时处置，已承接时路由，形成中时路由，`INVALID_STATE`）；缺理由、理由只有空白、处置不在六类（`INVALID_REQUEST`）；承接人是 Agent、没有指派的人、不存在的身份或另一 scope 的人（`INVALID_REQUEST`，#69 起承接人是 scope 内有效的人、不限单元）；Agent 提出、退回缺写入声明，`issue_ref` 指向进展条目、Task 的验收条件、不存在的组件、不存在的快照版本、别的块（`INVALID_REQUEST`），指向 scope 里没有的对象（`NOT_FOUND`）；提出时带目标、带 `on_behalf_of`（`INVALID_REQUEST`，提出不可代记；承接、处置与退回形成的代记见 #62 的议题族）。
  - 承接人不限单元（#69，补 44）：MF 把问题路由给单元 b 的 DRI（他在单元 a 不持任何角色），他本人承接、退回形成，再次路由后承接、处置（`current_layer_action`），每步的记录者都是他；另一 scope 的人承接、处置是 `NOT_FOUND`，Agent、单元 c 的 DRI、单元 a 的 DRI 与单元里另一位 Owner 承接或处置是 `FORBIDDEN`。
  - 已处置的不再提出，复发用新 id：第三条快照带新 id 的组件、引用原问题，提出时内容引用原问题与它的处置事件。转交或上报后由 DRI 改路由给 CEO（在单元 a 持 CEO），CEO 本人承接。更正可以指向 Issue 事件（`correction` 以 `supersedes_event_id` 指向路由事件），取事件给出被更正关系，问题的状态不变。
  - 读投影：`records.open_issues` 只列提出过、还没处置的问题（五条，按第一条 Issue 事件的顺序），每条恰好是组件 id、`issue_ref`（最新那条快照里的组件引用，两种形式）、正文、核心判断问题、最低充分责任主体、快照时点、生命周期、当前路由的承接人（已路由、已承接时）与承接人（已承接时）；已处置的与只记在快照里、从没提出的不在其中；没有问题的对象为空列表。
- #60 长期目标与周期目标的收口（`goal_closure.py`，放在 #61 之后跑，对象都新建；进入时 scope 里还没有已确认的公司复盘）。复盘确认的目标是快照：快照不修订、对象行不前进，期望版本取列对象头里的 `object_version`（每条快照带一个独有的周期，按类型与周期列出它）。
  - 形成锚定：挂在草稿长期目标上的周期目标承诺被拒；CEO 确认长期目标（带 `returns_to: strategy`，事件 `detail` 只多这一项，这条动作只写一条 `confirm`，没有提出任何问题）后，不带 `review_ref` 的周期目标照常承诺与确认（第一个周期）。`review_ref` 建对象时写，读回 `based_on_review` 关系与钉定结构；指向目标状态快照、指向 Company、写成块形式都是 `INVALID_REQUEST`；指向未确认的公司复盘时承诺被拒，CEO 确认那条复盘后承诺与确认放行；scope 有了已确认的公司复盘之后，不带 `review_ref` 的周期目标承诺被拒；草稿期改指另一条（未确认的仍被拒，改指已确认的放行），已承诺后改指是 `INVALID_STATE`；一轮重走的候选可以改指 `review_ref`（#69，补 45），形成锚定按候选判：改指未确认的复盘是 `INVALID_STATE`；第一个周期不带 `review_ref` 的周期目标在 scope 有了已确认的公司复盘之后，候选不给 `review_ref` 时开轮被拒（`INVALID_STATE`，`formation_anchors`），候选改指已确认的复盘则开轮，CEO 确认接受写回，`review_ref` 随之改指，生命周期与推出它的事件不变，正式内容指针挪到写回的修订。长期目标被终止后，挂它的草稿周期目标承诺被拒，已承诺的确认接受被拒、退回照常。
  - 再确认：长期目标（带内容与 `returns_to`）、周期目标各一条：版本与修订 id 不变、修订行数不变、取事件只多一条；事件是门事件 `reconfirm`、不带结果，钉住当前最新修订，生命周期与推出它的事件不变；同键重放返回原回执。DRI 与持 CEO 角色的 Agent 再确认是 `FORBIDDEN`；带候选、带撤回、周期目标带 `returns_to`、`returns_to` 取别的值、撤回带 `returns_to` 是 `INVALID_REQUEST`。
  - 公司复盘（#79 起多了整体经营状态、关键风险与问题，都可缺省）：复盘快照写上整体经营状态，确认后读回的快照按登记九块，关键风险与问题给标准句；复盘的 id 与形成锚定的守卫不变。
  - 公司复盘确认：一条门事件 `review.confirmed`，`subject_refs` 依次钉住快照与 Company 的当前修订，回执不改任何对象行；Company 没有生命周期，其余对象的生命周期不变；快照按 id 读回与确认前逐字相同（仍标未经确认）；Company 的 `records.confirmed_review` 给确认事件（事件引用、确认时刻、记录者、被代记的人）与快照视图。再确认同一条、撤回它都是 `INVALID_STATE`（登记 `review_confirmed_on_company`）；DRI、公司域的 Agent 确认是 `FORBIDDEN`；目标不是快照是 `ACTION_NOT_SUPPORTED_FOR_PROTOCOL`；长期目标与责任单元的快照是 `INVALID_STATE`。多条已确认复盘以 `as_of` 最新为准：先确认较新的、再确认较早的，读投影仍给较新的；再确认一条更新的，读投影随之改。
  - 周期目标的复盘确认：已承诺时被拒；DRI、持 CEO 角色的 Agent 被拒；CEO 确认一条以它为主体的期末快照，周期目标进入已关闭、推出它的正是这条事件，不出修订，回执里只有周期目标的行版本前进一次，`records.confirmed_review` 给这条快照，取周期目标的事件看得到它。已关闭后另一条快照的复盘确认被拒；撤回须由 CEO、指向同一条快照上的原事件，撤回后回到已确认、读投影不再给已确认复盘、取事件给出被撤回关系；再以另一条快照关闭，读投影给这一条。已关闭的周期目标再确认、取消、承诺、确认、修订（正式与活动属性）都是 `INVALID_STATE`。
  - 取消与终止：周期目标从草稿、已承诺、已确认各由 CEO 取消进入已取消（DRI 是 `FORBIDDEN`，只由上一级责任人记；Agent 不在 Agent 面上），事件是生命周期事件 `cancel`、不出修订；取消后承诺、确认、再确认、再取消、修订都是 `INVALID_STATE`；CEO 撤回取消回到原状态。一轮进行中（#69，补 47）：DRI 带候选开轮后，CEO 以期末快照复盘确认关闭，这一轮作废、什么都不写回，确认接受是 `INVALID_STATE`；CEO 撤回复盘确认回到已确认、这一轮连同候选回来，确认接受照常写回；另一条开轮后 CEO 取消，作废；撤回取消、一轮回来；再取消又作废。长期目标从草稿、已确认各由 CEO 终止进入已终止（DRI 与 Agent 是 `FORBIDDEN`），事件是 `cancel`，正式内容指针不收回；终止后再确认、带候选的确认、再取消、修订都是 `INVALID_STATE`。
  - 代记：CEO 给 `tianshu` 登记门与生命周期两族、公司域与单元 a 的委托；`tianshu` 代 CEO 再确认长期目标（带 `returns_to`）与周期目标、确认公司复盘（读投影的已确认复盘给出记录者 `tianshu` 与被代记的 CEO）、以期末快照关闭周期目标、取消周期目标、终止长期目标，事件行的记录者、被代记的人与外部确认记录逐条核对，回执写明用到的委托；代一位没有委托给它的人被拒。复盘确认的重放返回原回执、只有一条事件。
- #59 Strategy 的门（`strategy.py`，放在 #60 之后跑，用主干上的 Strategy：此前一直是草稿，责任单元 a 的架构引用钉在它的版本 1，其下挂着前面各场景的对象）。被指定的人是单元 a、b、c 的 DRI，他们在 Strategy 所在的公司域不持任何角色：
  - 没有一轮时 Agreement、确认、再确认都是 `INVALID_STATE`。指定本轮：空列表、同一人两次、没有任何指派的人、Agent、另一 scope 的人、不存在的身份是 `INVALID_REQUEST`；公司域的 IC（策略放行，不是责任人）、单元 DRI、公司域持 AGENT 的 Agent 指定是 `FORBIDDEN`；草稿里带候选是 `INVALID_STATE`。
  - CEO 指定两人：一条 `assign` 记录事件，`detail` 写被指定的人，不出新修订，生命周期与推出它的事件不变；读投影 `business.round` 给开轮事件、所在段、被指定的人、Agreement 与还差谁。公司域的 IC、另一单元的 DRI、CEO 本人（都没被指定）记 Agreement 是 `FORBIDDEN`，持角色的 Agent 也是。
  - 单元 a 的 DRI 记 Agreement（决 13：不按策略的角色表判权）：一条 `agreement` 门事件，内容是他的判断，`detail` 钉住本轮的指派与所同意的修订；回执用到的是他在单元 a 的指派；同键重放返回原回执；再记同一内容是 `INVALID_STATE`。草稿又被修订后另一人记的不补齐（钉旧修订的不计，还差的人读回来），本人在新修订上再记即补齐，进入已达成判断。
  - 已达成判断时再指定、直接改正式内容、再记 Agreement、再确认都是 `INVALID_STATE`。撤回：没推出状态的 Agreement 不能撤（`INVALID_STATE`），别人记的不能撤（`FORBIDDEN`），本人撤回补齐的那条回到草稿、本人再记又补齐。CEO 退回：本轮作废，再记 Agreement 是 `INVALID_STATE`；公司域的 IC、单元 DRI 确认是 `FORBIDDEN`。
  - 重新指定即新一轮：上一轮的 Agreement 作废，不在新一轮的人记是 `FORBIDDEN`；新一轮补齐后 CEO 确认接受，进入已生效，不出新修订，正式内容指针挪到当时的最新修订。
  - 已生效：直接改正式块是 `INVALID_STATE`，外部引用照改（生效修订随之移动）；没有一轮时确认、Agreement 是 `INVALID_STATE`。再确认（继续有效）是一条 `reconfirm` 门事件，不出新修订，生命周期、推出它的事件与正式内容指针都不变；再确认带撤回参数是 `INVALID_REQUEST`，单元 DRI 再确认是 `FORBIDDEN`。
  - 带候选开轮：候选含活动属性是 `INVALID_REQUEST`；开轮不改生命周期、不出新修订，候选随指派事件留存，读投影给出候选；Agreement 钉住本轮与它的候选；补齐前重新指定换成新一轮与新候选；补齐后再指定是 `INVALID_STATE`。CEO 确认接受把候选写回为新修订（标题、战略选择、新的责任单元条目进台账，外部引用取当前值），正式内容指针挪过去，生命周期与推出它的事件不变。写回前后按列对象取 scope 里全部对象头：Strategy 以外逐项相同，只多一条事件；责任单元 a 的架构引用仍钉在 Strategy 版本 1（新版生效不重开下游，补 19）。此后撤回让它生效的那条确认是 `INVALID_STATE`。
  - 结论为不改的一轮：不带候选、补齐后确认接受是 `INVALID_STATE`，由再确认结束，不出新修订；带候选的一轮被 CEO 退回，本轮作废、什么都不写回。
  - 代记（契约第 14 节）：单元 b 的 DRI 只给天枢登记单元 b 的门委托时代他记是 `FORBIDDEN`（委托不覆盖 Strategy 所在的公司域）；单元 c 的 DRI 委托了公司域、但不在本轮，代他记是 `FORBIDDEN`；天枢自己记是 `FORBIDDEN`。单元 b 的 DRI 登记公司域的门委托后，天枢代他记一条 Agreement：事件与回执记下记录者、被代记的人、外部记录与用到的委托，回执用到的是他本人的指派，读投影的一轮算他已记；同键重放返回原回执；他本人再记同一内容是 `INVALID_STATE`；单元 a 的 DRI 补齐后由再确认结束本轮。
- #64 取上下文补齐（`context_fill.py`，放在 #59 之后、撤销之前跑，对象都新建）：单元 a 的 DRI 在主干的单元长期目标下建一条周期目标并承诺，CEO 给 `tianshu` 登记门的委托，`tianshu` 代 CEO 确认；再在它下面建一条 Mission，DRI 指派 Owner。
  - 从单元周期目标出发：单元长期目标沿 `goal_ref` 多取一跳到公司级长期目标（该层的 `hop` 只带定义类块，检索计划 `hops` 记下出处与所读版本，别的层没有一跳）；Why 覆盖的依据先是周期目标自己的贡献组件（本周期必要性），然后有公司级长期目标、Strategy 与 Company 的块或组件（公司级目标的成功标准以组件引用给出），依据都在包里；六问指引的「为什么」以当前对象的贡献开头，再由近及远写到公司级长期目标、战略与公司。
  - Markdown 开头是标题与六问指引，然后恰好是为什么、做什么、谁负责、现在怎样、发生了什么、凭什么六节，各节放对内容（上层的定义类块、当前对象的组件、逐层的责任人、生命周期、事件；「凭什么」是按组件取上下文角色逐层列出的约束与验收清单，#79 起约束不再单独成块）。
  - 投影项（#79）：Mission 下一条 Task 的任务定义带贡献、工作结果与验收标准；从 Mission 出发，包里只有出发对象带投影项「Task 预期结果与质量标准」（恰好工作结果与验收标准两条，与取对象读到的相同），放在「做什么」最后，六问指引写出条数，预算 10 字符也不裁。从责任单元出发，「战役引用」恰好是列对象按域列出的全部 Mission（只有引用）。
  - 事件行：代记的确认写出记录者与被代记的人两个名字（「天枢 代 CEO 记」），本人记的承诺只写记录者，包里的事件照取事件带记录者与被代记的人；从 Mission 出发，指派的事件行另写被指派者，包里的指派事件带被指派者，其余事件为空。
  - 同一世界状态换一个读者再取一次，Markdown、包、计划与覆盖逐字相同；预算收到一半与 10 字符：按补 48 的四步裁（同 #56 的写法：上层不在 Why 链上的块、最旧的事件、其余内容、Why 链上的项，后三步各自由远及近），当前对象的块不裁，六节都在，指引不再指向裁掉的内容（推出当前生命周期的事件一直在「现在怎样」里），10 字符时一跳被裁、`over_budget` 为真。MCP 取上下文仍只交四项，由 #57 的场景在同一个 API 进程上核对。
  - 形成时带入待带入的问题（第二段的 Issue 部分，契约补 43）：出发对象是登记里有门的类型（Strategy、长期目标、周期目标、Mission）就带入，不看它当前在哪个生命周期段——「处置之后主受影响对象还没记过门事件」已经让问题自然失效；若只在草稿或进行中的一轮里才带，立即重开的问题在对象还没重开时就看不到了，违背「必须被看到」。从周期目标出发带入主受影响对象是本单元（同一个域里的责任单元、长期目标、周期目标）的问题，从其他有门对象出发带入主受影响对象是它本身的问题；待带入指处置为带入下次形成或立即重开、此后主受影响对象没记过门事件（登记里 class 为 gate 的种类）。驱动三条：周期目标下另建一条 Mission，Co-Agent 写带问题组件的快照、提出并路由给 Owner，Owner 承接后处置为带入下次形成，从这条 Mission 取上下文，`context_pack.carried` 恰好是这一条（问题组件钉到那条快照、主受影响对象、核心判断问题、处置、处置事件与时刻、理由），Markdown 在六问指引之后多一节「形成时带入」，问题组件与处置事件计入「凭什么」的覆盖，预算 10 字符时这一节原样保留、检索计划里没有裁掉它；Owner 记承诺之后再取，不再带入；给单元长期目标写带问题的快照，DRI 处置为立即重开，从本单元的周期目标取上下文带入它（恰好这一条），换一个读者再取包相同。#69（补 46）：Co-Agent 给责任单元写带问题的单元状态快照，DRI 处置为带入下次形成，从本单元的周期目标取上下文带入长期目标与责任单元上的两条；CEO 再确认这条周期目标（本单元的周期目标记了门事件）之后，责任单元上的那条不再带入，长期目标上的照旧带入。
  - 形成周期目标时带入已确认的公司复盘与有效的长期目标（第二段的其余部分，契约第 15.3 节与补 43；进来时 scope 里已有 #60 确认的公司复盘，本场景周期目标的 `review_ref` 指向它）：从周期目标出发的包一定有「形成时带入」一节，`carried` 是 `{company_review, long_term_goals, issues}`。CEO 写并确认一条公司复盘，再取：带入的就是它，快照与整体经营状态、结果、关键结果差距、原因、关键变化、经营含义、关键风险、问题八块都钉到它的修订（没写的新块给标准句），材料不带，快照与有内容的块计入「凭什么」；再确认一条时点更晚的与一条时点更早、确认更晚的，带入的是时点最新的那条。本单元新建三条长期目标（确认、确认后终止、草稿）：带入的恰好是列对象按域列出的已确认长期目标（去掉周期目标 goal_ref 指的那条，它已在「为什么」里），每条是对象头与定义类块（定位与承接、目标定义）引用，非空的定义类块计入「为什么」；终止的与草稿不带。换一个读者再取包相同；预算 10 字符时这一节原样保留。
- #65 状态表逐格（`state_cells.py`，放在取上下文补齐之后、撤销指派之前，对象都新建）：先记一条外部事件、写一条公司复盘并由 CEO 确认，建一条单元长期目标并确认，周期目标带 `review_ref` 指向这条复盘；登记里七张状态表共 86 行，每行一个新主体（对象，或 Issue 的一个新问题组件）经 HTTP 推到起始状态，然后三条检查：
  - 拒绝：不是这一行「谁记」的人记（parent 的动作给对象自己的责任人、self 的给上一级、门给策略没列的角色、Agreement 给没被指定的人、承接处置退回给单元里另一位 Owner），`FORBIDDEN`，prepare 与 commit 两个入口库快照不变；
  - 进入：由「谁记」记下，读回状态与推出它的事件（自环不变；Issue 核对回执给出的状态与 `records.open_issues`，已处置的不在其中）；
  - 幂等：同键重放返回原回执、这张回执只有一条事件、状态不变；换键再记按登记推断——进入状态有同一动作的自环就照记且状态与推出事件不变，否则 `INVALID_STATE`（关注标记只标一次、同一人对同一内容只记一条 Agreement）。
  - 另补两格：Mission 的一轮被 DRI 退回即作废、什么都不写回；幂等键不同的同一条外部事件照记两条。
  - 每个动作的错期望版本与错引用（#103 补 0.1 的 W03-67、W03-68 与 META-02）：状态表里的 25 个动作各在第一次出现的那一行、进入之前，由「谁记」在这一格本来就能记的那条命令上只改版本或引用：错期望版本 `VERSION_CONFLICT`（Issue 的五个动作没有目标，写在 `expected_versions` 里）；有目标的 20 个，目标写成别的修订 `STALE_DEPENDENCY`；带内容的 23 个（指派与指定本轮不带），内容引用不存在的版本 `INVALID_REQUEST`；状态与库快照都不变。
- 并存：同名动作带 0.1 版本由 0.1 处理，0.1 对象读回仍是 0.1 形状，事件写成 0.1 行；0.1 请求打到默认 0.2 的 scope 被拒（`PROTOCOL_BINDING_CONFLICT`）。
- 撤角色与撤指派（`revocation`，在实验 E 之前跑）：单元 a 的 DRI 建一条 Mission、指派给一位只为这里播种的 Owner，取对象的 `identity.responsible` 列出他；撤掉他的 OWNER 指派后，属性仍指向他，取对象的责任人为空、Mission 不出修订，取上下文当前对象的责任人为空、「谁负责」覆盖是缺口、表头写「未指派」（#93，契约第 3.3 节同 0.1 第 4 节）。#103 补 0.1 的三条：这位 Owner（在单元 a 另持 IC）在撤 OWNER 之前建一条 Task、指派给 `ic_a`，`ic_a` 修订、开始、交付，改派给 `owner_a` 后 `ic_a` 重放那次修订是 `FORBIDDEN`（责任已移交）；撤掉 OWNER 后他建 Task、重放原来建 Task 的命令都是 `FORBIDDEN`，他记验收（0.2 的 `world_accept`；0.1 是记一条验收类外部事件、不关闭 Task）是 `FORBIDDEN`、Task 仍是已交付；单元 a 一位 IC 记一条外部事件后撤掉他唯一的指派，再记、重放都是 `FORBIDDEN`，取事件与取状态是 403。之后撤掉 CEO 的指派，原 0.2 命令不能重放成成功。
- #67 实验 E（`experiment_e.py`，在对照实验 B 之前跑）：在同一个库里新开一个随机 scope，不用前面场景的主干与身份。
  - 用 `experiments/world_v02` 的播种与回放：身份经 owner SQL 播种，控制面经维护 CLI 装，五个场景经 HTTP 播种。
  - 核对 scope 里的对象、事件与回执数：对象数等于清单的对象键数，事件与回执各一条一步，事件都是 0.2 的。清单不含凭据。
  - 从每个场景的起点做回放检查：六问应引用的各项读得到、从起点可达，经取上下文可恢复；诱饵都在、各有该有的样子。
  - 检查不证明矩阵的格；标准答案未经 E&O DRI 批准也照跑，批准只管实验跑器取用（见 `experiments/world_v02/README.md`）。
- #66 对照实验 B（`experiment_b.py`，排在实验 E 之后、四种取法对照之前，不证明矩阵的格）：Task-only 线与 Task+Activity 线各新开一个随机 tenant 的 scope（`experiments/world_v02/b_spec.json` 的角色名单，owner SQL 播种身份与凭证，控制面 CLI 装 0.2），用实验本身的代码（`b_seed`、`b_drive`、`b_observe`）打本次起的 API，与实例上跑的是同一段代码。
  - 播种：两条线读回都照冒烟的 `b_smoke_lines.json`（#75 起 `b_lines.json` 是试用回放的主干；Mission 已成立、Owner 与三个 Task 的责任人照计划、执行计划每个 Task 一条带责任人的计划条目；Task-only 线每段是 Task 计划块里的计划条目，责任人与 `plan_item` 的四个可选属性照段表（没写的读回为空，#83）、scope 里没有 Activity；Task+Activity 线每段是已指派的 Activity，`instruction` 块的执行事项、预期产出与成功 / 验收标准组件照段表），Task 与它之上的对象除 Task 的计划块外在两条线上同形。
  - 按冒烟脚本 `b_smoke.json` 驱动：两条线的 Mission 都已关闭（读投影），Task 都已关闭，Activity 都已关闭。
  - 日志与事件对得上：运行日志里每个提交了的动作在该 scope 的事件表里恰好一条事件，种类是登记里这个动作的事件种类、记录者是日志写的行动者、action_id 是日志记下的回执；scope 里的事件与回执数正好等于日志提交的动作数（被拒的动作什么也没留下）；取证经取事件读到的事件覆盖日志里的全部事件。
  - 表达结果：Task+Activity 线每一步都原生；Task-only 线原生、粗粒度、被拒都有，被拒的步骤带错误码，并有并入配对的步骤。播种与驱动再跑一遍一步不做、库里不多一条。
  - 五项观测由运行日志算出，依据的事件都在 Task+Activity 线的 scope 里；冒烟的结论与 `docs/world-v02-experiment-b.md` 第 7 节一致。
- #68 四种取法对照（`experiment_r.py`，排在对照实验 B 之后、放在最后跑，不证明矩阵的格，不调模型）：用实验 E 同一段播种代码在同一个库里再新开一个随机 scope，播种五个场景，再以 E&O Agent 的身份跑实验跑器的准备（`experiments.world_v02.experiment.prepare`：全量文本、每问的固定路径返回与 RAG 结果，写在输出目录的 `experiment-r/` 下）。
  - 全量文本覆盖整个 scope：读投影取到的对象与事件数等于只读 SQL 数出的对象与事件数。
  - 每个分块只带一条自己的引用：重新取一遍、重新切分，每块的来源按 MCP 运行日志的口径（`_content`）判出的恰好是它自己的引用，且写在它的第一行。
  - 取到的引用都在给模型的文本里：全量一份、每问固定路径与 RAG 各一份上下文文件，取到的每一项都以业务形式出现在文本里；都能经读投影读回：对象、块与组件按版本取对象找得到，事件在读投影取到的事件里。
  - 同成本对照：每问 RAG 装入的字符数不超过固定路径这一问交给模型的字符数，上限正等于它。

## 没有驱动的路径

#65 的状态表逐格：「拒绝」一格用记录者不符驱动；守卫不成立的拒绝只在各票自己的场景里驱动（Mission 立项的父周期目标已确认、周期目标的形成锚定、关注标记只标一次、复盘确认的快照以周期目标为主体），矩阵把它们也归到对应的格上。#64 第一段没有在 HTTP 上驱动的：从公司级长期目标出发（主干是它到 Company，不经 Strategy，也没有一跳）、从 Strategy 或 Company 出发的取上下文（从 Company 出发时空节与指引里的缺口由无库测试核对）。#64 的问题带入没有在 HTTP 上驱动的：从 Strategy 与长期目标出发、主受影响对象是此前周期目标的问题、责任单元上的问题不因别的单元的周期目标记门事件而失效（#69 只驱动了本单元周期目标记门事件后失效）、同时带入多条时的排序（从长期目标出发、排序、已关闭与还在处理的问题不带入由无库测试按假连接核对）。#64 形成时带入没有在 HTTP 上驱动的：scope 里还没有已确认公司复盘时的缺口句（前面的 goal_closure 已确认过复盘，由无库测试核对）。#57、#63、#61 没有驱动的：CLI 的 0.2 面（请求形状、白名单、列对象子命令与代记拒绝只在无库测试里打假 HTTP 核对）；MCP 的列对象工具与三个问题工具（同样只打假 HTTP，真 API 上的列对象由 #63、问题动作由 #61 直接打 HTTP 驱动）；#61 的状态表只以 Mission 为主受影响对象逐格驱动，长期目标与责任单元的问题只在 #64、#69 的形成时带入里驱动了提出到处置，周期目标与 Strategy 的问题（同一机制，快照的 `issues` 块）没有在 HTTP 上驱动；路由的最终复核（承接人在判权与提交之间失去全部指派，#69 起查 scope 内有效的人）没有驱动；MCP 的修订只驱动了无门的 Activity，有门对象活动块的 Agent 修订已由 #54 在 HTTP 上驱动。#69 没有在 HTTP 上驱动的：撤回重开回到已关闭时其间开的一轮作废、重开不恢复作废的一轮（纯函数测试覆盖）。#54 没有在 HTTP 上驱动的：留存的候选写回时已对不上此后的组件台账（`INVALID_STATE`，只在退回、草稿里直接修订、再撤回那条退回的路上出现，纯函数测试覆盖）。#53 的最终复核（被指派者的角色在判权与提交之间自然过期）没有在 HTTP 上驱动。#60 没有驱动的：代记撤回周期目标的复盘确认；复盘确认的最终复核（CEO 的指派在判权与提交之间过期）。#62 没有驱动的：最终复核里委托在判权与提交之间自然过期、被代记人的指派在其间过期；代记 Mission 的生命周期动作（机制同 Task，由无库测试核对可代记动作与登记的族一致）；代记撤回（服务主体代人撤回，规则同本人撤回）。#71 没有在 HTTP 上驱动的：承接人在另一单元时的代记（委托须覆盖问题所在的域，而不是承接人自己的单元）、委托不含议题族时代处置与代退回形成的拒绝、被代记的人不是承接人时的拒绝，都由无库测试换掉读库的几处、跑服务里的判权路径核对。#59 没有驱动的：代记指定本轮、确认生效与再确认（机制同其余代记，由无库测试核对它们在登记的族里）；指定本轮的最终复核（被指定的人在判权与提交之间失去全部指派）；一轮未结束时撤回让 Strategy 生效的那条确认（引擎收回正式内容并结束这一轮，本轮之前那一轮原样回来，纯函数测试覆盖）。#63 没有驱动的：同一 scope 里既有 0.1 又有 0.2 对象时的列对象（实验环境里 0.2 只在新 scope 启用，建不出这种 scope）；外部引用唯一性的并发写（靠认证时的 scope 栅栏串行化，同其余并发写一样没有驱动）；0.1 视图只驱动了长期目标与快照，0.1 的 Mission、Task、Activity 的三组视图由无库测试按纯函数核对；取事件、取上下文、取子对象没有 0.2 视图参数，对 0.1 对象仍是 0.1 形状。#50 里另有一处没有在 HTTP 上驱动：同 scope 内的非 world 对象（0.2 scope 里建不出来，以另一 scope 的 0.1 对象代替）。#66 对照实验 B 只在隔离库上用合成的冒烟脚本驱动：实例上的供给、播种与驱动没有跑，真实记录的转写与回放要等试用。#68 四种取法对照只跑准备与引用核对，不调模型：四组作答、指标、触发检查与报告只由无库测试按录好的运行核对。以下几项与 0.1 验收一样没有驱动：并发写、进程重启、故障注入、工作台与看板、证据上传、部署。

## 与 0.1 验收的对照（#103）

2026-10-03 的覆盖审计列出 0.1 验收逐条驱动过、0.2 代码里有但 0.2 验收没驱动的规则。#103 的第 1、2 组按下表补上，检查名沿用 0.1（0.1 按动作展开的名字在 0.2 里以 `world_<动作>_` 开头）：

| 审计条目 | 0.2 的场景 | 检查 |
|-|-|-|
| W03-17 建对象的判权 | `references` | `a_dri_cannot_create_in_a_domain_where_they_hold_no_role`、`only_the_ceo_creates_a_responsibility_unit`、`a_dri_cannot_create_under_another_units_goal` |
| W03-61 改派后不能重放 | `revocation` | `a_former_task_responsible_cannot_replay_a_revision_after_the_task_is_reassigned` |
| W03-63 撤了 OWNER | `revocation` | `an_owner_who_lost_the_owner_role_can_neither_create_nor_replay_a_creation`、`an_acceptance_by_an_owner_without_the_owner_role_does_not_close_the_task`（0.2 的验收是 `world_accept`，被拒） |
| W11-04 撤掉最后一条指派 | `revocation` | `an_identity_without_a_current_assignment_in_the_scope_can_neither_record_replay_nor_read` |
| W03-14、W03-15 放置与目标类型 | `references` | 八条 `<情形>_is_refused` |
| W03-21 声明的验收人 | `references` | `a_declaration_whose_acceptor_{is_an_agent,holds_no_role_in_the_scope,is_unknown}_is_refused` |
| W03-33、W03-36、W03-38 Mission 的跨链关系 | `revise_relate` | `relations_read_back_pinned_on_the_object_that_holds_them_and_the_other_end_is_untouched`、`a_relation_list_is_replaced_as_a_whole_so_it_can_be_emptied_and_a_replay_changes_nothing`、`a_contribution_goes_to_another_units_goal`、`a_contribution_does_not_go_to_a_company_level_goal` |
| W03-67、W03-68 门动作的错期望版本与错引用 | `state_cells` | 0.2 的 11 个门动作与关注标记各有 `world_<动作>_with_a_wrong_expected_version_is_refused`、`world_<动作>_citing_an_unknown_version_is_refused`，另有 `..._whose_target_is_not_the_latest_revision_is_refused` |
| W05-06 撤回由同一个门动作记 | `gates` | `a_withdrawal_is_recorded_by_the_same_gate_action_as_the_event_it_withdraws` |
| W08-03 改钉到同一对象的新版本 | `revise_relate` | `a_creation_reference_can_follow_the_same_object_to_a_newer_version` |
| W09-03 不存在的版本 404 | `revise_relate` | `a_version_that_does_not_exist_is_not_found` |
| W09-08、W09-14 取上下文 | `context_packs` | `every_block_is_cited_to_the_version_read_and_an_empty_block_reads_the_standard_sentence`、`coverage_follows_what_survived_the_trim` |
| W12-04 MCP 的三个写工具 | `mcp_end_to_end` | `a_write_missing_its_declaration_or_any_of_its_three_items_is_refused_by_http_and_returned_verbatim` |
| W01-02 升级应用的迁移 | `migration` | `the_upgrade_applied_exactly_the_world_migrations_of_the_accepted_source`（isolated_db 的 `upgrade.json` 不记 SHA256，改对库的迁移记录） |
| W02-02 契约字节不符 | `control_plane` | `a_profile_install_with_other_contract_bytes_is_refused_and_nothing_is_left_behind` |
| META-02 每个动作的错期望版本与错引用 | 见下 | 状态表里的 25 个动作在 `state_cells` 逐个驱动（上面 W03-67、W03-68 那一行的写法）；其余 7 个：建对象（`a_wrong_expected_version_is_refused`、`a_reference_to_a_version_that_does_not_exist_is_refused`）、修订（`a_wrong_expected_version_is_refused_for_a_revision`、`a_target_that_is_not_the_latest_revision_is_refused`）、建关系（`revise_relate` 的三条）、写快照与记外部事件（`state_events` 的两条）、登记与撤销委托（`delegation` 的两条） |
| META-04 账本守卫 | `tests/test_world_v02_acceptance_matrix.py` | 同名检查不能记两次、失败的检查记账即中止、失败的场景与运行错误不被通过的检查掩盖、矩阵外的检查让报告不通过 |
| UT-01、UT-02 契约与登记 | `tests/test_world_v02_contract.py` | 期望值抄自契约正文里不由登记生成的部分；正文与登记的名字逐个对照 |
| UT-05 写入声明 | `tests/test_world_v02_objects.py` | `test_a_declaration_missing_or_misstating_an_item_is_refused` |

不另加检查的：

- W09-02（旧版本按版本号读回、新版本 `supersedes` 指向它）：#93 已由 `an_older_version_still_reads_back_as_it_was` 与 `supersedes_pins_the_revision_the_read_one_replaced_and_the_first_revision_replaces_nothing` 驱动，审计（基于 96b1adb）早于 #93。
- META-02 的矩阵不加格：0.2 的票面十项按设计每个动作只要求一条拒绝（#65），错期望版本与错引用不单列为格。上表的检查都记在各动作的「拒绝」格上；登记委托不带目标、参数里没有引用，没有「错引用」这一类。
- UT-01：契约里的 13 张表（块清单、组件、payload、事件词表、动作、各状态表、处置）由登记生成，「不从登记推导」对它们做不到；它们与登记逐字一致由 `test_world_v02_contract_tables.py` 守着，块清单另按第 3.2 节抄了一遍。
- UT-02：0.2 正文第 6 节写「沿用 0.1 第 6 节」，第 7 节只写中文名，关系的 id 与名字（`has`、`serves`、`decomposes_to`、`supersedes` 等 10 个）与类型名 `StateSnapshot` 不在 0.2 正文里、在 0.1 正文里；测试把这 11 个名字固定下来，别的名字缺了照样失败。

没做的：

- META-03（只有通过的报告才能生成公开摘要与冻结检查点）：0.2 没有 `summarize.py`，冻结检查点 `docs/world-v02-freeze-checkpoint.md` 的哈希与数字是人抄的。加这个工具超出 #103「只加检查」的范围，留待另开票。

## 前提

- 隔离验收栈正在运行：`python3 acceptance/runtime/infra.py status`（项目 `tkos-ontology-runtime-acceptance`）。不连 54350/54351 的 Clark 联动栈。
- 基础 env 为仅本人可读的 `.runtime-acceptance/env.json`。不要打印 env、DSN 或令牌，也不要提交 `.runtime-acceptance/`。
- 分支 `world/0.2-pact` 上（#80）：实验 E、四种取法对照所用的场景与标准答案（#82）、对照实验 B 的两条线（#83）都已按新块改写；#83 的分支在隔离栈新库上整跑 871 项全过（2026-09-30）。矩阵要求库里事先只有 0.1 的事件行：跑过 `b_seed smoke`、`b_rehearse` 的库已有 0.2 事件，迁移组的检查会失败，矩阵另用新库。
- #103 补齐 0.1 对照之后（分支 `test/world-02-acceptance-parity`，2026-10-08）：隔离栈新库上整跑 985 项全过（此前 880 项，权限四条加 7 项、其余加 98 项），矩阵仍是 449 格（覆盖 444、不适用 5）。
- 0039 已随锁版冻结，不再改写（ADR-0009）。锁版前应用过旧 0039 的库再迁移会报「已应用的迁移文件被改动过」，要换新建的库；`infra.py up` 会把隔离栈的共享库 `tkos_runtime_acceptance` 迁移到当前检出的源码，它同样受这条限制。

## 建库并运行

```sh
COMMIT=$(git rev-parse HEAD)   # 要验收的提交；工作区必须与它一致
STAMP=$(date +%Y%m%d-%H%M%S)
.venv/bin/python -m acceptance.isolated_db.database create \
  --env-file .runtime-acceptance/env.json \
  --private .runtime-acceptance/world-v02-db-$STAMP \
  --output artifacts/runtime-acceptance/world-v02-db-$STAMP
.venv/bin/python -m acceptance.isolated_db.database upgrade \
  --env-file .runtime-acceptance/world-v02-db-$STAMP/env.json \
  --output artifacts/runtime-acceptance/world-v02-db-$STAMP-upgrade
RUN=$(date +%Y%m%d-%H%M%S)
.venv/bin/python -m acceptance.world_v02.run \
  --env-file .runtime-acceptance/world-v02-db-$STAMP/env.json \
  --upgrade-evidence artifacts/runtime-acceptance/world-v02-db-$STAMP-upgrade/upgrade.json \
  --commit $COMMIT \
  --private .runtime-acceptance/world-v02-$RUN \
  --output artifacts/runtime-acceptance/world-v02-$RUN
```

## 同库回归

0.1 验收要求播种前库里没有任何 scope，所以在同一个库上 0.1 先跑、0.2 矩阵后跑：

```sh
STAMP=$(date +%Y%m%d-%H%M%S)
DB=world-regress-db-$STAMP
.venv/bin/python -m acceptance.world_v01.database create \
  --env-file .runtime-acceptance/env.json \
  --private .runtime-acceptance/$DB \
  --output artifacts/runtime-acceptance/$DB
.venv/bin/python -m acceptance.world_v01.database upgrade --source src \
  --env-file .runtime-acceptance/$DB/env.json \
  --output artifacts/runtime-acceptance/$DB-upgrade
# 0.1：不给 --commit 是开发运行，248 项矩阵与四个门槛全过，但报告不写通过、退出码为 2，这是它的设计。
.venv/bin/python -m acceptance.world_v01.run \
  --env-file .runtime-acceptance/$DB/env.json \
  --database-evidence artifacts/runtime-acceptance/$DB/database.json \
  --upgrade-evidence artifacts/runtime-acceptance/$DB-upgrade/upgrade.json \
  --private .runtime-acceptance/world-regress-v01-$STAMP \
  --output artifacts/runtime-acceptance/world-regress-v01-$STAMP
# 0.2：同一个库的 env 与 upgrade.json；passed 为 true、退出码为 0，钉了提交时 world_v02_accepted 为 true。
.venv/bin/python -m acceptance.world_v02.run \
  --env-file .runtime-acceptance/$DB/env.json \
  --upgrade-evidence artifacts/runtime-acceptance/$DB-upgrade/upgrade.json \
  --commit $(git rev-parse HEAD) \
  --private .runtime-acceptance/world-regress-v02-$STAMP \
  --output artifacts/runtime-acceptance/world-regress-v02-$STAMP
```

0.1 的报告看 `matrix_passed`（248 项全过）、`gates`（四个门槛）与 `all_selected_scenarios_completed`；`world_api_accepted` 为 false 只因为没钉提交。0.2 的迁移检查在同库时核对库里已有的 0.1 事件行都没有 0.2 字段。
