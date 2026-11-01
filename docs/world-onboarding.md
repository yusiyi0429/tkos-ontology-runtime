# 接入 world：本人应用插件与兼容客户端

日常默认使用本人应用插件，地址 `https://world.example.com/app/mcp`。服务保存试用中的真实经营记录；能读写什么由本人身份与当前权限判定。完整接入方式及实际验证范围见 [world 插件指南](../plugins/world/README.md)。本页后续保留已有 MCP/CLI 的兼容配置。

## 零、日常默认：本人应用插件

在支持的 Agent 宿主安装团队提供的 world 插件；也可在宿主 MCP 连接界面添加 HTTP/Streamable HTTP 地址 `https://world.example.com/app/mcp`，选择 Authenticate。首次登录由管理员私密提供设密码邀请码；密码、邀请码和令牌不进入聊天。

连接后让 Agent 核对本人、公司、角色和实际工具。查询、普通记录、Task 修改及已支持的本人动作在原对话办理，具体动作以支持清单为准。重要变更先看清准确差异再明确决定，后续保存、提交、读回由 Agent 接续；换 Agent 时从已同步工作项恢复。来源读取/转存及自动采集分别授权，登录或安装不自动启用采集。

插件升级使用宿主更新入口；本机来源组件使用产品更新入口。签名渠道未配置、工具缺失或服务尚未升级时交维护方处理，日常成员无需安装 Python、编辑配置或执行命令补正常流程。源码可用、连接成功和真实升级/业务验收分别核对。

### 已有 `/mcp` 连接的兼容说明

旧 `/mcp` 是冻结的 Agent 读写面（ADR-0017），不提供本人应用的确认与工作项能力。已有连接可继续用；需要本人应用能力时按上文接 `/app/mcp`。

1. 向管理员要一个**设密码用的邀请码**（管理员签码时会写上你的邮箱）。
2. 接到 Agent：
   - **Codex 桌面版**：设置 → MCP 服务器 → 添加，类型选 Streamable HTTP，地址填 `https://world.example.com/mcp`，保存后点「Authenticate」。
   - **Codex CLI**：`codex mcp add tkos-world --url https://world.example.com/mcp`，再按提示登录。
   - **Claude Code**：`claude mcp add --transport http -s user tkos-world https://world.example.com/mcp`，然后在 Claude Code 里输入 `/mcp`，选 `tkos-world` 登录。
3. 浏览器会打开 world 的登录页。第一次用：点「用管理员给的邀请码设密码」，填邀请码，设一个至少 8 个字符的密码。设好就自动回到 Agent。
4. 以后换电脑、换客户端、凭证到期（90 天），都在登录页填邮箱和密码，不用再找管理员。连着几个 scope 的，登录后选一个。
5. 登录页上方写着发起请求的客户端和授权码要送到的地址。Codex、Claude Code 这类本机客户端的地址是 `127.0.0.1`、`[::1]` 或 `localhost`，写「本机」，登录后直接回到 Agent。地址不是本机的，登录后还要在确认页点「允许」。

要点：

- 每次登录都给这个客户端签一枚你本人的凭证，不替换你别的客户端的凭证（本机 `tkos-gate` 用的那枚照旧可用）；同一个客户端（同一 client_id）再登录时，它上一次领的那枚当场作废。凭证由 Codex 或 Claude Code 自己保存。
- 客户端名是它自己报的，world 核实不了；地址是 world 按登记核过的。确认页上的地址不认识，或者这次登录不是你自己在 Agent 里发起的（例如点了别人发来的登录链接），点「拒绝」：不会发出授权码，也不会跳到那个地址。
- 连续输错 10 次密码会锁 15 分钟；忘了密码，找管理员再签一个码重设。改密码在登录页的「改密码」里，改了不影响已经登录的客户端。
- 旧 `/mcp` 不提供本人应用动作；日常办理改用上述插件，覆盖以实际工具和身份权限为准。已有本机日进展任务的兼容维护见第八节。
- 连上以后能读写什么，和本机 MCP 一样由你的身份在服务端判定；运行日志在 world 主机上保留 30 天，只有维护方能读。
- 还没在 Windows 实机上试过。连不上时先看浏览器能不能打开 `https://world.example.com/v1/health`。

