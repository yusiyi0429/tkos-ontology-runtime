# 旧客户端遇到 503 SERVICE_BUSY（需求 A6、产品标准 X1）

已装在成员电脑上的客户端不会因为服务端把「忙」从 `EVIDENCE_UNAVAILABLE` 里分出来而坏掉。这里不靠读代码推断，直接拿旧版本的客户端对着真 API 造出的过载去跑。

## 验的是什么

| 旧客户端 | 来源 | 怎么用 |
| --- | --- | --- |
| 本机 MCP（`tkos-world-mcp`）及其依赖的 `tkos_world_cli` | tag `v0.10.0` 的 `src/tkos_world_mcp`、`src/tkos_world_cli` | 经 stdio 拉起，按旧代码走启动自检，再在过载里读一次、写一次 |
| World Capture 宿主的连接模块 `connection.mjs` | 提交 `a75a0a4`（宿主 0.1.0，首版）与 `82de9ac`（0.1.3） | 过载里问一次 `whoami`，看它归成什么错 |

同一套过载先打基线服务端（合并本改动之前的源码，从 git 检出到临时目录），再打当前源码的服务端，比较两边：

- MCP：读与写都报错（`is_error`），基线答 `EVIDENCE_UNAVAILABLE`，当前答 `SERVICE_BUSY`，`retry_after_seconds` 分别是等锁上限（0.5 秒进位成 1）和等池上限（2 秒）；过载过去后同一次读恢复成正常的 `NOT_FOUND`。
- 宿主：基线与当前都归为 `connection_unavailable`。
- 线上形状：同一个 `GET /v1/whoami` 直接打真 uvicorn，基线是 503、没有 `Retry-After` 头、`EVIDENCE_UNAVAILABLE`；当前是 503、`Retry-After` 头与 `retry_after_seconds` 相同、`SERVICE_BUSY`。

过载在服务端进程里用小上限造出来，不是长时间负载：`lock` 是 scope 栅栏被占住、请求等锁超时；`pool` 是连接池只有一个连接、被一个在等栅栏的请求占着。占栅栏用的是真正的治理事务（`db.transaction`）。

## 怎么跑

播种要迁移所有者，服务端和占锁必须是应用角色，所以分两步，都在 `infra.py` 起的隔离验收栈上：

```bash
python3 acceptance/runtime/infra.py run --migration -- .venv/bin/python acceptance/service_busy/old_clients.py seed --state STATE.json
python3 acceptance/runtime/infra.py run -- .venv/bin/python acceptance/service_busy/old_clients.py check --state STATE.json
```

`STATE.json` 存合成 scope 的凭证：放在 0700 的目录里，用完删除，不要入库。`--baseline-ref`、`--mcp-ref`、`--host-ref` 可换别的提交或 tag。比较全部符合退出 0，否则打印 `MISMATCH` 并退出 1。

## 没验的

- 旧客户端里由模型读技能文字办事的部分（插件和 `skills/` 里的说明）：只核对过它们的历史里从没出现过 `EVIDENCE_UNAVAILABLE`，没有拿旧技能跑过模型。
- 旧的 `tkos-world` 命令行：看了代码，它只按 HTTP 状态打印，没有按错误码分支；没有对着过载跑。
- 仓库外的客户端（Nexus、Clark、天枢）。
