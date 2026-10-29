# 可选本机组件：安装与认证最小提案（供 #284/#285 决定）

**状态：建议，尚未获准保存个人令牌或实际安装。** #283 库已独立交付。本页建议批准“用户级受管组件 + 该组件独立 OAuth 凭证 + 本设备 OS 密钥存储”，复用现有人主体和现有业务权限；不读取/复用 Codex、Claude、Grok 的 secret，不新增后台服务主体，不把保存过的业务批准带到后台。

## 已核实的可复用边界

当前 `oauth_routes.WorldProvider`、迁移 `0044_login_accounts.sql:329` 及 `tests/test_login_accounts.py` 已有授权码 + S256 PKCE、public client、loopback 回调先例。每次本人登录签出一枚**独立的 90 天 access token**，不替换其他客户端；没有 refresh token，OAuth `/revoke` 尚未开放，吊销由现有控制面完成。（2026-10-29 起已变：回环 IP 跳转地址放宽端口、同一人经同一 client 再登录时服务端吊销该 client 的旧凭证、`/revoke` 已开放，见 `packages/world-capture-host/README.md`“登录与凭据”。）客户端用途可用 `client_name=world-local-capture/<device_id>` 标入 `issued_to`；当前数据库 label 仍是 `remote-mcp`，不能声称已经新增了后台专用权限类型。

