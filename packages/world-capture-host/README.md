# world 可选本机宿主：平台工程进展（#284 / #285）

首次设置在窗口里做完，不要求先去 Agent：

1. **连接 world**：浏览器登录（见“登录与凭据”）。
2. **从哪里采集**：列出 Codex、Claude Code 和 pi。Codex 读 `$CODEX_HOME`（默认 `~/.codex`）下的 `sessions` 和 `archived_sessions` 两个文件夹，两处的 `.jsonl` 和 Codex 压缩后的 `.jsonl.zst` 都读（Codex 把闲置的会话压缩，也把会话挪进 `archived_sessions`；只读 `sessions` 里未压缩的文件会漏掉大部分近期工作）；Claude Code 读 `$CLAUDE_CONFIG_DIR/projects`（默认 `~/.claude/projects`）；pi 读 `$PI_CODING_AGENT_SESSION_DIR`，没设时读 `$PI_CODING_AGENT_DIR/sessions`（默认 `~/.pi/agent/sessions`，两个变量开头的 `~` 按主目录算，与 pi 自己一致）。pi 没有后台自动整理，待提炼要本人在 pi 里调用 `/skill:world-source-extract`。确认前只用 `stat` 看这些默认文件夹在不在，不列目录、不读内容；Codex 一行下用文件夹名（不是本人的路径）写明读哪两个文件夹、读压缩文件；按钮旁的说明和确认原话是同一句，`archived_sessions` 现在还不存在时也照样写两个文件夹并注明它还没有，它出现后要重启或重试组件才会一起读。找不到或要用别处时点「其他位置…」，本人在那里自选的文件夹只读那一个（路径哪怕正好等于默认的 `sessions` 也一样），不顺带读归档，Grok 也在这里选，只有一个「Grok」：本人选 `updates.jsonl`、它旁边的文件或会话所在的文件夹都行，组件按文件名自己找 `updates.jsonl`（确认前只看名字、不读内容；文件夹找到第一个就停，最多看两万个条目）。只找到 `chat_history.jsonl` 时说明「这个文件没有逐条时间，不能采集」，不记住这个位置。已保存的设置若是 Grok 历史导出（`grok-history-jsonl/1`，库里的适配器保留），升级后停止采集、删掉本机待提炼和检查点，请本人重新选来源。打开对话框时显示点开头的目录，从主目录开始。首版一次一个来源。
3. **记到哪里、从哪天开始**：用本人凭证已有的读取（`GET /v1/world/objects?type=Task|Mission` 去掉该类型终态 `closed`、`cancelled` 的，再逐个读对象，留下本人是负责人的）列出本人负责、还没关闭的 Task 和 Mission，每项标出状态的中文名（例如「已成立」「已指派」「进行中」），默认全选，可以取消。一项都没有时写明原因和下一步（在 world 里成为负责人或请上级指派），并给「重新读取」；读取失败时也只在本人点「重新读取」后再读。本人勾选自己的工作日（不预选），组件把这份周历和系统时区交给 world 的 prepare，显示它算出的最近 7 个工作日起点，可改。写明送到哪个公司、公司成员可见。

点「确认并开始采集」就是本人对这项来源选择的明确同意：组件用自己的连接准备并提交来源选择，读取、转存两项依据都是 `own_material`，确认记为 `confirmation.mode=component_window`，world 记 `authorization_basis=reported_component_window`（不冒充对话里的确认），然后启用采集。world 还不支持窗口确认（返回 422）时，窗口提示请管理员升级 world，原设置不变。组件只按本人在这个窗口、这台电脑上为这种会话确认的选择采集：`status=active`、`confirmation.mode=component_window`、来源标识为 `local-capture-<会话种类>-<设备 id>`、locator 为 `local-capture:` 加这个标识（`host.mjs` 的 `ownSelection`）。在 Agent 里确认的选择不再沿用：它只覆盖 Agent 当时说要读的内容（例如一个 Codex 会话），选择记录里也没有格式或目录可核，拿它读整个会话目录就超出了同意。早先版本已把 Agent 的选择套到本机目录上的，升级后第一次刷新就停止采集、删掉这项设置在本机的待提炼和检查点、保留目录和会话种类，窗口回到第 3 步并说明原因，请本人重新确认从哪天起、记到哪些任务；world 里那项选择不撤销，它对原来那个会话仍然有效。修改来源时，只有会话种类不变才提供「沿用当前设置」。窗口换来源时，撤销本设备窗口先前建的那项选择。

