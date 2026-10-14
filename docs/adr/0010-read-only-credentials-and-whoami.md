---
status: accepted
date: 2026-10-14
---

# 只读凭证在凭证层判定，写入口在幂等重放之前拒绝；whoami 只是防配错的护栏

#159 的决定（2026-10-14）要求两件事。一是只读的使用方（拆解产品、天枢的读身份）不能写。二是 Agent 能自己发现配错了凭证，比如配成了人的凭证。

授权现在只有「主体 × 分区 × 角色」一层，凭证本身没有范围：一枚凭证就代表这个主体的全部权限。

**决定一：凭证加访问级别。**
- 凭证加一列访问级别（迁移 0040）：`full` 是已有的全部凭证，`read` 是只读凭证。
- 鉴权时把级别带进 `AuthContext`。
- 每个写入口在判权与幂等重放之前调用 `db.require_write` 拒绝只读凭证，返回 403 `READ_ONLY_CREDENTIAL`，和「角色不够」的 `FORBIDDEN` 分开。
- 拒绝的写入口：`POST /v1/actions`（含重放）、`/v1/actions/prepare`、`/v1/evidence-assets`（两段事务都查）、`/v1/workspace-scenes/events`。
- 放行：所有 GET，以及语义是读、只顺带落一行记录的 POST，包括取上下文、`/v1/context-packs`、研究上下文包、来源上下文和叙述兼容。
- `tests/test_read_only_credential.py` 按 OpenAPI 列出全部非 GET 操作，新加的写入口不归类就失败。
- 控制面：`issue-credential --read-only` 签只读凭证，轮换沿用旧凭证的级别，列表显示级别。
- 角色、激活策略和各协议的生效规则都不变。

**决定二：加 `GET /v1/whoami`，MCP 启动时自检。**
- `GET /v1/whoami` 返回主体、本凭证的级别与到期时间、scope，以及当前生效的角色指派（分区、角色、到期时间），不返回凭证或它的摘要。
- 它不在 `/v1/world` 下，也不属于 0.2 契约的五读。
- `tkos-world-mcp` 启动时调它：
  - 人的凭证拒绝启动；
  - 只读凭证只暴露读工具；
  - 凭证无效、主体没有生效指派、HTTP 面连不上、答非所问，都拒绝启动；
  - 服务端没有这个路由（404，早于本版）照常启动，只在 stderr 提示。
- `tkos-world whoami` 打印同样的内容。

## Considered Options

- **只读角色**：被否。登记里有 6 个动作的授权方式是 `scope`，只看 scope 内有没有生效指派（`world_record_event`、`world_own_issue`、`world_dispose_issue`、`world_return_issue`、`world_grant_delegation`、`world_revoke_delegation`），加角色挡不住。角色也是按主体给的，管不到一枚具体的凭证。
- **只在路由层拦**：被否。重放（`service._replay`）按 scope、主体和幂等键取回执，不看是哪枚凭证。同一主体用完整凭证提交过的命令，只读凭证带同一个键重放就能拿回历史回执。所以判定放在 `execute_action` 里重放之前，证据上传的两段事务同理。
- **数据库层（行级安全按凭证级别）**：被否。运行时角色要写的表很多，每张都得加按事务声明的策略。0018 的 GUC 护栏已经说明，这一层拦的是陈旧二进制，不是任意 SQL。
- **复用 `/v1/identity`**：被否。它属于 Workspace 场景 API（供 Clark 用），返回模型是那套接口的契约，也不含凭证的级别与到期时间。#161 写的「没有任何路由返回调用者是谁」只核了 `routes.py`，漏了它。这里更正。

## Consequences

- 只读凭证仍要主体在某个分区有生效指派才能读，读的范围照旧是整个 scope（契约第 20 节的单元级读隔离不在本次）。
- 一枚凭证的级别签发后就不变，要换级别就签新的、吊销旧的。world-02 的身份清单可写 `"read_only": true`，`provision-and-install.sh`、`add-principals.sh` 据此加 `--read-only`；没写的命令和以前一样，旧版控制面也认。
- MCP 的启动行为变了：以前 HTTP 面连不上也能启动，到调用时才报错；现在启动时就退出（退出码 2），MCP 客户端会显示它没起来。
- 这是防配置错误的护栏，不是安全边界：拿人的凭证直接调 HTTP 面照样能写。whoami 返回的是 Agent 主体本身（例如「某人的 Codex」），不是背后的人，替代不了 #131 的「先问名字」。
- 发版：一个补丁版，10/29 之后再发、再换 world-02 的镜像。之后另找时间，把拆解产品和天枢的读身份换成只读凭证，主机操作每一步等用户点头。
