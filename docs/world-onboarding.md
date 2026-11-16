# 接入 world：本人应用插件

日常默认使用本人应用插件，地址 `https://world.example.com/app/mcp`。服务保存试用中的真实经营记录；能读写什么由本人身份与当前权限判定。完整接入方式及实际验证范围见 [world 插件指南](../plugins/world/README.md)。老入口（远程 `/mcp`、本机 MCP、两个老技能）2026-11-20 18:00（UTC+8）下线，迁法见本页最后一节。

## 零、日常默认：本人应用插件

从公开仓库 `example-org/world-plugin` 安装 world 插件，装法见下文「每人四步」第 1 步；也可在宿主 MCP 连接界面添加 HTTP/Streamable HTTP 地址 `https://world.example.com/app/mcp`，选择 Authenticate。首次登录由管理员私密提供设密码邀请码；密码、邀请码和令牌不进入聊天。

登录页要点：

- 第一次用，点「用管理员给的邀请码设密码」，设一个至少 8 个字符的密码。以后换电脑、换客户端、凭证到期（90 天），都在登录页填邮箱和密码。
- 授权码要送到的不是本机地址时（例如在 Claude 桌面端的连接器里点「验证身份」，地址是 `claude://claude.ai`），输完密码会多一张确认页，写着要送到的地址。认得就点「允许」，页面显示「授权成功」，连接在应用里完成；地址不认识，或者这次登录不是你自己在 Agent 里发起的，点「拒绝」。
- 连续输错 10 次密码会锁 15 分钟。忘了密码，找管理员再签一个码重设。
- 登录页上有「用飞书登录」的，点它、在飞书里确认就行，不用密码。第一次按你的飞书企业邮箱（`@example.com`）对上 world 账号；提示「还没连上 world」时，把页面上那串 `union_id` 交给管理员。试用期间只对开通了的人有效，其他人照旧用邮箱和密码。

连接后让 Agent 核对本人、公司、角色和实际工具。查询、普通记录、Task 修改及已支持的本人动作在原对话办理，具体动作以支持清单为准。重要变更先看清准确差异再明确决定，后续保存、提交、读回由 Agent 接续；换 Agent 时从已同步工作项恢复。来源读取/转存及自动采集分别授权，登录或安装不自动启用采集。

插件新版本从同一个公开仓库自动到达。Claude Code 要先打开该市场的自动更新（第 1 步里有），打开后新版本在会话开始后约 10 分钟内下载，下次启动生效；Codex 每次启动时更新市场和已装的插件，不用设置，插件的 hook 有改动时要在 `/hooks` 里重新信任一次，信任前新的 hook 不运行。本机来源组件使用产品更新入口。签名渠道未配置、工具缺失或服务尚未升级时交维护方处理，日常成员无需安装 Python、编辑配置或执行命令补正常流程。源码可用、连接成功和真实升级/业务验收分别核对。

## 从老入口迁到插件（老入口 2026-11-20 18:00 下线）

2026-11-20（周五）18:00（UTC+8）下线的有三样：远程 `/mcp` 连接，本机 MCP（`tkos-world-mcp`），两个老技能 `tkos-world` 和 `tkos-world-daily`。在那之前它们照常能用。

`tkos-world` 命令行和 `tkos-gate` 不跟着这一天下线，但不再是成员的入口，本页不再介绍。它们只留在维护方的机器上，给维护方的工具用，何时下线另定。

### 每人四步

下面四步由你本人的 Agent（Codex 或 Claude Code）在你的电脑上做，改动前你在对话里确认。维护方不代改你的配置。

1. **装插件，登录一次，核对身份。** 从公开仓库装，不再收压缩包：
   - Claude Code：`claude plugin install world --marketplace example-org/world-plugin`。然后让你的 Agent 在 `~/.claude/settings.json` 的 `extraKnownMarketplaces` 下，给 `tkos-world` 加上 `"autoUpdate": true`，改之前它会先问你。重启，运行 `claude mcp login plugin:world:world` 登录一次（会打开浏览器）。
   - Codex：`codex plugin marketplace add example-org/world-plugin`，再 `codex plugin add world@tkos-world`（也可以在 `/plugins` 里装）。重启 Codex，在 `/hooks` 里信任一次插件的 hook，运行 `codex mcp login world` 登录一次（会打开浏览器）。
   - 之前用压缩包装过 world 插件的，先删本地来源：`claude plugin uninstall world@tkos-world-local`，再 `claude plugin marketplace remove tkos-world-local`。
   - 登录填邮箱、密码，选公司。没设过密码的，按上文先向管理员要邀请码。然后问一句「核对 world 的身份和可用能力」，确认显示的是你本人。连不上时先看浏览器能不能打开 `https://world.example.com/v1/health`。
2. **删掉老连接和老技能。**（Windows 上 `~` 是 `%USERPROFILE%`）
   - Codex：`~/.codex/config.toml` 里的 `[mcp_servers.tkos-world]` 段，连同它下面的 `[mcp_servers.tkos-world.env]`。
   - Claude Code：`tkos-world` 连接。`claude mcp list` 能看到，用 `claude mcp remove tkos-world -s user` 或 `-s local` 删。
   - 手工加过的 `/app/mcp` 连接也删。插件自带一个，留两个会重复。
   - 老技能：`~/.claude/skills/tkos-world*` 和 `~/.agents/skills/tkos-world*`。
   - `~/.tkos-world/venv` 留着，日进展脚本还要用它里面的 Python。
3. **日进展定时任务换成 `world-daily`。** 你有日进展定时任务的，把提示词里的 `tkos-world-daily` 换成 `world-daily`（Claude Code 里是 `/world:world-daily`）。`~/.tkos-world/daily.json` 原样沿用。换完手动跑一次，读回那次写的事件和快照，确认记在你本人名下。
4. **回报。** 把装上的插件版本号和第 3 步读回的事件 id 发给维护方（没有第 3 步的只发版本号）。维护方从 world 侧核对记录人。

### 写日报和日终查漏要 Python

`world-daily` 写日报和日终查漏都要本机有 Python：第 0 步先跑脚本选日、定走哪条路。`world-daily` 的脚本先用 `~/.tkos-world/venv` 里的 Python，所以第 2 步留着它。本机没有可用的 Python 时跑不了 `world-daily`，这是已接受的缺口。这时先用 `world-record` 在对话里记。问事、记事、办门不需要 Python。上文说的「日常成员无需安装 Python」不包括 `world-daily`。

### 下线日

2026-11-20 18:00 之后，远程 `/mcp` 不再可用。本机老 MCP 用的旧凭证由维护方在这一天吊销，你不用自己吊销。`~/.tkos-world/agent.token` 和 shell 配置里的 `TKOS_WORLD_*` 不用你动，凭证吊销后它们自然用不了。
