# 凭证签发、使用观测与交付（#196）

部署包含迁移 `0042_credential_usage.sql` 的服务端后，控制面 `list-credentials` 显示每枚凭证的
`last_used_at`、`last_used_client`、`issued_to`、`purpose`，不返回凭证或摘要。
API/Worker 仍用应用角色，签发、轮换与吊销仍用迁移所有者；本次不扩大任何权限。

## 签发与轮换

新签发时填写接收方角色／接入维护方和用途，不把个人姓名写进这两项。例如在 spec 或追加清单的主体上加：

```json
{
  "type": "agent",
  "display_name": "合成读取主体",
  "roles": {"eo": ["AGENT"]},
  "read_only": true,
  "issued_to": "E&O 读取产品维护方",
  "purpose": "业务上下文只读接入"
}
```

`provision-and-install.sh`、`add-principals.sh` 将两项保留在 `ids.json`，传给控制面，并显示在签发结果中。
也可以在原有 `issue-credential` 命令上加 `--issued-to "E&O 读取产品维护方" --purpose "业务上下文只读接入"`。
两项与 `credential_issued` 在同一事务中记录；轮换沿用原来的两项，并写入 `credential_rotated`。
凭证仍只写进新的 0600 文件。旧命令、旧清单可继续使用，未声明的值为 null，不推断或补写历史接收方。

## 使用与闲置检查

```bash
tkos-governed-control list-credentials --scope-id "$SCOPE"
tkos-governed-control list-credentials --scope-id "$SCOPE" --unused-for-days 7
tkos-world whoami
```

- `--unused-for-days N`（正整数）包含未观测到使用的凭证，以及最后一次采样在 N 天前的凭证。
  可同时用 `--principal-id` 筛主体；列表保留访问级别、到期与吊销状态，便于识别完整权限的闲置凭证。
- null 表示这版服务端尚未观测到使用；迁移前没有历史采样，不能据此断言旧凭证从未使用。
- 完整认证（有效凭证、活跃主体、生效指派）成功后才采样；业务动作被拒或回滚也算用过。
  记录在业务事务结束后的独立短事务中完成，不提交业务中的任何部分，也不取得 scope 栅栏。
- 按凭证在数据库中限频，每分钟至多落库一次；锁超时或连接失败只记不含凭证的诊断日志，下次认证再试。
  `last_used_at` 是最近一次成功落库的采样时刻，`last_used_client` 是同一次采样的 User-Agent。
- `whoami.credential` 返回本次请求结束前已存的上一份采样；首次读回可为 null，本次请求结束后列表可见新采样。
- CLI、MCP、门命令和更新命令自报工具名／包版本；其他 HTTP 接入方应发送能识别自身的 User-Agent。
  服务端只保留可打印内容并截到 256 字。它是接入方自报的诊断信息，不是身份或本人确认的证明。

吊销前先查看使用采样、接收方、用途与到期状态，核对仍在使用的接入方；采样不能替代零调用取证。

## 交付读回

1. 接入方通过安全渠道取得凭证，在自己的客户端配置好；凭证不进聊天、日志或交付清单。
2. 接入方运行 `tkos-world whoami`（或调用 `GET /v1/whoami`），核对主体、scope、访问级别与到期时间。
3. 接入方回报主体名、访问级别和自检时间；协调员在交付账里记下凭证标识、接收方角色、用途和这次读回结果。
4. 尚无接入方读回的，只算已签发；收到并核对读回后才算已交付。维护方代跑不能替代接入方的自检。