**确认原话与升级。** 对 Codex，确认原话和按钮旁的说明是同一句话（窗口显示的是宿主按同样的文件夹生成的 `scope`），写明读哪几个文件夹、含压缩的 `.jsonl.zst` 文件，只写文件夹名，不写本人的路径：默认位置是「Codex 数据目录（`$CODEX_HOME`，默认 `~/.codex`）下的 sessions 和 archived_sessions 两个文件夹」，自选的是「你选的那个文件夹」；Claude Code 和 Grok 的原话不变。**读不读归档由 world 里记下的这句确认原话决定**（`host.mjs` 的 `namedAlso`）：原话写了 `archived_sessions`，而且位置是默认的 `sessions`，才一起读；原话没写、world 没有返回原话、或位置是别处，都只读第一个文件夹。0.1.4 及之前的确认原话是「读取本机 Codex 会话，从 … 起把必要进展送到 …」，当时窗口上只写了 `sessions`，本人没有同意读归档，所以这些设置升级后**只读 `sessions`**（同一文件夹里的 `.jsonl.zst` 照读，它就在当时确认的文件夹里），**不暂停、不删进度**。窗口在状态行下写一句：「现在只读 sessions 文件夹，不含 archived_sessions。要连 archived_sessions 里的会话一起读，请点「修改」，在第 3 步选「在这里重新选」并确认。」（只在 `archived_sessions` 已经存在时出现；`view().archive_hint`）。「沿用当前设置」不新增读取范围，不会让归档被读；在第 3 步重新确认后，新原话写了归档，之后才读它。判断用的是 world 里已有的原话，没有给本机 `settings.json` 加字段（加了键，回退到 0.1.4 时它的设置检查会拒绝启动）。归档会让可能被送出的历史条目增加，但仍受本人确认的起始日期、所选任务和送出前的提炼约束。Agent 里确认的旧设置照旧暂停，见上。

**回退到 0.1.4。** 新版本写的检查点里每个文件多了 `disk_bytes`、`logical`、`settled` 三项（见库 README），0.1.4 的库不认识，读到就抛 `Invalid metadata-only source progress.`（用 0.1.4 的库读新写的检查点实测）。结果是回退后采集停下，窗口显示「连接中断」一类的话（0.1.4 把不认识的错误都归为 `connection_unavailable`，这一条读自代码，没有起 0.1.4 的窗口验证）；检查点文件不被改写，所以**不会重置进度，也不会重送**，已在本机的待提炼队列也不受影响。回退不是支持的路径：升回新版本即可接着采；确要留在 0.1.4，需要另行决定怎么处理这份检查点（删掉它会让该选择从起始日期重读，已送出的条目靠 world 按原条目身份去重，这一句是推断，没有实测）。

**授权核对的频率。** 每个文件、每个读取块、每条未定论的条目都发一次 whoami 加 selection（两个请求，都排公司锁）会让一轮的请求数随会话文件夹的大小增长（核验员实测：30 个文件、每个 200 条，一轮 6061 次）。现在宿主把 world 的肯定答复当作 30 秒的租约（库的 `LEASE_MS`），每个阶段（读、送）最多每 30 秒核对一次；本人点「停止采集」是本地开关，采集主流程的每道门都看，不等租约。撤销后最晚 30 秒内不再有新的读取块、新的交给提炼的条目、新的送出批次开始；world 接收批次时另行拒绝已撤销的选择。Agent 经本机通道发来的每个请求，开头直接问 world（`authorizeNow`），撤销后下一个请求就是 403；同一个请求读原文途中的各道门由库的租约代答，本人点停止最多晚 30 秒才在这个请求里生效，但停止时组件会关掉通道的全部连接，原文出不去。文件变化也不再一件一轮：第一次文件事件后等 2 秒再开一轮，等待期间的事件并进这一轮（不是等事件停下来才开）；离上一轮结束至少 10 秒，上一轮用得更久就等它的两倍（库的 `SETTLE_MS`、`GAP_MS`）。在真实 `~/.codex` 上量过：30 天窗口、两个文件夹，冷启动一轮解压读约 8.5 GB、13 秒；仍有条目在等提炼的文件每轮都会整份重读（更早一次演练里 200 个这样的文件、一轮 10.8 秒），这是已知限制（见下），所以轮次间隔按用时放大。实测（合成会话）：一轮 3050 条、60 多批，向 world 的核对次数 4 次，与只有 1 条的一轮相同；关掉租约同样的一轮是 3134 次。

