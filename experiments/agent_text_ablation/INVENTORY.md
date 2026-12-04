# 开发侧文字盘点与逐条分类

基于 `8fe3660`。三类：**复述**（代码、类型、配置或 CI 里已经写着，读代码就知道）、**可机检**（能写成测试或 lint；「已守」是原来就有机器拦，「新守」是本 PR 加的检查）、**判断**（检查抓不到）。「去向」一列是最小根指令（`variants/C-CLAUDE.md`）里留没留；最后删不删按登记的剪枝规则，结果见 `REPORT.md`。

## 字节数

| 文件 | 字节 | 怎么进上下文 |
| --- | --- | --- |
| `CLAUDE.md` | 19728 | Claude Code 每次自动加载 |
| `AGENTS.md` | 4649 | Codex 自动加载；Claude Code 只在 `CLAUDE.md` 指过去时打开 |
| `CONTEXT.md` | 16135 | 按需打开 |
| `docs/product-standards.md` | 11683 | 按需打开 |
| `docs/agents/domain.md`、`issue-tracker.md`、`triage-labels.md` | 2033、3731、1045 | 具名技能调用时读 |
| `.claude/skills/verify-authority-fence/SKILL.md` | 25779 | 描述常驻系统提示，正文调用时读 |
| `.claude/skills/verify-capture-queue/SKILL.md` | 21267 | 同上 |
| 合计 | 106050 | |
| `variants/C-CLAUDE.md`（最小根指令） | 见 `wc -c` | 自动加载 |

## `CLAUDE.md`

