---
status: accepted
date: 2026-11-04
---

# 报忙单独一个错误码 SERVICE_BUSY，带 Retry-After

ADR-0006 决定 2 让等锁超时、语句超时和连接池耗尽都沿用 `EVIDENCE_UNAVAILABLE`，理由是换新码会让按错误码分支的调用方失配。

11/03 的容量实测和产品研究员复核（需求 A6）指出这个共用码的代价：调用方分不清「服务忙，稍后重试」和「证据存储坏了」，也不知道该等多久。这次先查了谁真的按字符串分支，再动。

## 决定

1. **新增 `SERVICE_BUSY`，503。** 响应头带 `Retry-After`（整数秒），响应体 `error` 里带同样的 `retry_after_seconds`、`retryable: true` 和 `retry: {read, write}` 两句话（读：稍后原样重试；写：用原幂等键重放）。头、体、两句话都由 `governed/errors.py` 的 `RETRY` 登记生成，契约文档引用同一份文字，有测试守着不漂移。
2. **每种异常归哪边，按证据定：**

   | 情况 | 归 | 依据 |
   | --- | --- | --- |
   | `LockNotAvailable`（等锁超过 `lock_timeout`） | 忙 | `set_timeouts` 设的事务内上限；`src` 里没有 `NOWAIT`，别无来源 |
   | `QueryCanceled`（语句超过 `statement_timeout`） | 忙 | 同上；`acquire_fence` 把栅栏那条语句的 `statement_timeout` 也设成等锁上限，排队取栅栏可以以这两种之一结束 |
   | `PoolTimeout`，池已满额且这段等待里没有新增的连接失败 | 忙 | 所有连接都借出去了 |
   | `PoolTimeout`，其余情况 | 不可用 | 见下 |
   | 数据库地址缺失或不可用 | 不可用 | 不变 |
   | 证据存储的一切失败（`evidence.py`） | 不可用 | 不变 |
   | 其他 `OperationalError`（`PoolClosed` 等） | 不可用 | 不变 |

   `PoolTimeout` 不能直接算忙。psycopg_pool 连不上数据库时在后台重试、只记日志，借连接照样抛 `PoolTimeout`（对着不可达的地址实测，最大连接数 1 和 10 都是），而且 `PoolTimeout` 本身是 `OperationalError` 的子类，按异常类型分不出来。所以看池状态：借连接之前记下 `connections_errors`，超时时池已满额（`pool_size >= pool_max`）且计数没增，才是别的请求占着连接。池大小为 1 时，连不上也是「满额」，要靠连接失败计数才分得开，测试里两种大小都有。
3. **`Retry-After` 取刚超过的那个上限**：等锁和语句超时取 `GOVERNED_LOCK_TIMEOUT_MS`（默认 5000，即 5 秒），池耗尽取 `GOVERNED_POOL_TIMEOUT_SECONDS`（默认 10 秒），进位成整数、至少 1。请求已经等满这个上限还没轮到，说明前面的队伍至少这么长，更早再来只会重新排进同一个队。上限被关掉（`GOVERNED_LOCK_TIMEOUT_MS=0`）时用登记的默认 5。栅栏取到之后某条语句超过 `GOVERNED_STATEMENT_TIMEOUT_MS`（默认 30 秒）同样是 `QueryCanceled`，也给这个 5 秒：那是单个请求太慢而不是排队，从异常看不出来，重试未必成功，由调用方按重复收到的 `SERVICE_BUSY` 继续退避。这是下限提示，不保证到点就有空：容量实测里公司全局取材一页占锁 8 到 24 秒，所以调用方仍应在再次收到 `SERVICE_BUSY` 时按新给的秒数继续退避。
4. **`EVIDENCE_UNAVAILABLE` 的答复一字不变**（形状、状态、没有 `Retry-After`），已经装在成员电脑上的客户端看到的东西不变。

## 旧客户端（产品标准 X1）

ADR-0006 担心的「按错误码分支的调用方」，查下来仓库里发过的客户端没有一个这样做：

- 本机 MCP 和命令行：`git log -S"EVIDENCE_UNAVAILABLE"` 在 `src/tkos_world_mcp`、`src/tkos_world_cli`、`packages`、`plugins`、`skills` 里没有任何一次提交加过或删过这个字符串。MCP 只按 HTTP 状态判报错，响应体原样交给调用方。
- World Capture 宿主的连接模块：只认 401（重新登录）、403、422，其余非 2xx 一律是 `connection_unavailable`，每分钟自动重连。
- 仓库外的 Clark 代理按状态转发、原样保留 `error.code`；Nexus 的读取按状态拼自己的错误名，会后回流把响应体里的码原样记作诊断码、按状态归类（503 是可再对账的一类）。都不按 `EVIDENCE_UNAVAILABLE` 分支。这两条是读了本机的代码，没有对着服务端跑。

所以不做按客户端协商（客户端声明认识新码才给新码）。协商要给每个客户端加一个声明，还要维护两套答复，而查到的旧客户端并不需要它。实跑证据见 `acceptance/service_busy/`：旧版 MCP（`v0.10.0`）和旧版宿主连接模块（`a75a0a4`、`82de9ac`）对着同一套合成过载，基线服务端答 `EVIDENCE_UNAVAILABLE`、当前服务端答 `SERVICE_BUSY`，工具报错与宿主分类两边相同。

没有查到不等于不存在：天枢等仓库外、本地没有源码的客户端没有核对。回退办法是换回上一版镜像。

## 后果

- `governed_transaction` 运行记录的 `outcome` 在这三种情况下由 `EVIDENCE_UNAVAILABLE` 变成 `SERVICE_BUSY`。按旧值统计报忙次数的脚本要改；反过来，报忙次数现在直接数 `SERVICE_BUSY` 就行。
- 新旧 MCP 都把响应体原样交给调用方，所以即使技能说明还是旧的，Agent 也能从响应体里读到该等几秒、读写各自怎么重试。新版本机 MCP 另把用过的幂等键放进写入的 `SERVICE_BUSY` 答复，让「用原键重放」做得到。
- 登录页和凭证领取（`login_accounts.py`、`credential_invites.py`）借池超时仍答 `EVIDENCE_UNAVAILABLE`，没有分忙与不可用：它们不是 Agent 调用的接口。
- 这一项只让忙被说出来，不让请求更早失败。常规请求在超载时仍是先排队、最久等满池上限和锁上限；按公司限并发、快速报忙是另一件事。
