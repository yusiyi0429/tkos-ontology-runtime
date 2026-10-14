# World 0.3 freeze checkpoint

- 锁版日期：2026-10-15（#177；ADR-0011 的「锁版记录」，做法照 ADR-0009）
- 时间（UTC）: 2026-10-14T17:59:01Z
- 钉定提交: `4b7813f5c466b692543b0274f024f3a010fd8a33`（分支 `world/0.3`）。本页在其后的提交里写，没有改任何钉定文件
- profile：`urn:tkos:world` 修订 0.3.0，结构版本 `tkos.world-profile/0.3`，显示名 `World 0.3 business world model 2026-10-15`，`canonical_hash` `cdf2e8cee4c5b2b9a762f4cd54fd48e760a8be5ccaa64b40ac05729203ae7e7d`
- 登记：`tkos.world-registry` 0.3.0，`status: frozen`
- 迁移：`0041_world_v03.sql` 冻结，之后不可重写
- 验收：验证门 2026-10-15 在钉定提交的干净检出上跑完，已跑的各项全部通过。0.3 独立矩阵钉在 `4b7813f`，新建库与同库回归两次运行都写出 `world_v03_accepted: true`。离线包升级、A1 完整 runner、A2、A3 没有跑，见最后一节

## 钉定哈希

钉定链：`world_v03_profile.py` 的 `CONTRACT_SHA256` 与 `REGISTRY_SHA256` → `docs/contracts/world-profile-0.3.json`（两个哈希与 `canonical_hash`）→ 随包的登记副本（与登记逐字节相同）→ 0041 绑定门的 0.3 分支 → `scripts/render_world_v03_tables.py --check`（契约里由登记生成的表与登记一致）。

| 文件 | SHA256 |
|---|---|
| `docs/contracts/tkos-world-0.3.md` | `31aaec838722aa8f3c04bc0a523238bc171d33ccfe26db4d85915569876e8ead` |
| `docs/contracts/world-registry-0.3.json` | `259ab7e25892635ffcf96ca2352ae742bb960a3043f8a36604f367683a0fe638` |
| `docs/contracts/world-profile-0.3.json` | `e6e9af92beae3e813c569a9d7cf94b5f39900e4f4cbbe0c4bbfed65f3f814660` |
| `docs/runtime-world-support-0.3.json` | `7847409ba450d8317dc9a792a9c009e4393ae481c94082851c3ce6ea8826bdbb` |
| `src/memory_service_app/migrations/0041_world_v03.sql` | `489c7ea8377d59f08a2a0eb4ccacb84ba0074f94a6c49a74650d9145e9ce1803` |
| `src/memory_service_runtime/governed/resources/world-registry-0.3.json` | `259ab7e25892635ffcf96ca2352ae742bb960a3043f8a36604f367683a0fe638` |
| `src/memory_service_runtime/governed/world_v03_profile.py` | `53091a578129a4891d4e26091ada1e02007e04ec18a259349ce2675f5593e11b` |

## 0.3 的决定

契约第 19.2 节全文为准（决 0.3-1 至 0.3-9）。其中决 0.3-9 是实现中补定的，随锁版交用户确认，**用户 2026-10-15 已确认**（合入 main 之前），契约不用改。锁版前实现中定下的其余细节（各票评论有依据）：