平时窗口只有一行状态：绿是正常，橙是要本人处理，灰是已停止；要本人处理时这一行换成原因和一个按钮（登录到期→重新连接；位置变了→重新选择；授权变了→说明去 Agent 核；待提炼等待超过 30 分钟且没有后台自动整理→复制提炼指令）。设置区五项：采集来源、记到的任务、开机时在后台运行、账号、停止采集。版本与更新、设备、凭证到期、来源标识、采集位置、测试 world 地址、吊销未确认的提示收在「详细信息」里。改「记到的任务」又不丢进度尚未提供（见窗口交接回执的第二个切片）。

**本次工程不是完整 #284/#285 验收。** 组件已按获准的“独立 OAuth + OS 安全存储”方案接通自己的登录（见“登录与凭据”）；默认开发构建的 `app/release.json` 未配置 world 地址，显示“尚未配置 world 地址”。内部试用构建由 `trial.config.cjs` 写入明确获准的 HTTPS world 地址。没有个人令牌文件、Agent secret 读取、后台注册、模型密钥或原始聊天上传。自动化测试只用 127.0.0.1 合成授权服务或隔离 Runtime 与测试专用存储名，以及合成提炼函数或扮演 Agent 的本机通道调用方，不能当作成员真实登录或真实 Agent 已完成提炼。

## 工程命令

开发维护方使用 Node 24 和 npm 12.0.2。库读 Codex 压缩会话要用 Node 的 zstd（`zlib.createZstdDecompress`，22.15.0 起才有），所以两个包的 `engines` 都是 `>=22.15.0`；`ci.yml` 里库回归和数据库集成用的 `node-version: '22'` 取 22 的最新版本，桌面与打包的 `world-capture-host.yml` 用 24，Electron 45.1.0 内置 Node 24.22.1（桌面测试在窗口自己的 Node 里解压一个归档里的 `.jsonl.zst` 会话，已实测可用）。

```sh
cd packages/world-capture-host
npm ci --no-audit --no-fund
npm run runtime
npm test
npm run test:desktop
npm run make
npm run test:packaged
npm run test:uninstall   # 仅一次性 Windows CI runner
npm run test:audit       # 仅开启 PowerShell 审计的 Windows CI runner
```

`runtime` 显式下载 lock 中 Electron 版本的官方运行时（Electron 45 不再使用 npm postinstall）。npm 的本项目 `allowScripts` 只允许固定版本的 Forge 原生打包依赖；没有更改全局 npm 安装策略。普通成员不运行上述命令，也不需要安装 Node、Python 或配置 PATH。

产物在仓库忽略目录 `artifacts/world-capture-host/`：

- Mac：`World Capture-darwin-<arch>/World Capture.app`，`make/zip/darwin/<arch>/*.zip`，`make/dmg/<arch>/*.dmg`。包带原生应用，DMG 用于图形安装。
- Windows：`World Capture-win32-<arch>/WorldCapture.exe`，ZIP，以及 Windows runner 上构建的 `make/squirrel.windows/<arch>/WorldCaptureSetup.exe`、完整 NuGet 更新包和 `RELEASES`。Squirrel 负责用户级安装、更新和卸载事件；Mac 生成 Windows ZIP 不证明 Windows 执行。

`.github/workflows/world-capture-host.yml` 分别在真实 Mac/Windows runner 上执行依赖安装、核心回归、原生 UI、打包、包内启动和临时安装启动。Windows CI 在一次性 runner 用户中执行真实 Setup；本机临时安装测试只在设置 `CAPTURE_ISOLATED_INSTALL=true` 时允许，复制到临时 Applications 后测试，不安装到本人 Applications。未运行的 CI 不记作已通过。

## 登录与凭据

