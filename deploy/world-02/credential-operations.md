# 凭证签发、邀请码领取与使用观测（#196、#232）

部署包含迁移 `0042_credential_usage.sql` 的服务端后，控制面 `list-credentials` 显示每枚凭证的
`last_used_at`、`last_used_client`、`issued_to`、`purpose`，不返回凭证或摘要。
API/Worker 仍用应用角色，签发、轮换与吊销仍用迁移所有者；控制面表仍不授应用角色写权限。

## 本人凭证的邀请与领取

部署迁移 `0043_credential_invites.sql` 后须执行发布流程的 grants/verify。
API 仍用应用角色；它仅新增执行 `gov_claim_credential(text,text,text)` 的权限，不能直接写邀请码、限流表或控制事件。
该数据库入口以迁移所有者权限在一个事务内校验、消费邀请码、替换凭证并审计；固定 search_path，撤销 PUBLIC 执行。
这遵循 [PostgreSQL SECURITY DEFINER 指南](https://www.postgresql.org/docs/current/sql-createfunction.html#SQL-CREATEFUNCTION-SECURITY)。

```bash
tkos-governed-control issue-invite --scope-id "$SCOPE" --principal-id "$PERSON" \
  --label personal --no-expiry --issued-to "接入维护方" --purpose "本人业务世界接入" \
  --invite-file /private/person.invite --reason "按本人要求接入"

tkos-governed-control rotate-credential --scope-id "$SCOPE" --credential-id "$CREDENTIAL" \
  --no-expiry --invite --invite-file /private/reissue.invite --reason "按本人要求重发"
```

- 只为已有活跃 HUMAN 发码；32 随机字节，库中只存 SHA-256，默认 24 小时有效，原文只写新的 0600 文件。
  输出与 `credential_invite_issued` 事件仅含标识、绑定信息及到期时间。同人重发使旧未领取码失效，已有凭证不变。
- scope、本人、访问级别、label、接收方、用途和新凭证有效期在发码时绑定；`--read-only` 可限制为只读。
  重发沿用被替换凭证的级别、label 和接收方／用途，新凭证有效期仍须显式给出，一律写 `--no-expiry`（ADR-0028）。
- 加人和首次供给脚本可带 `--invite`：HUMAN 写 `<键>.invite`，服务 Agent 仍走原来的凭证签发。
  已存在的同名非空输出文件跳过；码过期要重发到新的私有文件，不覆盖原文件。
- 接入方安装带 `claim` 的 wheel 后运行 `tkos-world claim --api <HTTPS 地址>`，隐藏输入邀请码；不需要 Bearer。
  自动化可用 `--invite-file <0600 文件>`，不支持把原码写进参数。默认原子保存到 `~/.tkos-world/agent.token` 并自检 whoami。
  #231 的统一安装入口可在装好 wheel 后调用同一命令；OIDC 登记不在此流程中。
- 匿名 `POST /v1/credentials/claim` 只接受 `{"invite_code":"…"}`，不接受调用方指定权限或主体。
  有效时返回一次新凭证（`Cache-Control: no-store`）；用过、过期、不存在或已无当前角色均返回同样的 410。
  同一数据库串行保护并发领取，只能成功一次；领取前仍检查 HUMAN 活跃及角色在当前有效期内。
- 成功时替换这个 scope 下同人旧凭证，默认宽限 5 分钟，`--grace-minutes 0` 立即吊销。
  宽限不会延长旧凭证原有到期时间；其他人和服务 Agent 的凭证不变。
  原子写入 `credential_claimed`；任何步骤失败都不消费码、不吊销旧凭证、不留下新凭证。
- 数据库对请求来源散列计数，每分钟最多 10 次格式正确的领取请求；超出返回 429、`Retry-After: 60`。
  多进程和连接共享额度，不存原 IP。来源取 ASGI 的 client；应用不直接信任调用方的 X-Forwarded-For。
  反向代理应按部署规范只信任实际代理，否则会把多个用户算成一个来源。外接版由 `.env` 的 `RUNTIME_FORWARDED_ALLOW_IPS`
  指定信任的代理（compose 映射成 uvicorn 读的 `FORWARDED_ALLOW_IPS`）：宿主机 nginx 经发布端口进来时容器看到的是 compose
  网络的网关，生产填网关地址；只信最右一个不受信的地址，调用方自己塞的 X-Forwarded-For 不采信。
- 凭证丢失响应后无法重取。请先查邀请标识对应的审计，再为本人重发新码；不在聊天、日志或交付清单中补贴凭证。
  领取命令保存成功但 whoami 失败时会保留文件；替换失败会保留 0600 临时文件并报告恢复位置。
  接入方完成自检后，维护方另外完成通知与交付登记，本功能不自动发消息。

## 远程 MCP 的登录账号（ADR-0017，迁移 0044）

部署迁移 `0044_login_accounts.sql` 后须执行发布流程的 grants/verify：应用角色只多了 9 个登录入口函数的执行权限，读不到、写不了账号、授权码、OAuth 客户端几张表。迁移 `0056_oauth_device_clients.sql` 再加 1 个（令牌自助吊销 `gov_oauth_revoke`），`0057_oauth_consent.sql` 再加 3 个（非回环跳转的确认：`gov_oauth_consent_prepare`、`gov_oauth_consent_allow`、`gov_oauth_consent_deny`，#311），部署后同样要跑 grants/verify。
只有 env 里设了 `TKOS_WORLD_PUBLIC_URL` 时，API 才挂登录页（`/oauth/login`、`/oauth/login/scope`、`/oauth/login/consent`、`/oauth/setup`、`/oauth/password`）与 `/authorize`、`/token`、`/register`、`/revoke`。

```bash
tkos-governed-control issue-invite --scope-id "$SCOPE" --principal-id "$PERSON" \
  --label personal --no-expiry --email "<本人登录邮箱>" \
  --invite-file /private/person.invite --reason "远程 MCP 接入：设密码"

tkos-governed-control unlock-account --scope-id "$SCOPE" --email "<邮箱>" --reason "本人确认是自己输错"
tkos-governed-control disable-account --scope-id "$SCOPE" --email "<邮箱>" --reason "离职"
```

- 带 `--email` 的码是**设密码用的**：本人在登录页凭它给这个邮箱设密码，同时把这个人连到这个邮箱的账号上（已有账号就连上新的 scope，并把密码换成这次设的）。码一次有效、24 小时过期；用过的码不能再经 `tkos-world claim` 领凭证。没用来设密码之前，它照样能被 `claim` 领取（会替换旧凭证，同上节）。
- 忘记密码：再签一个带同一邮箱的码，本人凭它重设。重设只换密码，已签的凭证不动；怀疑泄露时另用 `revoke-credential`。
- world 不发信，邮箱只当登录名；码照旧由管理员私下转交。只给人主体发；天枢等服务主体照旧用 `issue-credential`。
- 登录签出的凭证 label 为 `remote-mcp`、`issued_to` 是客户端名，迁移 0068 起不过期（ADR-0028；之前签的带 90 天到期，见下文「改到期」），用 `list-credentials` 能看到；收回用 `revoke-credential`。迁移 0056 起：同一人经同一 OAuth client 再登录时，这个 client 先前签给他的凭证自动吊销（审计 `credential_login_issued` 记 `replaced_credential_ids`）；持有者也可经 OAuth `/revoke` 吊销自己那一枚（审计 `credential_revoked`，actor `login-oauth`）。别的客户端与控制面签的凭证不受影响。
- 连续输错 10 次锁 15 分钟，`unlock-account` 立即解锁；`disable-account` 后登录不进任何 scope，已签的凭证另行吊销。
- 登录与设密码按来源每分钟 10 次；API 在反向代理后面时来源多半都是代理，等于全站每分钟 10 次。

## 用飞书登录（ADR-0023，迁移 0065）

部署迁移 `0065_feishu_login.sql` 后跑 grants/verify：应用角色多 3 个入口函数（`gov_login_feishu_start`、`gov_login_feishu_open`、`gov_login_feishu`），读不到两张新表 `gov_login_feishu_links`、`gov_login_feishu_states`。env 里 `FEISHU_APP_ID`、`FEISHU_TENANT_KEY`、`FEISHU_APP_SECRET_FILE` 三项都填了，登录页才出「用飞书登录」（`/oauth/feishu/start`、`/oauth/feishu/callback`）；空着照旧只有邮箱密码。App Secret 放 `./secrets/feishu-app-secret`（属主 10001:0、权限 440），不进 `.env`。飞书应用的重定向 URL 填 `https://world.example.com/oauth/feishu/callback`，权限开读企业邮箱那一项。

```bash
tkos-governed-control add-login-account --scope-id "$SCOPE" --principal-id "$PERSON" \
  --email "<本人 @example.com 企业邮箱>" --reason "飞书登录：新人"

tkos-governed-control link-feishu --scope-id "$SCOPE" --email "<登录邮箱>" \
  --tenant-key "<公司 tenant_key>" --union-id "<登录页显示的 union_id>" --reason "企业邮箱对不上，手工绑"
tkos-governed-control unlink-feishu --scope-id "$SCOPE" --email "<登录邮箱>" --reason "换人"
```

- `add-login-account` 建没有密码的账号（邮箱已有账号就沿用），同时连上这个人，不签码、不签凭证。这个人或这个账号在本 scope 已连着别的，命令拒绝；要换连接仍用带 `--email` 的 `issue-invite`。
- 第一次用飞书登录时，飞书给的企业邮箱（只认 `@example.com`，不认飞书资料里的「邮箱」）等于账号邮箱就自动绑上，审计 `login_feishu_linked`，actor `login-feishu`。绑上以后只认飞书身份。
- 对不上的人，登录页显示「你的飞书账号还没连上 world」和他的 `union_id`，用 `link-feishu` 绑。已绑的账号或已用过的飞书身份再绑会被拒，先 `unlink-feishu`。
- 没有密码的账号用任何密码都登不进、改不了密码；凭带 `--email` 的码照旧能给它设上密码（兜底）。密码锁定不挡飞书登录，`disable-account` 两条路都挡。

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

## 改到期（ADR-0028）

world 的凭证一律不过期（本人 2026-11-23 定）。新签的写 `--no-expiry`；已有的带到期的，用 `set-credential-expiry` 原地改，不换令牌，持有方不用动：

```bash
tkos-governed-control list-credentials --scope-id "$SCOPE"
tkos-governed-control set-credential-expiry --scope-id "$SCOPE" \
  --credential-id "$CREDENTIAL_A" --credential-id "$CREDENTIAL_B" \
  --no-expiry --reason "ADR-0028：凭证一律不过期"
```

- 只改当前有效（没吊销、没过期）的凭证；`--credential-id` 可以给多次，一个事务里改。有一枚不存在、不在这个 scope、已吊销或已过期，就整批不改，报错里列出是哪几枚。已过期、已吊销的改不回来，另签新的。
- 也可以用 `--expires-in-days N`（N ≥ 1）改成 N 天后到期。
- 每枚记一条审计 `credential_expiry_set`，写改前、改后的 `expires_at` 和理由；输出同样列出每枚的改前改后。已经不过期的再改一次照样成功、照样记一条，重跑无害。
- 不推进 `auth_epoch`、不吊销任何凭证：改完这些凭证在提交时仍然有效，没有在途事务要等（理由见 ADR-0028 决定四）。要收回凭证照旧用 `revoke-credential`。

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

1. 人的接入方通过安全渠道取得一次性邀请码，在自己的终端领取；凭证不进聊天、日志或交付清单。服务 Agent 沿用受控交付。
2. 接入方运行 `tkos-world whoami`（或调用 `GET /v1/whoami`），核对主体、scope、访问级别与到期时间。
3. 接入方回报主体名、访问级别和自检时间；协调员在交付账里记下凭证标识、接收方角色、用途和这次读回结果。
4. 尚无接入方读回的，只算已签发；收到并核对读回后才算已交付。维护方代跑不能替代接入方的自检。

## 公司名（A27，迁移 0066）

登录页「选公司」和 `world_get_connection` 给人看的是 `gov_scopes.company_name`；没设时照旧显示 `tenant_id`。迁移 `0066_scope_company_name.sql` 只加这一列并改登录票据函数，应用角色的权限不变（grants/verify 照常跑）。设或改名走控制面，审计 `scope_company_name_set` 记改前改后；`tenant_id`、`company_id` 不变：

```bash
tkos-governed-control set-company-name --scope-id "$SCOPE" --company-name "<公司名>" --reason "登录页和核对身份显示公司名"
```

## 改 scope 的内部标识（A27）

`tenant_id` 可以原地改，`scope_id`、`company_id`、凭证、登录账号和历史记录都不动，成员不用重新登录。命令先核当前名等于 `--expect-tenant-id`，已是新名就不写；冒烟 scope 必须仍以 `-smoke` 结尾、别的 scope 不能改成以它结尾；新名不能已被任何 scope 用；这家公司还有没结束的运行任务（`runtime_tasks` 按 `(tenant_id, company_id)` 配对）或带效果任务的回执时拒绝。审计 `scope_tenant_renamed` 记改前改后。回退就是反着改一次。

两种 scope 不要改：一是 `tenant_id` 等于部署 `.env` 里 `MEMORY_TENANT` 的 scope（legacy 叙述与 `deploy/remote-production/db_admin.py` 的核对按它配，改了叙述答 403；world 生产的 `MEMORY_TENANT=example`，五个 scope 都不是它）；二是有过带效果任务回执的 legacy scope，回执不可变，命令会一直拒绝。任务按 scope 改名前的 `(tenant_id, company_id)` 入队，没结束的任务改名后配不上，命令会拒绝：先 `--dry-run` 看有没有挡着的。不要放在换版的 h1 到 h7 之间：换版套件比对 scope 指纹，会把改名记成窗口内的变化。

```bash
tkos-governed-control rename-tenant --scope-id "$SCOPE" --expect-tenant-id "<现在的名字>" --tenant-id "<新名字>" --reason "<为什么>" --dry-run
tkos-governed-control rename-tenant --scope-id "$SCOPE" --expect-tenant-id "<现在的名字>" --tenant-id "<新名字>" --reason "<为什么>"
```

加人、换角色、加域的工具（`add_principals.py`、`change_roles.py`、`add_domains.py`）只按 `ids.json` 的 `scope_id` 认库里的 scope，改名后不用同步 `ids.json`。规则分取数（`scripts/rule_scores/extract.sql`）按 `-v scope=<scope_id>` 取。
