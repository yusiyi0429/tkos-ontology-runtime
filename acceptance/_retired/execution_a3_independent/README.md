> 退役于 2026-11-11（#245）。最后可复跑的提交：0682e08（#135 合并时，源码与 0f3be03 相同；2026-10-10 最后一次有记录的完整通过，见下文）。10/27 起到 #361 合并前，main 上 `acceptance/runtime/sql_oracle.py` 认不出 0044 的登录表，这套矩阵拍快照就退出。
# A3 执行责任交接独立验收

状态：A3 完整本地矩阵已通过；旧协议／A2 兼容回归及总体验收结论见 [A3 验收报告](../../docs/runtime-a3-acceptance-report.md)。未发布、未部署。

规范来自契约包 A §1、§5 和独立验收契约 A3-01–14。`frozen-oracle.json` 在实现前固定 14 类、55 项必验检查和来源 hash；生产模块不得作为 oracle。Kimi Code 完成初始模型、事件评估和部分模块；额度耗尽后，经用户明确授权由 Codex 接手实现、审查及真实 HTTP／SQL 验证。独立矩阵在实现前冻结，未降低预期；客户端仅修正既有回执包装和返回字段名称。

首版仅支持实验 Profile 下正常交接：DRI／IC／验收者三位不同自然人，固定持续有效验收任命；Plan 必需且只表达 How。旧 v0.2 与 A2 的当前能力和历史必须保持。

全部业务状态由授权 HTTP 创建；SQL 仅受控初始化 synthetic 主体／策略、迁移、读取判定与明确的负向授权夹具。新库由 `acceptance/isolated_db/database.py` 在隔离验收栈上新建（`world_a1_method_*`），不改原演示数据库、容器或 Clark。来源凭据及测试密钥仅存本机忽略的私有目录。

不包含替岗、临时代理、验收人变更、暂停／恢复、Profile 迁移、正式调整、外部业务派发、Clark 页面或部署。阶段通过与旧交付回归、A2 回归分别报告，不把缺失或未执行检查计作通过。

## 运行入口

建库统一用 `acceptance/isolated_db/database.py`：只接受隔离验收栈（`python3 acceptance/runtime/infra.py up`），`create` 从接受基线迁移到 0020，`upgrade` 再应用当前源码 0020 之后的全部迁移，应用角色权限取自发布规则（`deploy/offline-release/db_admin.py`）。原先 `database.py` 的建库入口把端口写死为 54350（现为 Clark 联动栈）、从 A2 源码只迁移到 0019，已删除；`socket_sql` 与 `grants` 等各验收共用的件现在和建库入口放在同一个模块（`acceptance/isolated_db/database.py`）。开跑时 `storage.catalog` 以应用角色核对 A3 新表存在，且每张 governed 表的应用角色权限与发布规则一致。不得将本矩阵指向演示或生产库。入口自身不会迁移、启动容器或伪造成功业务记录。

```sh
STAMP=$(date +%Y%m%d-%H%M%S)
.venv/bin/python -m acceptance.isolated_db.database create \
  --env-file .runtime-acceptance/env.json \
  --private .runtime-acceptance/a3-db-$STAMP \
  --output artifacts/runtime-acceptance/a3-db-$STAMP
.venv/bin/python -m acceptance.isolated_db.database upgrade \
  --env-file .runtime-acceptance/a3-db-$STAMP/env.json \
  --source src \
  --output artifacts/runtime-acceptance/a3-db-$STAMP-upgrade
```

```sh
RUN=$(date +%Y%m%d-%H%M%S)
.venv/bin/python -B -m acceptance.execution_a3_independent.run \
  --env-file .runtime-acceptance/a3-db-$STAMP/env.json \
  --source src \
  --private .runtime-acceptance/a3-run-$RUN \
  --output artifacts/runtime-acceptance/a3-run-$RUN
```

调试可追加 `--scenario chain` 等单场景选项；部分通过不构成 A3 通过。每次使用新的输出目录，保留失败证据。完整矩阵包含双 API 并发、真实 PostgreSQL 锁等待、最终写入栅栏处自然到期、首条业务写后失败、原始 S3 字节与版本核对以及进程重启。`read_authority_rechecks` 等额外质量门禁也必须通过。

2026-10-10 按上述流程在 `0f3be03` 的源码上新建库重跑完整矩阵：14/14 类、55/55 项、19 个场景完成、8 项门禁通过，`a3_local_matrix_accepted: true`。

`history.py capture/verify` 保存并核对升级前真实 A2 激活；旧 v0.2 交付另用既有 `composition_a2_independent.legacy` 捕获与回归。两者属于 2026-09-11 那次从 0019 升级到 0020 的验收，要在升级前的库上捕获；method_v05 建的库已越过 0020，它们不在 HEAD 重跑范围内。

P01/P02 均为合成机制验收：P01 两个客户具有完整双事件，第三个不完整；P02 使用新目标、新周期与三个新客户。一个同 scope 的历史 MF 通过真实 legacy HTTP 创建并观察其状态保留，并不声称 A3 已实现 MF 的正式反馈关联或关闭流程。

## A2 兼容回归

`python -m acceptance.execution_a3_independent.compatibility` 使用同样的 env/source/private/output 参数，运行原 A2 全部业务矩阵。仅把 A3 的表加入必须存在的表清单、两个 A3 state 表加入必须可 UPDATE 的清单（逐表权限仍按发布规则核对）；A2 的用例、结果、并发与权限断言保持原样，仍须全部通过。
