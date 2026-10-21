# 接入 tkos-world：同事用 MCP 与 CLI 读写业务世界

给要从自己电脑上读写业务世界的同事。服务是 tkos.world 的试用实例 `https://world.example.com`（实例代号 world-02，2026-10-15 起各 scope 都是 tkos.world/0.3），里面是试用中的真实经营记录。原地址 `https://world-02.example.com` 一直能用：两个地址是同一套服务、同一批凭证，已经配好原地址的不用改。装一次、拿到凭证，就能让 Codex 或 Claude Code 经 MCP 用 `tkos-world-mcp` 取上下文、读写对象，或在命令行里用 `tkos-world`。两者都只是 HTTP 面的薄壳：不连数据库，你能读什么、写什么由凭证的身份在服务端判定。命令与工具的完整说明见 [MCP 说明](world-mcp-codex.md) 与 [CLI 说明](world-cli.md)，本页只讲怎么接上。

## 一、先向管理员要凭证

| 凭证 | 用在哪 |
|-|-|
| Agent 身份的凭证 | MCP（Codex、Claude Code 里的 Agent）。写入以这个 Agent 的身份记下 |
| 你本人身份的凭证 | 只用来记门（承诺、确认等），以及登记委托、让你的 Agent 代你记门；用 `tkos-gate` 时现粘贴（第十一节）。不给 MCP，也不给命令行 |

- 凭证是 Bearer token，有有效期，只在发给你的那个 scope 里有效，看不到别的 scope 的对象。
- 写进去的就是真实记录：Agent 的写入要带写入声明（所属场景、触发事件、是否人工验收），需要人工验收的由声明里的验收人确认；承诺、确认等门不经 MCP 与 `tkos-world` 命令行：由本人用 `tkos-gate` 记，或你在对话里确认后由你的 Agent 按你登记的委托用 `tkos-gate` 代记（第十一节），或由天枢在委托范围内代记。
- 凭证只放在自己电脑上：不贴群、不写进配置文件、不提交到任何仓库。过期或怀疑泄漏时找管理员重发。
- 本人凭证收到后，存进密码管理器之类只有你能打开的地方。不要存成文件，也不要放进环境变量或 Codex、Claude Code 的配置：本机的 Agent 读得到这些地方（ADR-0014）。

## 二、安装（一次）

需要 Python 3.12 或更高，以及能看到 ExampleOrg 组织私有仓库的 GitHub 账号（先 `gh auth login`）。装进单独的虚拟环境，不碰系统 Python：

```sh
mkdir -p ~/.tkos-world && cd ~/.tkos-world
gh release download v0.7.1 -R example-org/tkos-ontology-runtime -p tkos_memory_service-0.7.1-py3-none-any.whl
python3 -m venv venv
venv/bin/pip install './tkos_memory_service-0.7.1-py3-none-any.whl[mcp]'
venv/bin/tkos-world --help
```

`[mcp]` 带上 MCP 依赖；只用命令行可以省掉。包里还有服务端组件（API、Worker 等），装上但用不到，忽略即可。装好、接上（第三、四节）以后，升级不用再下 wheel，跑 `tkos-world update`（第十节）。

## 三、放好凭证

把 Agent 凭证存成只有自己可读的文件，用时从文件读进环境变量。先把下面这段粘进终端回车，它会停下来等你；再去复制凭证，回到终端粘贴、回车（输入不显示）。不要先复制凭证再复制命令：复制命令会把剪贴板里的凭证冲掉，文件里存下的就是命令本身。

```sh
umask 077
read -rs 'T?粘贴 Agent 凭证后回车（不显示）: ' && printf '%s' "$T" > ~/.tkos-world/agent.token && unset T && echo
grep -q pbpaste ~/.tkos-world/agent.token && echo "❌ 存成了命令文字，重来" || echo "✅ 已存好"
```

这是 zsh 的写法（macOS 默认 shell）；bash 写成 `read -rsp '粘贴 Agent 凭证后回车（不显示）: ' T`。

本人凭证**不存文件**（见第一节）。以前照旧版说明存过 `~/.tkos-world/token` 的，删掉这个文件，再把 shell 配置里读它的那一行改成下面的写法。

在 `~/.zshrc`（或你用的 shell 配置）里加：

