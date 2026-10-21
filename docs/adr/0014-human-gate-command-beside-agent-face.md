---
status: accepted
date: 2026-10-21
---

# 人用的门命令另开入口：和 Agent 的工具同包发，但不属于 Agent 面

门（承诺、确认、复盘确认、登记委托……）只由人记。以前没有给人用的通用工具：`deploy/world-02/gate.py` 只管 Mission 与周期目标的承诺、确认，其余的门碰上就要临时单写脚本。2026-10-20 只读核过 world-02 实验 scope，没被挡的门几乎都在 CEO 手上，其余负责人的门都在等上游的门。每个负责人都需要一个能自己记门的命令（#217）。

契约 0.3 第 9.3 节写：「Agent 面是 Agent 身份能做的全部事情，也就是 MCP 与 CLI 暴露的全部」，又写「CLI 已按 0.2 的 Agent 面收口」。0.3 已锁版，这两句是本决定的边界。

**决定一：另开一个入口 `tkos-gate`，不放进 `tkos-world`。**（本人 2026-10-21 定）
- 包是 `tkos_world_gate`，命令是 `tkos-gate`，Windows 上用 `python -m tkos_world_gate`。它和 `tkos-world`、`tkos-world-mcp` 在同一个 wheel 里，`tkos-world update` 一起装上。
- `tkos-world` 与 MCP 一行不改，Agent 面照旧。第 9.3 节的「CLI」指 `tkos-world` 这个 Agent 的命令行，`tkos-gate` 不在其内。
- 它只是 HTTP 面上一个给人用的客户端：调的都是 HTTP 面已有的门动作与读接口，不加端点，不改判权，不动协议。所以不需要按 ADR-0011 出新版本。
- 门只由人记，这条仍由服务端执行：Agent 身份调门动作照旧被拒。

**决定二：凭证只能在终端里运行时粘贴。**（本人 2026-10-21 定）
- 第一步查标准输入是不是终端，不是就拒绝，什么都不读、不发。这一步要放在读凭证之前：Windows 上的 getpass 直接读控制台，不看标准输入。
- 凭证用 getpass 粘贴：不读文件，不读环境变量，不读 Agent 凭证（`TKOS_WORLD_AGENT_TOKEN`、`~/.tkos-world/agent.token`）。gate.py 的 `--token-file` 在这里不提供：人的凭证一旦存成文件，同一台机器上的 Agent 也读得到。曾有人的 Codex 配置把人凭证传给了 MCP，就是这样混的。
- 粘贴之后先查 `GET /v1/whoami`：必须是人、完整权限，否则说明原因后停下。
- 写入一律先 prepare、列出摘要，本人输入 y 才提交。

**决定三：Agent 只准备，不执行。**
- Agent 用自己的凭证读（`tkos-world gates --principal <本人>`、`tkos-world get`），把要记的门和内容讲给本人，再给本人生成一整行 `tkos-gate …`。
- 由本人在终端里粘贴凭证、按 y。Agent 自己不运行它：没有终端，它跑不起来。
- skill 里写明这条（#217 的 PR 2）。

## Considered Options

- **放进 `tkos-world` 命令**：被否。和锁版契约第 9.3 节的原文冲突，要另改契约口径。而且 Agent 平时就用这个命令，把人的门放进去，就模糊了「Agent 能做什么」的边界。
- **只发单独的脚本（像 gate.py、给 CEO 的两份文件）**：被否。每道门、每个人都要单写一份，发、核、读回的成本落在每一次。这正是要解决的问题。
- **保留 `--token-file`**：被否（本人 2026-10-21 定），理由见决定二。
- **让 Agent 带着人的凭证代记**：被否。代记只走天枢的服务主体加委托（契约第 14 节），不代持人的凭证。

## Consequences

- 每个负责人装好 tkos-world 之后，就有了全部门动作的命令；不再为一道门单写脚本。
- 「等我记的门」（`list`）要服务端有 #213 的 `GET /v1/world/gates/pending`。服务端早于它时，`list` 只提示，别的命令照常。
- 人的凭证不再存到文件里。主机上 `out/` 不留人的凭证文件以后，`deploy/world-02/smoke.py --probe-only` 跳过没有凭证文件的人主体。
- gate.py 由 `tkos-gate` 取代，留着只为照旧的运行记录。
- 2026-10-21 起由 ADR-0015 放宽：本人在对话里确认后，委托过的 Agent 可以用 `tkos-gate` 的代记模式（`--for`、`--record`）记门，用 Agent 自己的凭证，带 `on_behalf_of`。决定二、三从此只管本人模式；「代记只走天枢」一句也不再成立。
- 2026-10-21 下午起由 ADR-0016 再放宽：一人一枚人凭证，Agent 工具用本人的凭证；本人在对话里确认后，Agent 加 `--confirmed` 用存好的本人凭证运行 `tkos-gate`，不要终端、不问 y。本人模式（终端里粘贴）保留，决定二、三只管本人模式；「人的凭证不再存到文件里」与「让 Agent 带着人的凭证代记：被否」对本人自己的工具不再成立。