建议组件自己打开系统浏览器登录 world，注册本设备独立 client_id，以 `http://127.0.0.1:<临时端口>/oauth/callback` 接回一次性 code，校验 state、原 redirect_uri、PKCE 和 issuer/resource，交换后调用 `/v1/whoami` 固定本人、公司、access_level 与 expires_at；登录取消就不启用。回调只在授权期间监听本机地址，完成后关闭。此原生客户端方式符合 [RFC 8252](https://www.rfc-editor.org/rfc/rfc8252.html)；现有本地测试先例不代替两平台真实回调验收。

## 具体保存目标

以下 `I=SHA256(规范化 issuer)`、`C=SHA256(client_id)`，S/P 为已读回的 scope/principal UUID，D 为本设备公开 UUID；不使用邮箱、密码、个人聊天或其他客户端的令牌。

| 平台 | 建议的 OS target 与内容 | 条件 |
| --- | --- | --- |
| macOS | `kSecClassGenericPassword`，`kSecAttrService=com.example.world.capture.oauth.v1`，`kSecAttrAccount=I:S:P:C:D`；value 仅此组件 access token；`kSecUseDataProtectionKeychain=true`、`kSecAttrSynchronizable=false`、`kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly` | 由签名组件自己的私有访问组读写。重启后首次用户解锁前不可用；选择该等级以支持解锁后的后台读取，不迁移到新设备。[Apple 可访问性](https://developer.apple.com/documentation/security/ksecattraccessibleafterfirstunlockthisdeviceonly)、[Data Protection Keychain](https://developer.apple.com/documentation/security/ksecusedataprotectionkeychain) |
| Windows | `CredWriteW/CredReadW/CredDeleteW`，`Type=CRED_TYPE_GENERIC`，`TargetName=example-org/WorldCapture/OAuth/v1/I/S/P/C/D`，`Persist=CRED_PERSIST_LOCAL_MACHINE`；CredentialBlob 仅此 token | 保留于同一 Windows 用户、本机后续登录；不是给全机用户共享，也不设置 Enterprise 漫游。[Microsoft CREDENTIALW](https://learn.microsoft.com/en-us/windows/win32/api/wincred/ns-wincred-credentialw)、[CredWriteW](https://learn.microsoft.com/en-us/windows/win32/api/wincred/nf-wincred-credwritew) |

保存与读取须经一个小的原生 OS 存储边界，令牌只在签名宿主的进程内用于同一 world HTTPS origin；不经命令行参数、stdout、日志、聊天、manifest 或普通配置文件。签名/entitlement 与 Windows 用户边界都要实测；OS 存储不等于能抵御本机同用户恶意代码。非秘密元数据（client_id、过期、选择、设备、计划与覆盖）放用户私有状态目录；#283 不接收 token，也不向 Agent/提炼回调返回 token。

## 最小安装与停止行为

组件包含受管 Node 运行环境和固定版本的 #283 库，按已签名/核哈希的版本更新；用户通过产品入口选择来源位置、真实历史范围并启用，安装成功、来源接通与自动采集分别显示。

- macOS 13+：签名 app 内以 `SMAppService.agent(plistName: "com.example.world.capture.plist")` 注册**本用户 LaunchAgent**。`requiresApproval`、用户关闭后台项或密钥不可取时显示未运行/缺口。Apple 的 [SMAppService](https://developer.apple.com/documentation/servicemanagement/smappservice)、[requiresApproval](https://developer.apple.com/documentation/servicemanagement/smappservice/status-swift.enum/requiresapproval) 允许区分已登记与实际可运行，不能把登记当运行成功。
- Windows：签名宿主 + 本用户任务 `ExampleOrg-WorldCapture-<SID摘要>`，`TASK_LOGON_INTERACTIVE_TOKEN`、`TASK_RUNLEVEL_LUA`；随用户登录运行，关闭 Agent 不影响。按 [Microsoft 用户任务上下文](https://learn.microsoft.com/en-us/windows/win32/taskschd/security-contexts-for-running-tasks) 使用当前用户，不保存 Windows 密码、不注册 SYSTEM 服务。用户注销、电脑关机时不承诺获取新本机内容；重新登录按原进度恢复。
- 到期或 401：立即暂停新读取/传递，保留原计划及覆盖缺口，请本人重新登录；不伪造自动刷新，不循环重放旧凭证。网络/授权服务未知也暂停，不能依赖陈旧授权继续取新内容。
- 403、角色收窄、source selection 撤回/换版：停止相应来源新读取和未执行传递，禁止借其他人/客户端凭据继续。已提交历史按原回执读回；恢复后先核当前绑定及原选择，再处理原准确条目。
- 用户停用/卸载：先停止任务与新获取，再删除**该精确 target** 的本地秘密。现有 OAuth 没有自助 revoke，删除本地秘密不等于服务端吊销；需在界面明确管理员单独吊销该组件凭证的路径，不宣称已收回全部服务端凭证。（实现已改为删除前先经 `/revoke` 吊销本机这一枚；吊销未确认时界面如实说明并给出管理员吊销路径。）

## 与仅在 Agent 在线时转发的差别

| 能力 | 本组件独立 OAuth + OS 保存 | 无独立凭据，仅 Agent 在线转发 |
| --- | --- | --- |
| Agent 全部关闭、用户仍登录且联网 | 可按当前授权继续发现、读取、提交已提炼增量、核验回执 | 不能独立核实当前 world 权限或提交，需暂停该阶段 |
| 关机/注销/来源不可读 | 明确覆盖截止，重新可用后恢复 | 同样不能获取新本机材料 |
| 已上送内容 | world 服务按现有条件继续处理 | 相同 |
| 理解任意新增聊天 | 凭证本身不提供推理能力；没有已获准提炼能力时输出具体 pending/覆盖缺口 | 可由在线 Agent 本地提炼 |

此方案不默许增加模型 API Key、调用其他 Agent 的私有认证或上传原始聊天；背景语义处理若还需新模型/费用/来源授权，应另行提出，不能把“有后台凭证”当成完整理解能力。

## 代码/测试与待批准范围

建议新宿主包单独拥有安装生命周期、原生 OAuth/OS store 与持久原计划；#283 保持文件适配和严格增量 API，#282 负责合法业务落地，#286 负责调度/覆盖。先测试 PKCE/state/回调攻击、独立客户端不替换、scope/person/设备隔离、精确 target 更新删除、密钥锁定/重启/到期/吊销、接收丢响应、权限撤销窗口、关闭全部 Agent 后真实源增量、日志/包/进度无 secret；两平台安装、签名升级与卸载必须真实验收。

**需要用户决定的新增范围**：是否允许该用户级组件按上述 exact target 保存本人独立 OAuth access token，并在用户仍登录、来源及角色授权有效时独立运行。当前只提出可审方案，没有实现这些 OS 调用、注册后台任务、保存个人凭据或进行真实部署；工程 PR 授权不替代此决定。