**连接。** “连接 world”先探测本机安全存储是否真的可用（macOS 在单独的 `<service>.probe` 名下写、读、删一个随机值；Windows 只编译凭据桥，不写秘密），不可用就不发起 OAuth，避免签出无处保存的服务端凭证。随后读 `/.well-known/oauth-authorization-server`：`issuer` 去掉结尾斜杠后必须逐字等于配置的 world origin，授权/令牌/注册端点必须同源（吊销端点不同源就当作没有，令牌不发往别处），且声明支持 S256。本设备第一次连接时以 `client_name=world-local-capture/<设备 id>`、`token_endpoint_auth_method=none` 和无端口的 `redirect_uris=["http://127.0.0.1/oauth/callback"]` 动态注册**一个** public client，client_id 写进 `account.json`（非秘密，断开后仍保留），之后每次登录都复用它。每次登录只在 `127.0.0.1` 的临时端口监听，授权请求与令牌交换都用带该端口的 `http://127.0.0.1:<端口>/oauth/callback`（RFC 8252 §7.3）。打开浏览器前先不跟随地请求一次授权地址：world 只对认得的 client 与跳转地址转去登录页，答 400（client 被清理、或服务端不放宽回环端口）就重新注册一次再核，仍不接受则放弃本次登录、不打开浏览器；答其他状态（5xx、429 等）或连不上，按“连接中断”处理，不重新注册。随后用 `shell.openExternal` 打开授权页（主进程只放行配置的 world origin）。回调端口只接受 `Host: 127.0.0.1:<端口>` 的 `GET /oauth/callback`，state 按 SHA-256 摘要常量时间比较；Host、方法、路径或 state 不对的请求只拒绝该请求（不回显参数），不终止登录，避免本机其他进程或网页打断。登录完成、取消、5 分钟超时、浏览器打不开或校验失败时关闭端口并清掉计时器与取消监听；注册未原样保留 redirect_uri、issuer/端点不符、回跳 `iss` 不符都放弃本次登录；令牌端点的重定向不跟随。交换授权码时带原 redirect_uri、PKCE verifier 和 `resource=<world origin>`，再用 `/v1/whoami` 固定本人、scope、公司、access_level 与 expires_at。任何一步失败或取消都不保存、不启用；若失败发生在 world 已签出凭证之后（whoami 无法确认、存储写入失败、登录中被取消或断开），组件当场经 `/revoke` 吊销这一枚；world 确认（200）就不再提示，未确认时界面显示该次的 client_id 与签发时间，说明服务端吊销未确认、凭证到期前可能仍有效、可请管理员吊销。登录进行中点“断开”会取消并等待这次登录结束，再删除可能已写入的条目。

**以 Runtime 代码为准的地方。**

- Runtime 对回环 IP 字面量（`http://127.0.0.1`、`http://[::1]`）的登记跳转地址放宽端口（请求里的端口须为 1–65535 且无前导零，或不带端口），其余部分逐字一致（`oauth_routes.WorldClient` 与迁移 0056 的 `gov_oauth_redirect_ok`，`localhost` 不放宽）；令牌交换仍逐字核对授权时实际用的地址。所以是**本设备一个长期 client_id**。Runtime 不提供 RFC 7592 的 client 读取，组件用上面那次不跟随的授权请求判断 client 是否仍可用。
- 同一人经同一 client 再登录时，world 在签发新凭证的同一事务里吊销这个 client 先前签给他的凭证（行保留，`credential_login_issued` 审计记 `replaced_credential_ids`）；同一人的其他客户端（Codex、Claude 等）和控制面签的凭证不受影响。所以同一人在这台设备上，服务端只留一枚有效的组件凭证；换了登录的人时，旧人的那枚由组件自己经 `/revoke` 吊销（未确认时如实提示）。
- 授权回跳不带 `iss`（Runtime 未实现 RFC 9207）；防混淆依靠单一配置 issuer、元数据逐字核对和每次独立 state。若回跳带 `iss` 也会核对。
- 每次登录签出 90 天 access token；没有 refresh token。`/revoke`（RFC 7009，public client 用 `none` 认证，元数据如实写明，带 CORS）只吊销呈交的这一枚，且须是这个 client 领的，未知或已吊销的也答 200；组件只吊销本机持有的那一枚。`issued_to=world-local-capture/<设备 id>`，数据库 label 仍是 `remote-mcp`，没有新增权限类型或服务主体。

**保存位置。** 令牌只在主进程内存和下表的 OS 条目中；`I=SHA256(去结尾斜杠的 issuer)`、`C=SHA256(client_id)`，S/P 为 whoami 读回的 scope/principal，D 为设备公开 id。非秘密元数据（issuer、client_id、签发时间、scope/principal/设备、access_level、expires_at，失效后的状态码 `login_required`，以及服务端吊销未确认的凭证清单 `unrevoked`）写在组件私有目录的 `account.json`；没有登录时它只留 issuer、client_id、设备与 namespace（和 `unrevoked`），供下次登录复用 client。令牌不进命令行参数、stdout、日志、renderer IPC、`settings.json`、`account.json` 或进度文件；桌面测试逐文件扫描整个 Electron profile 与进程输出。