| 事项 | 落法 | 依据 |
|-|-|-|
| 判断人在 Task 之上的治理点由谁记 | 判断人是 Task 之上任一级的责任人（Mission DRI、RU DRI、CEO）时由 Mission DRI 记，其余由 Task DRI 记（决 0.3-9）。用户 2026-10-15 确认 | #171；契约第 9.2、10.5 节 |
| 一轮的写回 | 候选带了的块整块取「开轮时所钉修订合并候选」，没带的取写回时的当前值。一轮中对 Task 全景的直接修订，若候选也带了 Task 全景，写回时被盖掉；候选里还在、一轮中被删掉的组件，确认接受时 409。按契约字面做 | #170；契约第 12 节 |
| 基线与 Task 计划确认版的差异 | `changes` 只列组件（块自己的文字、引用、链接不列），比较前去掉属性里值为空的键；治理点的修订守卫只比 `judge` | #170、#171；契约第 15.1 节、第 1.4 节 |
| Agent 修订 DRI 维护块 | 票 #170 正文写「Agent 修订要在声明里要求 Mission DRI 人工验收」，契约（决 0.3-3）是 Agent 不能直接改，照契约 | #170 |
| 升级前成立、没有 Task 全景的 Mission | 可以在开轮的候选里补上 Task 全景（守卫 `task_panorama_present` 也看候选），已实测 | #169 推断、#170 实测 |
| 升级命令的输出 | `objects`、`states`、`open_rounds`、`formation_candidates`、`not_rebound`、装了什么与 `control_event_id`；`--dry-run` 另给每个对象的 `mapping`；第二次运行 `WORLD_ALREADY_UPGRADED`（决 0.3-7 落稿） | #174 |
| 带过去的一轮怎么计 | 按读侧的 `business.round` 计：Strategy 在草稿、已达成判断时指定本轮开的一轮也算。#176 的验收查出干跑漏计，2ec45d1 修好 | #174、#176；契约第 1.1、1.4、10.1 节 |
| 重放按回执的契约版本判权 | 激活策略的内容可以写明 `contract_version`；重放只取写给回执那个版本或没写版本的最新一版。代记的 0.2 回执，委托在升级后被 0.3 撤销的，重放报 `FORBIDDEN` | #174、35df8f4；ADR-0011 决定 4 |
| 结构化字段的名字与取值 | 见契约第 4 节与登记（日期 `YYYY-MM-DD`、组件 id、一组组件 id 三种新取值）；日期先后不校验 | #172 |
| 代记建对象 | 委托要覆盖新对象要放的域（请求的 `domain_id`），被代记的人本人要有在那里建这类对象的权限；代记的建对象、修订不带写入声明 | #173 |
| MCP 与命令行选版本 | `TKOS_WORLD_CONTRACT_VERSION=auto` 用列对象第一项绑定的版本，只认 0.2、0.3，认不出就拒，不猜；写死的版本不探测 | #175 |

## 划出去的事

以下不在本次锁版里，锁版也不等它们：

- **world-02 各 scope 的升级与切换时间**：契约第 1.6 节、#177 正文——切换前备份、给天枢接口变化清单、同事装上支持 0.3 的 skill 与 MCP，切换时间与天枢、协调员对齐，由用户另批。world-02 在那之前照跑 0.2（v0.6.x）。
- **发版**：用户 2026-10-15 定合入后发 v0.7.0，见 `docs/releases/v0.7.0.md`。
- **给天枢的接口变化清单**（#164）：锁版后经协调员交，外发前请用户过目。
- **部署工具认 0.3**（#178）：`add_domains.py`、`provision.py` 生成带版本的 0.3 激活策略，按 0.3 新建 scope 的供给（契约第 1.1 节「供给脚本动工时加」），`smoke.py`、`examples.py` 按 scope 的版本走；给天枢的实测示例随它出。
- **离线包升级验收**（v0.6.3 → 本版，0.2 锁版时做过）：锁版时没做，发版时做了，见 `docs/releases/v0.7.0-offline-acceptance.md`。

## 验证数字

2026-10-15 在本机跑完。源码是钉定提交 `4b7813f5c466b692543b0274f024f3a010fd8a33`，检出在集成工作树，工作区干净：开跑前 `git status` 为空，0.3 跑器开跑前与跑完后都核过工作区与该提交一致。两次 0.3 报告的 `frozen_files` 与上面七个哈希逐个相同（读回核对过）。所有库都在隔离验收栈（`tkos-ontology-runtime-acceptance`，PostgreSQL 127.0.0.1:55212、MinIO 55213）上新建，没有连 54350/54351 的 Clark 联动栈。原始报告在本机 `artifacts/runtime-acceptance/world-v03-gate-1015/` 下，不入库。