## 一、先向管理员要邀请码

以下第一至十节为已有本机客户端及维护场景的兼容说明。日常成员使用上面的本人应用插件；缺具体能力时由维护方核对，不要求成员用终端兜底。

自行实现客户端或核对摘要时，字节规则与固定向量见 [tkos-json-v1 规范](contracts/tkos-json-v1.md)。

每人一枚**你本人身份的凭证**（2026-10-21 起，ADR-0016）。MCP（Codex、Claude Code 里的 Agent）、`tkos-world` 命令行、`tkos-gate` 都用这一枚，写入都记在你本人名下。以前另发过的 Agent 凭证，换成本人凭证后就不用了。

管理员给你一次性邀请码，24 小时内有效。在自己的终端隐藏输入并领取（第三节），凭证直接保存到你的电脑。
邀请码在未领取前也要保密；不要让别人替你领取。领取成功后码立即失效，旧本人凭证默认有 5 分钟宽限期，维护方也可设为立即失效。

- 凭证是 Bearer token，有有效期，只在发给你的那个 scope 里有效，看不到别的 scope 的对象。
- 写进去的就是真实记录。承诺、确认等门，以及建对象、指派，不经 MCP 与 `tkos-world` 命令行，走 `tkos-gate`：
  - 你在对话里明说「确认」后，由 Agent 运行（第十一节）；
  - 或者你自己在终端里运行；
  - 或者由天枢在你委托的范围内代记。
- 凭证只放在自己电脑上：不贴群、不写进配置文件、不提交到任何仓库。过期或怀疑泄漏时，马上找管理员吊销、重发。
- 凭证存成只有你可读的文件（第三节），本机的 Agent 读得到它：以你的名义能做的事，它都能做。它只在你明说「确认」后才记门、建对象、指派，这条规矩写在 skill 里，服务端分不出是你还是 Agent（ADR-0016）。

## 二、安装（一次）

需要 Python 3.12 或更高，以及能看到 ExampleOrg 组织私有仓库的 GitHub 账号（先 `gh auth login`）。
向维护方取得带 `claim` 命令的已发布版本号；服务端也须已支持领取。装进单独的虚拟环境，不碰系统 Python：

```sh
mkdir -p ~/.tkos-world && cd ~/.tkos-world
VERSION="<维护方给的版本号，不含 v>"
gh release download "v$VERSION" -R example-org/tkos-ontology-runtime -p "tkos_memory_service-$VERSION-py3-none-any.whl"
python3 -m venv venv
venv/bin/pip install "./tkos_memory_service-$VERSION-py3-none-any.whl[mcp]"
venv/bin/tkos-world --help
```

`[mcp]` 带上 MCP 依赖；只用命令行可以省掉。包里还有服务端组件（API、Worker 等），装上但用不到，忽略即可。装好、接上（第三、四节）以后，升级不用再下 wheel，跑 `tkos-world update`（第十节）。

## 三、放好凭证

先粘贴下面的命令并回车，它会隐藏输入等待邀请码。再复制管理员给的完整邀请码，粘贴、回车。码不放在命令参数里，凭证也不经过聊天。

```sh
~/.tkos-world/venv/bin/tkos-world claim --api https://world.example.com
```

命令先检查私有文件能否保存，再领取，原子替换 `~/.tkos-world/agent.token`（0600），最后运行 whoami 核对本人身份。
无需旧凭证。用过、过期或无效的码返回 410，请管理员重发；请求过多时至少等一分钟。
连接中断可能发生在服务端已签发之后，不要自动重试。若提示保存或自检未完成，保留它指出的私有文件并联系维护方。

换凭证也运行相同命令。已打开的终端、Codex 和 Claude Code 会保留旧环境变量，领取后重新从文件读取或重启。
以前另存过 `~/.tkos-world/token` 的，删掉旧文件，把 shell 配置里读它的那一行改成下面的写法。

在 `~/.zshrc`（或你用的 shell 配置）里加：