| 平台 | 实际实现 | 与提案 exact target 的差异 |
| --- | --- | --- |
| macOS | 固定版本 `@napi-rs/keyring@2.1.2`（N-API 预编译，无安装脚本；后端 `apple-native-keyring-store` 的 keychain store）在宿主进程内写 generic password：service `com.example.world.capture.oauth.v1`，account `I:S:P:C:D`，value 只有该 token。 | 写入的是用户的**文件型 login keychain**，不是 Data Protection Keychain：`kSecUseDataProtectionKeychain` 需要签名与 keychain-access-groups entitlement，本包尚无签名配置；该库也不暴露 `kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly`。因此**没有做到** ThisDeviceOnly 与私有访问组：条目随 login keychain 解锁可用，迁移/还原 login keychain 时可能随之迁移；文件型钥匙串不参与 iCloud 同步（等同 `kSecAttrSynchronizable=false`）。条目 ACL 信任创建它的宿主二进制；未签名包升级后读取可能弹出钥匙串授权。 |
| Windows | 系统自带 Windows PowerShell 5.1 内 `Add-Type` 的 P/Invoke 调用 `CredWriteW/CredReadW/CredDeleteW`：`CRED_TYPE_GENERIC`，`TargetName=example-org/WorldCapture/OAuth/v1/I/S/P/C/D`，`CRED_PERSIST_LOCAL_MACHINE`，CredentialBlob 只有 token；读取时核对 Type/Persist。 | 与提案一致。实现差异：没有选 `@napi-rs/keyring` 的 Windows 后端，因为它固定 `CRED_PERSIST_ENTERPRISE`（会漫游）且不能改；Windows 包也不带它的 win32 二进制（packager 的 `ignore` 不作用于被剪枝保留的模块目录，改由 forge `packageAfterPrune` 删除）。秘密只在编译出的 C# 类里经 `Console.In`/`Console.Out` 的行协议进出（子进程 stdin/匿名管道），PowerShell 只执行 `Add-Type` 和一次无返回值的方法调用，任何 cmdlet、管道与转录都不接触秘密，因此开启 Module Logging（4103）、Script Block Logging 或 Transcription 也不会记录令牌；Windows CI 的 `npm run test:audit` 在开启这三项后分别要求凭据桥进程的 4103（`Add-Type`）、4104 事件和转录文件都存在（排除扫描进程自身），再核对其中没有令牌；Windows job 末尾再扫一次，覆盖桌面、打包、安装、卸载各步骤里的凭据桥调用。命令行只有固定脚本；企业机器若把 PowerShell 限为 Constrained Language Mode，`Add-Type` 会失败，连接时显示“无法写入本机安全存储”，不保存、不启用，也不降级到文件。 |

OS 存储不能抵御本机同一用户下的恶意代码。打包后的程序只从自身 `release.json` 取 world 地址，忽略 `--world-origin`；该参数只在未打包的开发运行中生效且只接受 `http://127.0.0.1:<端口>`。打包/安装/卸载测试改为在一次性副本或测试安装里改写 `app.asar` 内的 `release.json`（`tests/release-override.mjs`），上传的构建产物不被改动。回环 world 一律使用测试存储名（`com.example.world.capture.oauth.test` / `example-org/WorldCaptureTest/OAuth/v1`）和单独的状态目录 `capture-test`，界面显示“测试 world：<地址>”，不会碰正式条目与正式状态。

**失效与暂停。** 到期（本地按 whoami 的 expires_at 定时或 whoami 明确已过期）或任一请求 401：立即暂停新读取/传递，把 `login_required` 状态写入 `account.json`，先尽力经 `/revoke` 吊销这一枚（服务端多半已拒绝它，吊销照样答 200；失败只记为未确认），再删除该 exact target 的本机秘密，保留原计划和覆盖缺口，界面显示“需重新登录”；只有删除确认成功才显示“已删除”，失败则提示用“断开并删除本机凭证”重试，重启后仍显示需重新登录并再试删除。whoami 返回本版本不认识的结构（例如新的 access_level）按“连接中断”处理，不删除秘密。不自动续期，也不再重放旧凭证（服务端恢复后仍需重新连接）。403、角色收窄、来源选择撤回：停止相应来源，保留登录。网络或授权服务不明：暂停为“连接中断”，保留登录，由本人重试。