| 段落 / 说法 | 类别 | 依据或替代 | 最小根指令 |
| --- | --- | --- | --- |
| 贡献约定见 `AGENTS.md`；中文为主 | 判断 | — | 留「中文为主」 |
| 常用命令（uv sync、uvicorn、worker、migrate、control、build、pytest、lint-imports、ruff、infra.py 两轮） | 复述 | `pyproject.toml` 的 scripts、`.github/workflows/ci.yml`、`acceptance/runtime/README.md` | 改成两个指针 |
| `infra.py run` 只注入应用角色，`--migration` 切 owner；角色分离不是可选项 | 复述 + 已守 | `acceptance/runtime/README.md`；角色分离由 `infra.py`、`db_admin.py` 授权与迁移 0018 守 | 指针 |
| `governed/` 分层、版本模块不互引、`exhaustive`、例外在 pyproject | 已守 | `lint-imports`（CI） | 删 |
| 例外只减不加 | 新守 | `test_import_linter_exceptions_only_shrink` | 删 |
| 路由层只放 `routes`/`*_routes`，借用的模型挪到 `*_models` | 已守 | `tests/test_governed_layers.py`（失败信息里写了怎么挪） | 删 |
| `strict_types.py`、`list_query.py` 放什么、world 模型从哪取 | 复述 + 已守 | 两个模块的文档串；版本互引由 `lint-imports` 拦 | 删 |
| 进程与 HTTP 边界（各 router、挂载条件、narrative、adapter） | 复述 | `memory_service_app/main.py` | 删 |
| `src/memory_service/` 是旧核心；conftest 经治理写路径播种 | 复述 | 代码与 conftest 文档串 | 删 |
| 治理动作生命周期 1–4 步（authenticate、protocol 门顺序、authorize_domain、乐观并发与 outbox） | 复述 | `db.py`、`service.py`、`protocol.py` | 删 |
| 不得中途 commit | 新守 | `test_governed_code_commits_only_where_a_transaction_ends` | 删 |
| 不得切换连接、不把 `AuthContext` 留到下一个事务 | 判断 | 检查抓不到；`db.py` 顶部有原文 | 留 |
| 改权限是数据库策略里的控制面操作，不是改 Python | 判断 | — | 留 |
| 两种 503（`SERVICE_BUSY` 与 `EVIDENCE_UNAVAILABLE`）怎么分 | 复述 | `errors.py` 的 `RETRY`、`db._pool_saturated`、ADR-0020 | 删 |
| `SUPPORTED_PROTOCOL_CONTRACTS` / `READ_ONLY_…` / `RETIRED_…` 的内容与关系 | 复述 + 已守 | `protocol.py` 常量；控制面登记扩大不了由代码拒 | 删 |
| 协议 → 模型 / 服务 / 读取模块对照表 | 复述 | 文件名本身 | 删 |
| `world_v01_*` 只读，不加写路径 | 新守 | `test_world_v01_modules_stay_read_only` | 删 |
| 新增动作要同时改的几处 | 复述 | 现有动作的写法 | 删 |
| 协议模型严格（`extra="forbid"`、`Strict*`、`allow_inf_nan=False`） | 新守 | `test_protocol_models_reject_unknown_fields_and_non_finite_numbers` | 删 |
| 旧协议语义原样保留，不为新协议统一 | 判断 | — | 留 |
| 迁移 0018 的 GUC、控制面开关、对象插入要绑定、不可变表触发器、RLS | 复述 + 已守 | 迁移 SQL 本身在库里拦 | 删 |
| `canon.py` 的规范化细节 | 复述 | `canon.py` | 删 |
| 证据进 S3、存储不可用答 503 不降级 | 复述 | `evidence.py` | 删 |
| 队列、Worker、白名单 handler、效果派发重新校验 | 复述 | `repository.py`、`worker.py`、`handlers.py`、`effects.py` | 删 |
| 授权在提交时、执行在之后，不假设权限没变 | 判断 | — | 留 |
| 迁移 append-only、按文件名排序、新增要更新 `test_migrations.py` 清单、编号取下一个、前缀不唯一 | 已守 | `migrate.py` 记 sha256 并拒改动过的已应用文件、拒重复编号与排在已应用之前的新文件（`test_migrations.py` 535、544 行）；清单断言本身；合并门核迁移跟上 `main` | 删 |
| 治理内核以外的目录说明、world-capture 下线日期、旧 `skills/` 删除 | 复述 | 目录本身、`docs/world-capture-rollback.md` | 删 |
| pytest 不能代替独立验收；各验收目录分工 | 判断 + 复述 | 分工复述各目录 README；「不能代替」是判断 | 留判断 |
| 新建隔离库统一用 `acceptance/isolated_db/database.py` | 复述 | 该目录 README | 删 |
| CI 冒烟何时跑、跑什么 | 复述 | `acceptance-smoke.yml` | 删 |
| 冒烟红了先分清代码坏了还是验收没跟上 | 判断 | — | 留 |
| TLA+ 模型何时跑、模型过了只说明自洽 | 复述 | `authority-fence.yml` 头部注释 | 删 |
| 已执行 / 跳过 / 未验证部署边界分开写；合并 ≠ 部署 | 判断 | — | 留 |
| 测试用随机 scope，禁止 `local/local-org` | 新守 | `test_no_production_scope_in_tests.py` | 删字面量那半句 |
| 业务记录经治理路径播种 | 判断 | 测试本身也直插 `runtime_tasks` 这类非治理表，规则只对 `gov_*` 成立，写不成可靠的 lint | 留 |
| 不重写已应用迁移；包名、模块名、CLI 名兼容；ADR-0031 改名例外 | 已守 + 复述 | `migrate.py` 的 sha256；`test_no_old_prefix.py`；ADR-0031 | 删 |
| 不打印或提交凭据、`.runtime-acceptance/`、验收产物 | 已守 + 判断 | `.gitignore` 已忽略；「不打印」属本人全局约定 | 删 |
| 按对象查事件走 `world_event_subjects.mentions`，不用 jsonb 运算符 | 已守 | `tests/test_world_event_by_object_access.py` | 删 |
| 结构核心接管的 scope 只能经 `world_structure.commit` 写、不要自己设 GUC | 已守 + 新守 | 迁移 0063 触发器拒写（55000）；`test_only_the_structure_core_names_the_structure_change_guc` | 删 |
| `artifacts/` 等是本地产物 | 已守 | `.gitignore` | 删 |
| PR：哪些不用问、看护、automerge 两道门、核验记录、工作树、清理 | 判断 + 已守 | 两道门由 `scripts/automerge_gate.py` 判，没过会在 PR 上留言；「谁能不问就做」「核验要独立只读子代理」「工作树归属」是判断 | 压缩后留判断部分 |
| Agent skills：票在 GitHub Issues、五个标签、`CONTEXT.md` 与 ADR、产品标准 | 指针 | 指向 `docs/agents/*` 等 | 只在 B 组留领域指针 |