```sh
export PATH="$HOME/.tkos-world/venv/bin:$PATH"
export TKOS_WORLD_API_URL="https://world.example.com"
export TKOS_WORLD_CONTRACT_VERSION="auto"
export TKOS_WORLD_AGENT_TOKEN="$(cat ~/.tkos-world/agent.token)"   # MCP 用
export TKOS_WORLD_TOKEN="$TKOS_WORLD_AGENT_TOKEN"                  # 命令行与 tkos-gate 用，同一枚
```

`TKOS_WORLD_CONTRACT_VERSION` 写 `auto`：按 scope 里对象绑定的版本声明（2026-10-15 起都是 0.3）。不设时默认 0.1，取回的形状对不上；scope 里还没有对象时 `auto` 认不出版本，按管理员说的写死 `tkos.world/0.3`。

## 四、接到 Agent

### Codex

在 `~/.codex/config.toml` 里加（把 `<你>` 换成你的用户名）：

```toml
[mcp_servers.tkos-world]
command = "/Users/<你>/.tkos-world/venv/bin/tkos-world-mcp"
env_vars = ["TKOS_WORLD_AGENT_TOKEN"]   # 从启动 Codex 的 shell 透传，凭证不写进文件
tool_timeout_sec = 150                  # 写入是 prepare 加 commit 两次请求

[mcp_servers.tkos-world.env]
TKOS_WORLD_API_URL = "https://world.example.com"
TKOS_WORLD_CONTRACT_VERSION = "auto"
TKOS_WORLD_MCP_LOG_DIR = "/Users/<你>/.tkos-world/logs"
```

- 要在已经 export 了 `TKOS_WORLD_AGENT_TOKEN` 的终端里启动 `codex`。
- Codex 调用工具前可能先请你批准。想让它不问，在 `[mcp_servers.tkos-world]` 下加 `default_tools_approval_mode = "approve"`；这样写入工具也会不问就执行。
- `TKOS_WORLD_MCP_LOG_DIR` 给绝对路径，否则运行日志会写进你启动 Codex 时所在目录的 `artifacts/` 下。

### Claude Code

```sh
claude mcp add -s user tkos-world \
  -e TKOS_WORLD_API_URL="https://world.example.com" \
  -e TKOS_WORLD_CONTRACT_VERSION=auto \
  -e 'TKOS_WORLD_AGENT_TOKEN=${TKOS_WORLD_AGENT_TOKEN:-}' \
  -e TKOS_WORLD_MCP_LOG_DIR="$HOME/.tkos-world/logs" \
  -- "$HOME/.tkos-world/venv/bin/tkos-world-mcp"
```

- 凭证那一行要用**单引号**，原样写 `${TKOS_WORLD_AGENT_TOKEN:-}`：配置里存的是这个占位，Claude Code 启动 server 时才从你的 shell 环境取值，凭证本身不落进 `~/.claude.json`。所以要在已经 export 了该变量的终端里启动 `claude`。末尾的 `:-` 不能省：省掉时变量没设，Claude Code 会把占位原样当凭证发出去，表现为连接正常、每次调用都 401；带上则直接启动失败，一眼能看出来。
- `-s user` 对你所有项目生效；只想在某个项目里用，去掉它（默认只对当前目录生效）。
- 接上后在 Claude Code 里输入 `/mcp`，应能看到 `tkos-world` 和 13 个 `world_*` 工具。

### 接上之后怎么问

直接用自然语言让 Agent 调工具，例如：

- 「用 tkos-world 列出本月的 Mission，挑一个取上下文，说说它为什么做、现在进展到哪、谁负责。」
- 「这个 Task 最近一周发生了什么？按事件列出来，带出处。」

Agent 通常会先用 `world_list_objects` 找对象，再用 `world_get_context` 取上下文。上下文里的每条内容都带引用（对象、块、组件的版本，或 `event:<事件 id>`），回答里可以要求它标出处，方便核对。

## 五、命令行（可选）

```sh
tkos-world list --type Mission --period 2026-10          # 列对象，返回 items 与 next_cursor
tkos-world get <对象 id>                                  # 取对象
tkos-world context <对象 id> --question "这个 Mission 为什么做？" | jq -r .context_pack.markdown
```

