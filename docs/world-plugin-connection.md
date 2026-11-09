# world 插件：连接与能力核对

对应 #276 的首项 #277。此交付复用远程 MCP/OAuth 和 `/v1/whoami`，提供可分发接入包与锁版契约之外的只读工具 `world_get_connection`。不修改冻结登记、写入动作、角色或既有本人确认规则。

连接查询每次从 HTTP 面读取当前主体、公司范围、角色和凭证访问级别，不沿用首次连接时的身份摘要。只读凭证同样可查询；具体工作读取和写入继续由 HTTP 面按当前权限判断。

能力状态按实际连接分别表达。原 `/mcp` 保持冻结的 Agent 工具面；插件使用 `/app/mcp`，已接通 Task 修改、有限本人动作、已同步工作项、获准来源及来源更正核对接口，写入仍须当前权限和逐项需要的确认。来源接口可用不代表已选择来源、来源平台已授权或已经采集；自动采集覆盖仍未知。当前状态不宣称其他来源没有工作或整套插件已经交付。

## 包格式与构建

`plugins/world` 包含 Agent Plugins 根清单和 Codex、Claude Code 兼容清单。全部连接通过远程 HTTPS 与 OAuth，包内没有 token 和环境变量插值。接入技能随包分发；`world-daily` 带两个收集本机会话的 Python 脚本，由技能按需运行；`hooks/` 里是本机采集组件用的自动整理 hook。

维护方可在仓库的 `plugins` 目录运行标准 ZIP 构建：

```sh
uv run --project .. python -m zipfile -c ../artifacts/world-plugin/world-0.12.1.zip world
```

先创建输出目录。ZIP 只包含一个顶层 `world` 目录；成员安装交付包不需要运行此维护命令。安装验证应使用解压后的包，避免只检查源码目录。

## 验证

- HTTP/MCP 黑盒：无效身份、不同主体隔离、只读状态、未知客户端、当前角色/访问级别和能力缺项。
- 包：校验清单、MCP 连接与技能路径，再用宿主提供的校验器检查实际解压包。
- 真实接入：按实际客户端和系统组合记录版本、安装/登录过程、公司选择及本人任务读取；不以假的 HTTP 下游或清单通过替代此项。

普通事实记录与读回见 [记录交付说明](world-plugin-recording.md)。#279 将插件正常连接切至独立 `/app/mcp`，逐项准备、确认、提交和核对 Task 修改，见 [ADR-0018](adr/0018-personal-dialogue-application.md)；#280 的有限本人动作见 [交付说明](world-plugin-personal-actions.md)，#281 的跨 Agent 已同步工作项见 [持久化说明](world-app-work-items.md)。#282 的来源选择、必要增量归位、具体待办及待本人事项见 [来源交付说明](world-plugin-sources.md)：读取、转存和业务批准分别核对，来源正文不进入 MCP 运行日志，原始聊天和令牌不进入工作队列。来源可用、事实发生、接收、提交和读回时间分别保留。

持续采集与恢复仍由 #283–#290 接通；#291 与 #292 负责原三人真实闭环和五工作日观察。天枢会议 v2 的未定外部规则只按固定契约样例验证，样例不写业务事实；本包校验不证明真实来源联调、客户端安装或业务验收完成。

#288 的 `source_corrections` 能力与 [来源更正说明](world-plugin-source-corrections.md) 已接入同一应用面。`world_app_sources_impact` 读取准确来源/请求及历史与当前依据，`world_app_sources_reconcile` 只追加工作流核对和复核待办；它不批准新字段、撤销正式门或推定新来源版本有效。`world-source-corrections` 技能随 0.7.0 包分发。

格式依据：[OpenAI 插件打包](https://developers.openai.com/plugins/build/plugins)、[Claude Code 清单](https://code.claude.com/docs/en/plugins-reference)。Codex/Claude 的兼容配置使用 `http` 类型，Agent Plugins 清单使用 `streamable-http`；两者均依赖现有 world OAuth 发现流程。

#287 的本机历史选择随 0.8.0 包接入：prepare 先显示本人日历的七工作日建议，实际 history 范围经本人确认才保存。多日恢复沿原范围与进度补齐，旧来源选择缺范围时保留可读历史并停止新受管理写入；详见 [来源历史与恢复](world-plugin-source-history.md)。

#289 的 `source_notifications` 能力随 0.9.0 包接入，连接查询从当前 HTTP 适配/本人绑定投影状态，不把工具存在当作飞书已连接。默认 not_configured；工程验证只假官方 Feishu HTTP，真实配置、本人绑定和发送另行验收。见 [来源异常提醒](world-source-notifications.md)。

#290 的只读覆盖与阶段查询随 0.10.0 包接入：`world_app_sources_observability` 查覆盖与恢复，`world_app_sources_timing` 核原请求首次时点、试点目标及当前字段/来源。未知时点不补造，原回执不冒充实时覆盖；见 [阶段说明](world-plugin-source-observability.md) 和包内 `world-source-status` 技能。

#284/#285 的来源提炼随 0.11.0 包接入：`world-source-extract` 技能指导原来源 Agent 经本机组件的回环通道取自己格式的待提炼原文，交回 null 或有限 SourceItem，由组件用自己的连接沿原条目版本送出。原文、Agent 凭据与组件令牌互不交换；见 `packages/world-capture-host/EXTRACTION.md`。