```sh
export PATH="$HOME/.tkos-world/venv/bin:$PATH"
export TKOS_WORLD_API_URL="https://world.example.com"
export TKOS_WORLD_CONTRACT_VERSION="auto"
export TKOS_WORLD_AGENT_TOKEN="$(cat ~/.tkos-world/agent.token)"   # MCP 用
export TKOS_WORLD_TOKEN="$TKOS_WORLD_AGENT_TOKEN"                  # 命令行用，也是 Agent 的凭证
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

不在这里：门动作（承诺、确认、复盘确认、登记委托），由本人用 `tkos-gate` 记，或你在对话里确认后由你的 Agent 用 `tkos-gate` 代记（第十一节）；指派、建对象、建关系、关注标记、问题的承接与处置、代记，这些只走 HTTP（本人记，或经委托代记）。本机治理工作台目前只办理 Method 的人工动作，不含 world。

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

仓库里的 [`skills/tkos-world-daily/`](../skills/tkos-world-daily/SKILL.md) 是一个 skill：每天从你本机 Codex、Claude Code 的会话里整理出当天的工作进展，按你负责的 Mission 或目标写进业务世界——先记一条外部事件，再写一条引用它的状态快照，都记在你的 Agent 名下、读侧标为未经确认。它只用上面接好的 MCP，不需要另外的凭证。

- 装：跑一次 `tkos-world update`（第十节），它把这个 skill 装进 `~/.agents/skills/`（Codex）与 `~/.claude/skills/`（Claude Code），重启。
- 先手动跑一次：Codex 里说 `$tkos-world-daily`，Claude Code 里输入 `/tkos-world-daily`。第一次它会先问你是谁，再按名字找你负责的 Mission 或目标，帮你建 `~/.tkos-world/daily.json`（你的名字、principal id、要写的对象），你确认后才写，最后汇报事件与快照的 id。你名下还没有对象时（例如你是单元成员），它会请你给出要写的对象 id 和你的 principal id，这两个找管理员要。
- 定时：每个工作日 20:30 跑一次，Codex 桌面版在 **Scheduled** 里建，Claude Code 桌面版在 **Routines** 里建。定时运行没人点批准，桌面应用也不读 `~/.zshrc`，所以先要把凭证改成从文件读、把用到的六个工具预先放行，步骤见 [`references/scheduling.md`](../skills/tkos-world-daily/references/scheduling.md)。
- 会议：本机有 `lark-cli` 并以用户身份登录时，它会读当天开过的会的妙记，把会上定下的进展写进对应目标的日进展，并在汇报里列出参加过的会。它不记会议事件：会议事件统一由天枢写，主持人或创建人在天枢整卡确认后，天枢记一条整场会议事件（2026-10-20 定）。
- 写什么：只写工作事实，长内容给链接；不碰凭证，不做承诺、确认、指派与建对象。快照写了不能改，写错了用新快照更正。

## 九、在对话框里直接用本体：`/tkos-world`（可选）

[`skills/tkos-world/`](../skills/tkos-world/SKILL.md) 是一个通用入口：装好后，在 Claude Code 里输入 `/tkos-world` 加一句话，Codex 里输入 `/tkos-world` 或 `$tkos-world` 加一句话，例如「/tkos-world 我负责的 Mission 现在怎样」「/tkos-world E&O 10 月目标为什么定成这样」「/tkos-world 记一下：今天和王五对齐了验收口径」。它用上面接好的 MCP 找对象、取上下文，回答时标出处，本体里没有的直接说没有；要记一件事时先把草稿给你看，同意后记一条外部事件。承诺、确认、指派与建对象照旧不在这里做。装法同第八节：`tkos-world update` 一起装上，重启。

## 十、更新：`tkos-world update`

命令行、MCP 与两个 skill（第八、九节）一起更新，从你连的 world 服务取它正在跑的那个版本：

```sh
~/.tkos-world/venv/bin/tkos-world update
```

- 地址取 `TKOS_WORLD_API_URL`；凭证依次取 `TKOS_WORLD_TOKEN`、`TKOS_WORLD_AGENT_TOKEN`、`~/.tkos-world/agent.token`，只用来下载，不打印。
- 本机版本和服务端不同，就装进 `~/.tkos-world/venv`（原来装了 `[mcp]` 的照旧带上）；相同就只同步 skill。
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

world-02 的各 scope 已于 2026-10-15 10:25 原地升级到 tkos.world/0.3：对象、id 与历史都不变，但从那一刻起写入一律要带 0.3，还按 0.2 写的会被拒。为此 MCP 与命令行多认一个取值 `TKOS_WORLD_CONTRACT_VERSION=auto`：按 scope 里对象绑定的版本声明，升级前是 0.2，升级后是 0.3（MCP 在启动时认一次，命令行每次写入前认一次）。

1. 还没切的：跑 `tkos-world update` 装上 0.7.0（支持 0.3 的版本），再把第三节 `~/.zshrc` 与第四节 MCP 配置里的 `TKOS_WORLD_CONTRACT_VERSION` 都改成 `auto`（定时任务的配置见 `scheduling.md`），彻底重启 Codex 与 Claude Code。旧版本不认 `auto`，所以一定先 `update`。
2. 写入报 `PROTOCOL_…` 的：MCP 或命令行还按 0.2 写，照第 1 步改成 `auto` 再重启。0.7.0 的 MCP 启动时还会自检：配置里放的是人的凭证（不是 Agent 的）就拒绝启动，换成 Agent 的凭证。

0.3 里你会看到的变化：Task、Mission 由负责人本人确认完成，Activity 交付即关闭，没有「已交付」「调整中」；升级时停在这两个状态的对象，生命周期会带 `upgraded_from` 写明升级前的状态。两个 skill 都认得这些，说明见 [MCP 说明的「选 0.3」](world-mcp-codex.md#选-03)。

## 十一、记门：在对话里确认，或自己用 `tkos-gate`

承诺、确认、复盘确认、登记与撤销委托这些门，由你本人定。`tkos-world update` 会一起装上 `tkos-gate`（v0.8.0 起，代记从 v0.8.1 起）。有两种记法。

### 让你的 Agent 代你记（对话里确认）

先把「门」这一族委托给你的 Agent。只做一次，到期前再续：

```sh
tkos-gate delegate --to <你的 Agent 的主体 id> --families gate --domains <你负责的分区 id，逗号分隔> --until <到期时刻，例如 2027-01-18T23:59:59+08:00>
```

- 登记委托只能你本人记：这一行在你自己的终端里运行，粘贴你本人的凭证。主体 id 与分区 id 找管理员要（重签凭证时会一起给）。用 Codex 和 Claude Code 两个 Agent 的，两个都委托。
- 之后在 Codex 或 Claude Code 里用 `/tkos-world` 问「有哪些门等我记」：Agent 讲清是哪道门、认的是哪一版内容，问你；你回「确认」，或「退回」加理由，它就用它自己的凭证替你记上。
- 记录上写明：是 Agent 代你记的，你在哪次对话里、几点确认的。决定权按你算，你可以撤回。
- 它只认你在那一轮明说的确认，一句确认只记一道门；定时任务里不代记。
- 确认的凭据是 Agent 自己记下的对话。不放心就别委托，用下面的办法自己记；撤销委托：`tkos-gate revoke-delegation <登记事件 id>`。

### 自己记（终端里粘贴凭证）

`tkos-gate` 不带 `--for` 时只给人用：

- **只在你自己的终端里运行。** 每次按提示粘贴**你本人**的凭证（不显示）。它不读文件、不读环境变量，也不用 Agent 的凭证；粘贴的是 Agent 的凭证或只读凭证，它会说明原因后停下。
- **先看后写。** 它先列出要记的内容和服务端预检的结果，你输入 y 才写；最后打印事件 id 与回执 id。
- **可以让 Agent 帮你准备。** 没有委托时，`/tkos-world` 会列出门、讲清内容，给你一整行命令，你复制到终端运行。Agent 不能替你跑这种不带 `--for` 的命令。

Mac：

```sh
tkos-gate list                                    # 等我记的门；能记的每一道都给出命令
tkos-gate show <对象 id>                           # 看清内容
tkos-gate confirm <对象 id>@<版本> --accept         # 确认；退回用 --return --note <理由>
tkos-gate commit <对象 id>@<版本>                   # 承诺周期目标或 Mission
```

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

中断了就重跑同一条命令：记下的请求（`~/.tkos-world/gate-state.json`，不含凭证）会原样重发，不会重复记。