**断开、停用与卸载。** “断开并删除本机凭证”先停止任务与新获取，再尽力经 `/revoke` 吊销本机持有的令牌（10 秒超时），然后删除该 exact target；`account.json` 只留注册的 client。重新连接成功、替换上一枚之前，也先这样吊销上一枚再删它的本机秘密。吊销失败（网络、world 不可用等）不阻止删除本机秘密，界面如实说明“服务端吊销未确认，凭证到期前可能仍有效，可请管理员吊销”，并列出 client_id 与签发时间；管理员用控制面 `tkos-governed-control list-credentials` 找到 `issued_to=world-local-capture/<设备 id>` 的凭证，再 `revoke-credential`。吊销确认后界面只说已在服务端吊销，不再提示找管理员。未确认的清单（只有 client_id、签发时间、scope 与 principal，没有令牌）写在 `account.json` 的 `unrevoked` 里，重启后照样显示；之后吊销得到确认（重启后重试本机仍留着的那枚，或同一人经同一 client 再登录、由 world 吊销旧的）才从清单移除。Windows 卸载时 Squirrel 以 `--squirrel-uninstall` 启动本程序，组件先按 `capture` 与 `capture-test` 中的 `account.json` 删除 exact target 与元数据再交给 Squirrel（尽力而为，失败不阻断卸载；卸载不联网，不调 `/revoke`）；Windows CI 的 `npm run test:uninstall` 在一次性 runner 上登录后执行 `Update.exe --uninstall`，核对测试名条目被删除；CI 未运行前不算通过。macOS 把 app 拖进废纸篓不会运行任何代码：卸载前应先在组件内断开；否则钥匙串条目（service `com.example.world.capture.oauth.v1`）会留在 login keychain，可在“钥匙串访问”中删除，服务端凭证仍需管理员吊销（或等这台设备上同一人用同一 client 再登录时由 world 吊销）。

**后台运行。** 窗口只是设置入口：关闭窗口只隐藏，采集继续；菜单栏（Windows 为任务栏通知区域）留一个入口，显示一行状态，可打开设置、停止采集、退出。本人点「确认并开始采集」或「开始采集」后，`settings.json` 记下 `capture_enabled`；之后重启、换版（含内部试用手动替换）、签名更新重启或开机，组件都先按原规则核对登录与来源授权再自动续采，窗口不弹出。只有本人点“停止采集”（窗口或菜单）、断开账号，或更换目录、来源选择才清除它；登录失效、授权变化、连接中断等暂停不清除，连接中断时每分钟重试一次，重新连接成功后自动续采。开机运行（`open_at_login`）默认开启，窗口里可关；只在打包后的正式地址构建上用 Electron `setLoginItemSettings` 登记（macOS 登录项；Windows 当前用户 Run 项，Squirrel 安装经 `Update.exe --processStart`），回环测试 world 和开发运行不登记。登录失效、来源授权或位置变化需要本人处理时，若窗口不在前台，组件发一次系统通知（同一问题不重复），点击打开设置，登录失效时直接开始重新连接；这是飞书提醒（#289）接通前的兜底。未签名构建在 macOS 上登记登录项与通知的系统提示、Windows 组织策略的影响需在真实电脑验收。

## 来源提炼

本人决定提炼走“原来源 Agent 在线提炼”，设计、威胁边界与做不到的地方见 [EXTRACTION.md](EXTRACTION.md)。要点：

- 宿主可直接启用。发现的变化如果还没有 Agent 结果，就记为本机“待提炼”：只存定位、条目 id/版本与来源格式，不存原文，也不发 `unknown` 占位去占用同一版本。运行回执如实报 `extraction_pending` 缺口，处理人是本人。
- 在线 Agent 按插件技能 `world-source-extract`，经组件私有目录里的密钥调用只监听 127.0.0.1 的本机通道。它只取自己格式的条目原文（宿主按定位重读），交回 `null` 或有限 SourceItem。
- 宿主用库已有的条目校验，加上对话照抄、本机路径和未来时点检查。同一版本只收一次，之后沿原 item_id/item_version 和原 source_ready_at，用宿主自己的连接送出并读回。Agent 不接触宿主令牌，宿主不读 Agent 凭据。
- macOS 上 Codex 和 Claude Code 的待提炼由插件的 hook 在后台自动整理（`formats` 表里带 `auto` 的格式，其余格式和 Windows 仍手动），做法与实测见 EXTRACTION.md 的“后台自动整理”。
- 采集运行时，绿色状态行一直带「已采到 N 条 · 待整理 X · 已送出 Y（含判为无需写入的）」，已采到 = 已送出 + 待整理 + 已交回待送出；已送出取本选择 checkpoint 里 `progress.entries` 的条目数。没有后台自动整理（关了、不支持、上一轮失败或 hook 没在运行）而最早一条等待超过 30 分钟时，状态行变橙，提示打开原 Agent 并可复制提炼指令。不显示原文。

