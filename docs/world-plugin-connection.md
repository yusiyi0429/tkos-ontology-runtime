# world 插件：连接与能力核对

对应 #276 的首项 #277。此交付复用远程 MCP/OAuth 和 `/v1/whoami`，提供可分发接入包与锁版契约之外的只读工具 `world_get_connection`。不修改冻结登记、写入动作、角色或既有本人确认规则。

连接查询每次从 HTTP 面读取当前主体、公司范围、角色和凭证访问级别，不沿用首次连接时的身份摘要。只读凭证同样可查询；具体工作读取和写入继续由 HTTP 面按当前权限判断。

能力状态分别表达：查询接口可用；普通事实记录仍需具体授权或凭证为只读；本人应用入口尚未接通；来源供给和自动采集覆盖未知。当前状态仅描述这条接入路径，不宣称其他来源没有工作或整套插件已经交付。

## 包格式与构建

`plugins/world` 包含 Agent Plugins 根清单和 Codex、Claude Code 兼容清单。全部连接通过远程 HTTPS 与 OAuth，包内没有 token、环境变量插值、Python 启动命令或采集 hook。接入技能随包分发。

维护方可在仓库的 `plugins` 目录运行标准 ZIP 构建：

```sh
uv run --project .. python -m zipfile -c ../artifacts/world-plugin/world-0.5.0.zip world
```

先创建输出目录。ZIP 只包含一个顶层 `world` 目录；成员安装交付包不需要运行此维护命令。安装验证应使用解压后的包，避免只检查源码目录。

## 验证

- HTTP/MCP 黑盒：无效身份、不同主体隔离、只读状态、未知客户端、当前角色/访问级别和能力缺项。
- 包：校验清单、MCP 连接与技能路径，再用宿主提供的校验器检查实际解压包。
- 真实接入：按实际客户端和系统组合记录版本、安装/登录过程、公司选择及本人任务读取；不以假的 HTTP 下游或清单通过替代此项。

普通事实记录与读回见 [记录交付说明](world-plugin-recording.md)。#279 将插件正常连接切至独立 `/app/mcp`，逐项准备、确认、提交和核对 Task 修改，见 [ADR-0018](adr/0018-personal-dialogue-application.md)；#280 的有限本人动作见 [交付说明](world-plugin-personal-actions.md)，#281 的跨 Agent 已同步工作项见 [持久化说明](world-app-work-items.md)。来源授权、持续采集与恢复分别由 #282–#290 交付；#291 与 #292 负责原三人真实闭环和五工作日观察。当前包不作为这些后续能力的完成证据。

格式依据：[OpenAI 插件打包](https://developers.openai.com/plugins/build/plugins)、[Claude Code 清单](https://code.claude.com/docs/en/plugins-reference)。Codex/Claude 的兼容配置使用 `http` 类型，Agent Plugins 清单使用 `streamable-http`；两者均依赖现有 world OAuth 发现流程。