| 项 | 库 | 总数 | 通过 | 失败 | 跳过 | 说明 |
|-|-|-|-|-|-|-|
| a. 无库全量（`pytest tests -q -m "not db"`） | 无 | 5797 | 5797 | 0 | 0 | 另有 288 条 db 用例按标记不选（见 b） |
| b. `-m db`，应用角色（`-m "db and not owner"`） | `tkos_a1_method_4c4f1e783cb049f7` | 125 | 125 | 0 | 0 | 经 `infra.py run`，新建库（method_v05 create＋upgrade 到 0041） |
| b. `-m db`，迁移所有者（`-m owner`） | 同上 | 163 | 163 | 0 | 0 | 经 `infra.py run --migration`；14 项旧叙述兼容测试经 `TKOS_LEGACY_ACCEPTANCE_DATABASE` 指到这个库，一起跑了；125＋163 正好是 a 里不选的 288 条 |
| b′. 重建后的主验收库，两轮 | `tkos_runtime_acceptance` | 125＋163 | 全过 | 0 | 0 | 主库删建后 `infra.py up` 迁移到 0041（35 个迁移）、按发布规则授权；在主检出上跑，旧叙述兼容测试用默认库名 |
| c. 0.3 独立矩阵（新库，`--commit 4b7813f`） | `tkos_a1_method_ca793be8fe12475f` | 511 | 511 | 0 | 0 | 17 个场景全跑完；矩阵 517 格：覆盖 515、不适用 2、未覆盖 0；`world_v03_accepted: true` |
| d. 同库回归：0.2 独立矩阵（锁版副本 `d4a43d4`，开发运行） | `tkos_a1_method_60fbcc6f9a7f4f2d` | 985 | 985 | 0 | 0 | 449 格：覆盖 444、不适用 5；没钉提交，`world_v02_accepted` 按设计为 false。`d4a43d4` 是 main 上 0040 之前最后一个提交，`world_v02*`、0.2 登记与两版验收目录同 main |
| d. 同库回归：同一个库升级到本分支后的 0.3 矩阵（`--commit 4b7813f`） | 同上 | 511 | 511 | 0 | 0 | 升级前用锁版源码读回 211 个对象；升级只应用 0040、0041，重复为空；开跑前已有 6 个 scope、1,257 条 0.1/0.2 事件，行指纹不变，211 个对象的取对象与取事件读回逐个相同；517 格覆盖 515；`world_v03_accepted: true` |
| f. method_v05 独立矩阵 | `tkos_a1_method_e1e02cd90abe4b9d` | 27 | 27 | 0 | 0 | `runtime_method_v05_api_accepted: true` |
| f. A1 独立矩阵（不访问数据库的三项） | 无 | 35＋34＋12 | 全过 | 0 | 完整 runner 未跑 | 旧源序列化 golden 35/35、验收器自检 34/34、CLI 适配自检 12/12 |
| g. 0.2 钉定的七个文件 | 无 | 7 | 7 | 0 | 0 | 与 `docs/world-v02-freeze-checkpoint.md` 表里的 SHA256 逐个相同；`world_v02*` 与 0.2 登记相对 main 的 diff 为空，迁移目录只多 0041 |

**主验收库已重建。** 隔离栈的共享库 `tkos_runtime_acceptance` 原先记着 #172 时的 0041。按用户 10/14 的授权，只删建了这一个库（删前没有连接，里面是各次测试留下的合成 scope），没有动容器、数据卷与别的库。之后 `infra.py up` 重新供给角色、迁移到锁版的 0041、授权，`infra.py migrate` 在主检出上恢复可用。

**没有跑的。**
- 离线包升级（v0.6.3 → 本版）：0.2 锁版时做过。这次留到发版时做，因为要构建镜像、复用本地核过哈希的第三方 wheel。
- A1 完整 runner、A2、A3：原因同 0.2 锁版检查点（读代码判断，未实跑）。建库工具写死 54350，依赖 9/10 那一轮的旧输入，表清单也已过时。
- 0.1 独立矩阵：要 world_v01 的建库工具（基线 0029 的库），method_v05 建的库跑不了。同库回归里的 0.1，只有 0.2 验收留下的那一个 0.1 scope。
- `method_independent`：固定在 2026-09-11 那次运行，照它的 README 跳过。

**没有验证的边界。** 以上都只在本机隔离验收栈上跑，没有在 world-02、world-lab 或生产上跑。合入 main、发版、各 scope 的升级与切换都还没做。0.3 矩阵的「未验证」见它的 README：升级中途失败的回滚只有库测试做过故障注入；升级期间请求排队、等太久返回 503 没有驱动；并发写、API 进程重启、判权与提交之间权限失效没有驱动；同事机器上客户端与 skill 的升级、Codex 桌面版定时任务、Windows 没有驱动。