## 生命周期、隐私与更新

当前获准先按[内部试用方案](../../docs/world-internal-trial.md)推进，不以付费证书为安装试用前置。维护方设置 `WORLD_CAPTURE_BUILD=internal`、`WORLD_CAPTURE_ORIGIN` 为获准 HTTPS world，再运行 `npm run make`，得到 Mac DMG/ZIP、Windows ZIP；用 `npm run test:trial-package` 核实际包内配置。应用显示内部试用和退出后替换方式，不使用原生自动更新 feed；退出先等待在途工作落盘。正式签名构建配置仍单独保留。

宿主独立于 Agent 进程；在组件进程运行（关闭窗口不算退出）、用户登录、本机来源可用且授权有效时运行。退出组件先停止监听和新读取，再等待在途请求落到原 checkpoint。注销/关机期间不获取新本机内容；重开或开机后重新核对同人同公司和原选择，复用同一来源进度及原请求，本人启用过的采集自动续采。每日 20:30 之后按来源已确认的时区做一次日终检查，不推定这一天有业务进展；无增量仅产生运行回执。历史补传范围仍由已确认的 Source 选择决定。

设置仅保存设备公开 id、所选位置、格式、来源选择 id 和本人勾选的工作日；登录元数据见上节；必要增量计划沿原 checkpoint 私有保存，待提炼队列只存定位元数据与 Agent 交回的有限结果；本机通道描述与密钥文件只在采集启用期间存在。POSIX 用户目录 0700、文件 0600；Windows 用系统 `whoami /user` 与 `icacls` 将组件目录的继承权限收敛到当前用户和 SYSTEM。它们不用于业务身份、凭证保存或权限扩大。UI 不显示原文、内部错误、日志或秘密；主进程的有限 IPC 不允许远程导航、任意路径读取或 shell 执行。

更新复用 Electron `autoUpdater` / Squirrel；来源状态目录不属于更新目标。启动时自动检查已配置的 feed；成员选择安装后，忙时先等在途请求及 checkpoint 完成，再自动重启安装，无需再点一次。检查/下载失败保持当前运行；安装失败后重新核对授权并恢复原已启用的采集。原生失败测试不是成功签名升级的证明。开发构建的 `app/release.json` 仍未配置 feed，明确显示未接通。

### 发布负责人配置

签名和发布由于斯一负责；成员无需配置这些项目。正式发布负责人在目标操作系统设置 `WORLD_CAPTURE_BUILD=release` 再运行 `npm run make`，通过安全环境配置提供以下非秘密引用：

- 两端：`WORLD_CAPTURE_ORIGIN` 为已批准的 world HTTPS origin；`WORLD_CAPTURE_UPDATE_FEED` 为该平台/架构的可信 HTTPS 更新 feed。两者均不接受凭据、query 或 fragment。
- Mac：`WORLD_MAC_SIGN_IDENTITY` 指向已安装的 Developer ID Application 身份，`WORLD_MAC_NOTARY_PROFILE` 指向已配置的 notarytool 钥匙串 profile。密钥及公证凭证留在钥匙串。
- Windows：`WORLD_WINDOWS_CERT_SHA1` 指定证书存储中的签名身份，`WORLD_WINDOWS_TIMESTAMP_URL` 指定该签名方案的 HTTPS 时间戳服务。私钥由 OS/硬件签名提供方保管；本配置不传证书密码。

配置缺失时构建直接失败，不降级成成员发布包。生产地址只写入构建暂存目录，不改源码中的开发配置。Forge 对应用和 Squirrel 安装器使用原生签名配置；Mac 打包同时公证。配置入口本身不导入证书、不签发身份、不上传或发布。