## `AGENTS.md`

| 段落 | 类别 | 备注 |
| --- | --- | --- |
| 目录结构 | 复述 | 目录本身 |
| 构建与测试命令 | 复述 | 同 `CLAUDE.md` 常用命令 |
| 风格：四空格、类型标注、命名 | 复述 | 周边代码；仓库没有格式化器，CI 只有最小 ruff 规则 |
| 迁移命名、不改已应用迁移 | 已守 | `migrate.py` |
| 测试：随机 scope、经治理路径播种、协议改动跑独立验收 | 新守 + 判断 | 同 `CLAUDE.md` |
| 测试要覆盖权限、版本冲突、幂等与恢复 | 判断 | 没进最小根指令，属 A 组独有文字，按 R1 删 |
| 提交与 PR：Conventional Commit、automerge 两道门 | 复述 + 已守 | `git log`、`automerge_gate.py` |
| 改动聚焦、保留工作区里无关的改动；PR 写业务行为、契约或迁移变化、验证结果与局限，链接 issue | 判断 | 同上，按 R1 删 |
| 安全：不打印凭据、角色分离、保留协议语义 | 判断 + 已守 | 同 `CLAUDE.md` |

整份是 `CLAUDE.md` 的英文缩写版，Codex 用。

## `CONTEXT.md`

术语表（通用、world.method、world 三段，约 60 条）。每条定义一个领域词并指明避免的同义词，属**判断**（用词约定），检查抓不到；其中引用到的常量名、表名属复述，但和定义写在同一句里，拆不开。README、契约、ADR 都链到它，不只是给代理看的。

## `docs/product-standards.md`

P1–P9、X1、X2 各一段，每段是「怎么判断一张票或一个方案合格」，属**判断**。人和代理都用。

## `docs/agents/*`

- `domain.md`：告诉具名技能先读 `CONTEXT.md` 与 ADR、用术语表的词、冲突要明说。指针 + 判断。
- `issue-tracker.md`：`gh` 命令用法与 wayfinder 约定。复述（`gh` 的用法）+ 技能配置。
- `triage-labels.md`：五个标签的对照表。技能配置。

三份都只在 `/triage`、`/wayfinder`、`/domain-modeling` 一类技能调用时读，编码任务不碰。

## `.claude/skills/verify-authority-fence/SKILL.md`

| 段落 | 类别 | 备注 |
| --- | --- | --- |
| 描述（常驻系统提示）：什么时候用 | 判断 | 改到哪些路径要用 |
| 核的是什么（五条规则与步骤表） | 判断 + 复述 | 规则说明是读模型的钥匙；步骤表复述 `.tla` |
| 1. 先看改动碰没碰覆盖的代码 | 已守 + 判断 | CI 按 `covered-paths.txt` 触发并列出改到的文件；三处一致由 `tests/test_authority_fence_ci.py` 守。搜新增改权限路径的 `rg` 和「每处都要先锁 scope 行」是判断 |
| 2. 跑 | 复述 | `check.py` 用法 |
| 3. 分清真 bug 和模型错 | 判断 | |
| 4. 有意改了行为时让模型跟上 | 判断 | |
| 范围与假设、已知缺口 | 判断 | 模型不覆盖什么 |
| 覆盖清单与同步提交 | 复述 + 已守 | 清单复述 `covered-paths.txt`；同步点是人工记录 |

## `.claude/skills/verify-capture-queue/SKILL.md`

结构同上，覆盖 World Capture 后台轮的队列与退避；CI 由 `capture-queue.yml` 按路径触发。本次任务不碰它覆盖的路径，测不到。