能列出对象就说明地址、凭证、版本都对了。写入（`tkos-world act …`）先 prepare 再 commit，用法见 [CLI 说明的写入一节](world-cli.md#写入)。

## 六、能做与不能做

能做（Agent 面，0.2 与 0.3 相同）：取对象、取上下文、取事件、取状态、列对象；记事件、写状态快照、修订对象、开始与交付、问题的提出、路由、退回形成。具体某一项你能不能做，看凭证身份在对应域里的角色，服务端会拒绝越权的写入。

不在这里：门（承诺、确认、复盘确认）、建对象、指派、登记委托，走 `tkos-gate`，你在对话里确认后由 Agent 运行，或你自己在终端里运行（第十一节）；建关系、关注标记、问题的承接与处置，只走 HTTP（本人记，或经委托代记）。本机治理工作台目前只办理 Method 的人工动作，不含 world。

## 七、出了问题

| 现象 | 多半是 |
|-|-|
| 退出码 2，提示缺 `TKOS_WORLD_API_URL` 或凭证 | 当前终端没加载第三节的环境变量；新开终端或 `source ~/.zshrc` |
| 提示 `TKOS_WORLD_CONTRACT_VERSION must be …` | 版本写错：0.7.0 起认 `tkos.world/0.1`、`tkos.world/0.2`、`tkos.world/0.3` 与 `auto`；更早的版本不认后两个，先 `tkos-world update`（第十节） |
| 写入返回 `PROTOCOL_BINDING_CONFLICT`、`PROTOCOL_NOT_SUPPORTED` 或 `PROTOCOL_WRITE_DISABLED` | scope 已经升级到 0.3，而 MCP 或命令行还按 0.2 写；见第十节末「scope 升级到 0.3」 |
| 标准错误打出 `HTTP 401` 或 `HTTP 403` | 凭证无效、过期，或这个身份在该 scope 没有角色；找管理员 |
| `HTTP 404` | 对象不存在，或你的身份看不到它（两种情况服务端不区分） |
| 写入返回 `HTTP 409`、`VERSION_CONFLICT` | 对象在你读之后被改过；重新取对象拿新版本再写 |
| MCP 返回 `HTTP_UNAVAILABLE`，命令行连不上 | 网络不通或服务没开；若发生在写入，结果里带着幂等键，服务恢复后用同一个幂等键重放，不会重复写 |
| Codex 里 tkos-world 的工具不可用，或 Claude Code 的 `/mcp` 显示 tkos-world 连接失败 | 启动它的终端里没有 `TKOS_WORLD_AGENT_TOKEN`；或 `command` 路径不对 |
| Claude Code 里连接正常，但每次调用都 `HTTP 401` | 凭证过期；或配置里的占位漏了 `:-` 而变量又没设，见第四节 |

还解决不了，把命令、退出码和报错那一行（**去掉凭证**）发给管理员。

## 八、每天把进展写进本体（可选）

仓库里的 [`skills/tkos-world-daily/`](../skills/tkos-world-daily/SKILL.md) 是一个 skill：每天从你本机 Codex、Claude Code 的会话里整理出当天的工作进展，按你负责的 Mission 或目标写进业务世界——每个目标按四段记一条外部事件，有新增的再写一条引用它的状态快照，都记在 MCP 所用凭证的主体名下（换成一人一枚的人凭证后就是你本人，见第三节），快照读侧标为未经确认。它只用上面接好的 MCP，不需要另外的凭证。

- 装：跑一次 `tkos-world update`（第十节），它把这个 skill 装进 `~/.agents/skills/`（Codex）与 `~/.claude/skills/`（Claude Code），重启。
- 先手动跑一次：Codex 里说 `$tkos-world-daily`，Claude Code 里输入 `/tkos-world-daily`。第一次它会先问你是谁，再按名字找你负责的 Mission 或目标，帮你建 `~/.tkos-world/daily.json`（你的名字、principal id、要写的对象），你确认后才写，最后汇报事件与快照的 id。它还会问要不要只读某些目录下的会话（写进 `daily.json` 的 `session_dirs`）：本机还有个人项目、其他公司的项目，不想让它读到的，说出做公司任务的那些目录；写了以后，别的目录就不读了。你名下还没有对象时（例如你是单元成员），它会请你给出要写的对象 id 和你的 principal id，这两个找管理员要。
- 定时：每个自然日 20:30 触发，由 skill 按个人工作日历决定是否写入；默认跳过中国法定休息日、包括周末调休上班，国内放假照常工作的可配置 `work_calendar: weekdays`。Codex 桌面版在 **Scheduled** 里建，Claude Code 桌面版在 **Routines** 里建。定时运行没人点批准，桌面应用也不读 `~/.zshrc`，所以先要把凭证改成从文件读、把用到的六个工具和收集脚本（含选日模式）预先放行，步骤见 [`references/scheduling.md`](../skills/tkos-world-daily/references/scheduling.md)。
- 会议：本机有 `lark-cli` 并以用户身份登录时，它会读当天开过的会的妙记，把会上定下的进展写进对应目标的日进展，并在汇报里列出参加过的会。它不记会议事件：会议事件统一由天枢写，主持人或创建人在天枢整卡确认后，天枢记一条整场会议事件（2026-10-20 定）。
- 写什么：只写和你负责的公司经营目标、Mission 及其相关 Task 直接相关的工作（会话里没提目标的名字、但能明确判断有关的也算）；个人项目、其他公司的项目、和公司任务无关的学习与练习不写。按工作内容判，不按会话在哪个工具、哪个目录；判断不了的不写。长内容给链接；不碰凭证，不做承诺、确认、指派与建对象。快照写了不能改，写错了用新快照更正。

## 九、在对话框里直接用本体：`/tkos-world`（可选）

[`skills/tkos-world/`](../skills/tkos-world/SKILL.md) 是一个通用入口：装好后，在 Claude Code 里输入 `/tkos-world` 加一句话，Codex 里输入 `/tkos-world` 或 `$tkos-world` 加一句话，例如「/tkos-world 我负责的 Mission 现在怎样」「/tkos-world E&O 10 月目标为什么定成这样」「/tkos-world 记一下：今天和王五对齐了验收口径」。它用上面接好的 MCP 找对象、取上下文，回答时标出处，本体里没有的直接说没有；要记一件事时先把草稿给你看，同意后记一条外部事件。承诺、确认、建对象、指派这些要你本人定的，它先问你，你明说确认后再用 `tkos-gate` 记（第十一节）。装法同第八节：`tkos-world update` 一起装上，重启。

## 十、更新：`tkos-world update`

命令行、MCP 与两个 skill（第八、九节）一起更新，从你连的 world 服务取它正在跑的那个版本：

```sh
~/.tkos-world/venv/bin/tkos-world update
```

- 地址取 `TKOS_WORLD_API_URL`；凭证依次取 `TKOS_WORLD_TOKEN`、`TKOS_WORLD_AGENT_TOKEN`、`~/.tkos-world/agent.token`，只用来下载，不打印。
- 0.8.3 起碰到 401 换下一枚，并说出哪一处被拒（例如 shell 里的 `TKOS_WORLD_TOKEN` 还是吊销了的旧凭证），那一处照第三节改掉。0.8.2 及以前碰到 401 就停：这时先绕开它跑 `TKOS_WORLD_TOKEN= ~/.tkos-world/venv/bin/tkos-world update`（PowerShell 先 `$env:TKOS_WORLD_TOKEN=""` 再跑下面那一行，还没在 Windows 上实际跑过）。
- 本机版本和服务端不同，就装进 `~/.tkos-world/venv`（原来装了 `[mcp]` 的照旧带上）；相同就只同步 skill。
- 服务端的版本比本机低（服务端还没换到你这一版，或回滚了）时不降级：什么都不换，退出码 2，并给出带 `--allow-downgrade` 的那条命令，确实要装回旧版才用它（0.8.4 起；更早的版本会照装旧版）。
- 不用等通知：MCP 启动时会比一次版本（0.8.4 起），本机和服务端不同，第一次工具调用的结果后面会附一句，例如「tkos-world 客户端 0.8.4，服务端 0.8.5：请跑 tkos-world update，再重启 Codex / Claude Code」。
- 两个 skill 换进 `~/.claude/skills/`（有 Claude Code 时）与 `~/.agents/skills/`（有 Codex 时）；别的 skill 不动，是链接的跳过。
- 本机改过 skill 里的文件，换之前先把旧的整个备份到 `~/.tkos-world/skill-backups/` 并提示，新版照装。想长期留的设置写进配置，不要改 skill 里的文件：例如日进展只收哪些目录下的会话，写 `~/.tkos-world/daily.json` 的 `session_dirs`。
- 跑完重启 Codex 与 Claude Code 才生效。Windows 上先把它们关掉再跑：它们开着的 MCP 占着 `tkos-world-mcp.exe`，pip 换不掉。
- Windows（PowerShell）不要用 `tkos-world.exe update`：正在运行的 `tkos-world.exe` 自己就是要换的文件，pip 换不掉（pip 自己在 Windows 上也要用 `python -m pip` 升级），0.7.0 及以前的版本会换到一半失败。改用同一个 venv 的 Python：

  ```powershell
  $env:PYTHONIOENCODING="utf-8"; & "$env:USERPROFILE\.tkos-world\venv\Scripts\python.exe" -m tkos_world_cli.cli update
  ```

  `PYTHONIOENCODING` 让输出里的中文在英文系统上也打得出来，中文系统可以不加。0.7.1 起 `tkos-world.exe update` 要换版本时会先查出来，什么都不动，并给出这一行。
- Windows 上用 `tkos-world.exe update` 失败过的：`%USERPROFILE%\.tkos-world\venv\Lib\site-packages` 里会留下「~」开头的目录，是 pip 换到一半挪开的旧包，这时 `tkos_world_cli` 导入不了。把开头的「~」换回原来的首字母改回原名（例如 `~kos_world_cli` 改回 `tkos_world_cli`；同名目录已经在的就别动），再跑上面那一行。

0.6.2 及以前的版本还没有 `update`，第一次用下面这行升级（凭证从文件读，不出现在命令行上），之后就用上面那条：

```sh
~/.tkos-world/venv/bin/python -c "import os,pathlib,subprocess,sys,httpx; h=pathlib.Path.home()/'.tkos-world'; c=httpx.Client(base_url=os.environ['TKOS_WORLD_API_URL'].rstrip('/'),headers={'Authorization':'Bearer '+(h/'agent.token').read_text().strip()},timeout=120); m=c.get('/v1/world/client').raise_for_status().json(); w=h/m['wheel']; w.write_bytes(c.get('/v1/world/client/wheel').raise_for_status().content); subprocess.run([sys.executable,'-m','pip','install',f'{w}[mcp]'],check=True); subprocess.run([sys.executable,'-m','tkos_world_cli.cli','update'],check=True)"
```

Windows 把开头换成 `& "$env:USERPROFILE\.tkos-world\venv\Scripts\python.exe"`，引号里的部分不变（还没在 Windows 上实际跑过）。

### scope 升级到 0.3

world 的各 scope 已于 2026-10-15 10:25 原地升级到 tkos.world/0.3：对象、id 与历史都不变，但从那一刻起写入一律要带 0.3，还按 0.2 写的会被拒。为此 MCP 与命令行多认一个取值 `TKOS_WORLD_CONTRACT_VERSION=auto`：按 scope 里对象绑定的版本声明，升级前是 0.2，升级后是 0.3（MCP 在启动时认一次，命令行每次写入前认一次）。

1. 还没切的：跑 `tkos-world update` 装上 0.7.0（支持 0.3 的版本），再把第三节 `~/.zshrc` 与第四节 MCP 配置里的 `TKOS_WORLD_CONTRACT_VERSION` 都改成 `auto`（定时任务的配置见 `scheduling.md`），彻底重启 Codex 与 Claude Code。旧版本不认 `auto`，所以一定先 `update`。
2. 写入报 `PROTOCOL_…` 的：MCP 或命令行还按 0.2 写，照第 1 步改成 `auto` 再重启。0.7.0 到 0.8.1 的 MCP 启动时还会自检：配置里放的是人的凭证（不是 Agent 的）就拒绝启动。v0.8.2 起改为收本人的凭证（ADR-0016），先 `update` 再换凭证。

0.3 里你会看到的变化：Task、Mission 由负责人本人确认完成，Activity 交付即关闭，没有「已交付」「调整中」；升级时停在这两个状态的对象，生命周期会带 `upgraded_from` 写明升级前的状态。两个 skill 都认得这些，说明见 [MCP 说明的「选 0.3」](world-mcp-codex.md#选-03)。

## 十一、记门、建对象、指派：在对话里确认，或自己用 `tkos-gate`

承诺、确认、复盘确认这些门，以及确认完成、重开、取消、建对象、指派、登记与撤销委托，都由你本人定。`tkos-world update` 会一起装上 `tkos-gate`（v0.8.0 起；在对话里确认后由 Agent 去记，v0.8.2 起）。有两种做法。

### 在对话里确认，由 Agent 去记

- 在 Codex 或 Claude Code 里用 `/tkos-world` 问「有哪些门等我记」，或者说「照飞书这张卡建 Mission」。
- Agent 先讲清是哪道门、认的是哪一版内容（或者要建的内容、要指派给谁），再问你。
- 你回「确认」，或「退回」加理由，它就用你的凭证跑 `tkos-gate … --confirmed "<你的原话>"`，把这件事记上。
- 记录上记的是你本人。门事件里会写上你在对话里的原话。
- 它只认你在那一轮明说的确认，一句确认只做一件事；定时任务里一件也不做。
- 服务端分不出是你还是 Agent 记的（ADR-0016）：拿不准的，别回「确认」，用下面的办法自己记。
- 要天枢在天枢里替你记门的，把「门」委托给天枢（`tkos-gate delegate --to <天枢的主体 id> --families gate --domains <你负责的分区 id，逗号分隔> --until <到期时刻>`），在对话里确认后由 Agent 运行，或者自己在终端里运行都行；撤销用 `tkos-gate revoke-delegation <登记事件 id>`。

### 自己记（终端里粘贴凭证）

`tkos-gate` 不带 `--confirmed`、`--for`，在终端里由你本人运行：

- **每次按提示粘贴你本人的凭证**（不显示）。粘贴的是 Agent 的凭证或只读凭证，它会说明原因后停下。
- **先看后写。** 它先列出要记的内容和服务端预检的结果，你输入 y 才写；最后打印事件 id 与回执 id。
- **可以让 Agent 帮你准备。** `/tkos-world` 会列出门、讲清内容，给你一整行命令，你复制到终端运行。

Mac：

```sh
tkos-gate list                                    # 等我记的门；能记的每一道都给出命令
tkos-gate show <对象 id>                           # 看清内容
tkos-gate confirm <对象 id>@<版本> --accept         # 确认；退回用 --return --note <理由>
tkos-gate commit <对象 id>@<版本>                   # 承诺周期目标或 Mission
```

- 0.8.4 起另有：Task 的三道门（`confirm-plan`、`confirm-change`、`confirm-checkpoint`），Strategy 的一轮（`open-round`、`agree`，确认仍用 `confirm`），标记核心战役（`mark-core`），确认完成（`complete`，至少引用一项证据），重开（`reopen`），取消（`cancel`，要写理由）。`tkos-gate --help` 看全部命令与写法。
- `@<版本>` 是你看过的那一版，即 `show` 里的「第 N 版」。之后对象被改过，命令会停下，请重新看。
- 终端里没设 `TKOS_WORLD_API_URL` 的，在 `tkos-gate` 后加 `--api https://world.example.com`。

Windows（PowerShell）：把 `tkos-gate` 换成 `python -m tkos_world_gate`，其余相同，例如

```powershell
python -m tkos_world_gate --api https://world.example.com list
```

出错时它会用中文说明原因：
- 凭证不对（401）；
- 这道门不归你（403）；
- 对象刚被改过，或状态不允许（409）。

中断了就重跑同一条命令：记下的请求（`~/.tkos-world/gate-state.json`，不含凭证）会原样重发，不会重复记。这份记录只认你自己的凭证：在同一台电脑上换成别人的凭证跑同一条命令，会照常预检、问 y。