发布前须由负责人核对实际签名/公证、两平台原生 feed 格式及下载包绑定，再批准分发。更新渠道不能要求把 GitHub 或其他发布令牌装进成员客户端。真实验收需一对不同版本的签名构建：保留已登录账号、来源选择、checkpoint、待办/准确请求/回执；从旧版通过原生入口升级，独立核对新版本、原任务继续及无重复效果，并实测下载失败和忙时延后。目前无签名身份或正式 feed 的可用证据，不能将本轮工程回归记作升级成功。

## 自动化证据与剩余条件

Node 行为回归覆盖真实所选文件监听、撤销前停止提炼、无登录不读正文、无提炼器时进入待提炼且原文不入文件/回执/窗口状态、经真实回环通道的 Agent 交回与拒绝、同版本不可改写、Agent 关闭期间缺口累积、撤销后不送出、重启恢复队列不重复送出、原进度重开、来源变更不沿用旧覆盖、私有设置、更新失败和占用延后；登录部分用 127.0.0.1 合成授权服务覆盖 state/PKCE/redirect/issuer 不符、取消、超时、回调端口关闭、本设备 client 的复用与被清理后重新注册、不放宽回环端口的服务端、再登录后服务端只剩一枚有效凭证、断开/失效/替换/未保存时先吊销再删除、吊销失败时的如实提示、到期/401/403/连接不明、断开删除 exact target，并在 macOS/Windows 上对测试存储名实写、读、删 OS 条目（Windows 另核 Type/Persist）。桌面测试打开真实 Electron 窗口，走 renderer/preload/IPC 与真实 OS 存储，替换的只有系统目录选择结果和系统浏览器（改为直接请求授权地址）；另用真实原生更新器制造失败。`tests/test_world_capture_login_db.py` 让宿主在隔离 Runtime 的真实注册/授权/登录页/令牌端点上登录，核对 `issued_to`、再登录复用同一 client 且旧凭证被吊销、断开经真实 `/revoke` 吊销、其他客户端凭证不受影响，以及管理员吊销后暂停并删除本机秘密。`tests/test_world_capture_host_db.py` 通过真实 Source HTTP、隔离 app-role PostgreSQL 验证提交后进程退出、原计划重放、独立读回、无重复业务效果；另验证无提炼器时只报待提炼回执、撤销后停止，Agent 经本机通道交回后由宿主经真实 Source HTTP 送出、独立读回、重交被拒且不产生新导入，指向 Agent 选择的旧设置升级后暂停且不读、不送、不撤销，以及已成立、已承诺、草稿 Mission 和已指派 Task 都在第 3 步列出并能收到普通进展。

Codex 归档与压缩由库的 `codex-archive.test.mjs`、`zstd-frames.test.mjs`、`lease.test.mjs` 和宿主的 `codex-archive.test.mjs` 覆盖：只有 `.jsonl`、只有 `.jsonl.zst`、同一会话先读一部分再原地压缩再挪进归档（送出的不重不漏、不报缺口）、归档时加了 `_<uuid>` 的重名、损坏或被截断的 `.zst` 只留该文件的缺口、自选文件夹（含路径等于默认 `sessions` 的）不读归档、旧确认原话升级后只读 `sessions` 且给出提示、重新确认后读归档、等待提炼的条目随文件换位置，以及授权核对次数的上界、租约到期后的停止、文件事件的合并与间隔。已知的限制：仍有条目等待提炼的文件（包括压缩文件）每一轮都会重读，提炼完成、文件稳定后才不再读；`archived_sessions` 是组件启动或重试时才发现的。

仍需：配置生产 world 地址、签名后改用 Data Protection Keychain（如仍需要）、真实 Codex/Claude/Grok 按技能完成提炼的实测、签名与分发/更新地址、实际支持架构的干净 Mac/Windows 成员安装、两平台系统浏览器真实回跳、Windows 卸载删除秘密、后台运行条件、成功升级/卸载和故障恢复、三人真实材料与后续五工作日证据。没有发布、部署、安装到本人登录环境或真实 world 写入。

技术依据：[Electron 打包](https://www.electronjs.org/docs/latest/tutorial/tutorial-packaging)、[原生更新器](https://www.electronjs.org/docs/latest/api/auto-updater)、[Squirrel.Windows](https://www.electronforge.io/config/makers/squirrel.windows)、[DMG](https://www.electronforge.io/config/makers/dmg)、[原生目录选择](https://www.electronjs.org/docs/latest/api/dialog)、[Windows ACL](https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/icacls)。
