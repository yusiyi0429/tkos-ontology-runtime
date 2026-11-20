---
name: world-daily
description: 把今天的工作进展写进 tkos.world 本体（world）：按你负责的 Mission 或目标记日进展事件、写状态快照。用于每日定时任务，或用户说「写今天的进展」「把日进展写进本体」「同步今天的进展」「设一个每天写进展的定时任务」、要把日进展切换到本机采集或退回时。
---

# 每日进展写进本体（world-daily）

一次运行先由第 0 步脚本给出的 `mode` 定走哪条路。`write`（没有 `capture_switch`，包括其他所有同事）：收集今天的进展，包括今天开过的会上定下的结论 → 对每个目标对象按四段记一条外部事件，有新增的再写一条引用它的状态快照 → 汇报写了什么。`check_only`（本人已切换到本机采集）：会话里的进展由本机采集逐条记进 world，日进展不再从会话提；飞书、`extra_sources` 和会上的结论采集接不住，照旧记成事件；日终快照按当天进 world 的事件写；再查采集的漏。会议事件由天枢写，本 skill 不记（2026-10-20 定）。写入只用插件 world 连接的 `world_*` 工具。事件和快照记在这条连接登录的本人名下（一人一枚人凭证）。快照读侧都标为未经确认。

载荷模板在 [references/payloads.md](references/payloads.md)，写入前先读它。会议怎么找、会上的结论怎么并进日进展，在 [references/meetings.md](references/meetings.md)。设定时任务看 [references/scheduling.md](references/scheduling.md)。

## 不做的事

- 不碰凭证。凭证只由插件连接的登录提供：不读取、不打印、不复制 `agent.token`；事件与快照里不出现任何凭证、密码、token。
- 只记外部事件、写状态快照。不做承诺、确认这些门，不指派、不建对象、不修订对象、不记开始与交付、不提出问题。
- 不记确认完成、重开，也不记验收，写进展时也不建议本人去补记这些。scope 升级到 tkos.world/0.3 以后，Task、Mission 的完成只由对象 DRI 本人确认，Activity 交付即关闭，没有「待验收」；进展里照实写事实，例如「交付了什么，待 DRI 确认完成」。
- 不记会议事件（`category: meeting`）。会议事件统一由天枢写：主持人或创建人在天枢整卡确认后，天枢记一条整场会议事件（2026-10-20 定）。会上定下的进展照常写进日进展，见 meetings.md。
- 不自己判断本人切没切换到本机采集：走哪条路只认第 0 步脚本输出的 `mode`，不看持续来源有没有启用，也不凭会话或记录推断。`capture_switch` 只在本人当时明确同意切换后才写进 `daily.json`（见 [切换到本机采集](references/switch-to-capture.md)），建配置时不顺手加。`mode` 为 `check_only` 时不从会话提进展写事件或快照，会话只用来列采集没盖到的缺口。
- 日进展只写配置里列出的目标对象。只写工作事实。和工作无关的内容不写；不整段照抄会话或聊天原文，长内容给链接；不写别人的私事。
- 不编造。会话和资料里没有的进展不写；拿不准归哪个目标的，不写。

## 收集范围

日进展只写公司工作的进展（方法侧 2026-10-22 的写法）：

- **纳入**：当天实际开展、且和配置里列明的本人负责的公司经营目标、Mission 及其相关 Task 直接相关的工作，包括围绕这些任务开展的分析、讨论、会议协作、文档或代码产出、验证与问题处理。会话里没有直接提到目标或 Mission 的名字，只要能明确判断和这些任务有关，也纳入。
- **不纳入**：和这些公司任务没有直接关系的个人项目、其他公司的项目、其他团队独立开展且和本人负责的任务无关的项目，以及和公司任务无关的学习与练习。
- **怎么判**：按工作内容和公司任务的实际关联判，不按会话在哪个工具（Codex、Claude Code 等）、哪个本机目录。判断不了和公司任务有没有关联的，不写进日进展。

配置里的 `session_dirs` 只决定读哪些目录下的会话（见「配置」），不决定算不算进展：读到的会话照样按上面三条判，没读到的会话里的工作这次就收不到。

## 配置

`~/.tkos-world/daily.json`（Windows 是 `%USERPROFILE%\.tkos-world\daily.json`）：

```json
{
  "person": {"name": "张三", "principal_id": "<本人的 principal id>"},
  "work_calendar": "cn",
  "targets": [
    {"object_id": "<Mission 或目标的对象 id>", "title": "<标题，方便人看>"}
  ],
  "feishu_open_id": "<可选：本人的飞书 open_id，读飞书时用>",
  "extra_sources": ["<可选：别的本地来源，例如「读 ~/日报/今天.md」>"]
}
```

不想让日进展读到某些会话的（例如本机还有个人项目、其他公司的项目），可以另加一项 `"session_dirs": ["~/TKOS", "~/work/tkos-*"]`：只读工作目录在这些目录或其子目录下的会话，条目可以用 `*`、`?` 通配；不写就读本机当天的全部会话。收集脚本自己读这一项。目录只缩小读取的范围，算不算进展仍按「收集范围」判；公司任务的工作也散在别的目录里的，那些目录要一并写上，否则读不到。目录照本人说的写，不要自己猜。它在 skill 目录外，插件更新换 skill 时不会冲掉；不要改脚本来过滤。

`work_calendar` 不写时是 `cn`：按中国法定节假日与调休选工作日。本人国内放假也照常工作的，用 `"work_calendar": "weekdays"`：保留周一至周五的记录与补写，忽略国内放假和周末调休。**已经在 `~/.tkos-world/daily.json` 里写了 `"work_calendar": "weekdays"` 的人，升级技能时保留这一项。** 明确指定日期的补写始终优先，即使那天是假日或周末也照写。日历来源、字段和定时安排见 [references/scheduling.md](references/scheduling.md#日历与触发频率)。

`capture_switch` 是可选的切换状态：本人已切换到本机采集时才有，形状和写入流程见 [切换到本机采集](references/switch-to-capture.md)。没有它就是 `write`，照常写日进展；写了但形状不对，第 0 步的脚本报错停下，不会当作没切换。

提示里写了「定时运行」就是定时任务在跑，没人可问；否则当作本人在场。

没有这个文件时先建，要和本人确认；定时运行时什么都不写，汇报「缺 ~/.tkos-world/daily.json，请先手动运行一次」。

## 每次运行

### 0. 定下写哪一天，走哪条路

- 没有 `~/.tkos-world/daily.json` 时选日会失败：定时运行照「配置」一节汇报，什么都不写；本人在场就现在去读 [references/setup.md](references/setup.md)，照它建好配置，再从这里往下做。
- 本人提出要切换到本机采集，或明确要求退回写日报：不跑下面的选日，现在去读 [references/switch-to-capture.md](references/switch-to-capture.md)，照它做。
- 先找 Python，下文写作 `<python>`：
  - macOS：`~/.tkos-world/venv/bin/python`，没有就用 `python3`。
  - Windows（PowerShell）：`"$env:USERPROFILE\.tkos-world\venv\Scripts\python.exe"`，没有就用 `py -3`；运行时前面加 `&`。
  - 都没有就停下，汇报「world-daily（写日报、日终快照与查漏）都要 Python；没有就先用 world-record 在对话里记」。已切换的人也要先跑下面的选日脚本才知道走哪条路，所以也停在这里；这时本机采集的三项查漏（后台轮的失败、Codex 的采集钩子没在跑、这台机器为什么不采集）都报不出来，汇报里写明。
- 再用 `<python>` 运行 `<skill 目录>/scripts/collect_sessions.py --select-dates`，读取返回的 JSON；此模式调用 `scripts/select_dates.py`，按本机日期与 `daily.json` 的 `work_calendar` 选日，并按 `capture_switch` 给出 `mode`。这一步只选日期和走哪条路，不收集会话、不写文件；失败就停下汇报（`capture_switch` 写错了也在这里报错，不会当作没切换），收集与写入都留到选日成功后。
- `mode` 只认脚本的输出，不自己判断，也不看持续来源有没有启用。`check_only`：`daily.json` 里有合法的 `capture_switch`，本人已切换到本机采集，走「已切换的人」，不做第 1 到 4 步（那一路要用的小步在那里点名）。`write`：没有 `capture_switch`，包括其他所有同事，照常做第 1 到 4 步写日进展。
- 本人指定了日期（「补写 10 月 8 日的进展」），给脚本加 `--date 2026-10-08`：只处理返回的 `date`，不受节假日过滤，也不自动补别的日期；`mode` 照样按配置给出，不看那天是哪天。
- 否则 `date` 为 `null` 表示按本人的日历今天休息，只汇报跳过，不收集、不写入，两条路都一样。`date` 不为空时，`check_only` 只处理 `date` 这一天，不看 `previous_workday`；`write` 先检查返回的 `previous_workday`，再写 `date`；上一个工作日可以跨长假、跨年，不自行按星期或限制回看天数。
  1. 查 `previous_workday` 写过没有：对第一个目标 `world_get_events`，`since` 为那天 00:00，找 `【日进展】<姓名> <那天日期>`。没写过，就先补写那天；写过了不补。调休周末也按日历处理，例如 `cn` 的 2026-10-12 补 10-10，10-08 补 09-30；`weekdays` 的 10-08 仍补 10-07。
  2. 再写今天。只有现在早于 12:00、而上一个工作日这次要补写（补写时有没有进展都算）时，这次不写今天：今天的事多半还在后头，现在写了，明天再跑时今天已算写过、不会再补，后来的进展就丢了。留给晚上的运行或明天的补写，汇报里说一句。
  3. 只补这一个工作日。连着漏了几天的，更早的请本人点名补写。
- 补写的那天和今天各走一遍第 1 到 3 步，先补写，第 4 步一起汇报、按天分开列；每一天只有真实业务新增才记事件和必要快照；无新增不记，已写过的以「补充」再写，定时运行不问人。后面各步里的「今天」都指正在写的这一天。写的不是今天时：收集会话加 `--date <那天>`，读飞书的 `--start`、`--end` 取那天 00:00 与 23:59，`world_get_state` 采用资料已核的事实截至时刻；事件与快照保留来源实际时刻，未知时形成待核事项。
- 选好日期后，按 `mode` 现在去读那一路的文件，照它做（`date` 为 `null` 时不用读）：
  - `write`：[references/write.md](references/write.md)，第 1 到 4 步。
  - `check_only`：[references/check-only.md](references/check-only.md)；它点名要用的 `write` 第 1 到 3 步的小步在 [references/write.md](references/write.md)，一并读。

## 出错怎么办

- `HTTP_UNAVAILABLE`：返回里带着 `idempotency_key`，用同一个键原样重放一次；还不行就停下汇报，不要换新键再写。
- 503 `SERVICE_BUSY`：服务忙，什么都没提交，返回里有 `retry_after_seconds`，写入另带 `idempotency_key`。等够这些秒，读原样重试，写用同一个键原样重放；仍忙就按新给的秒数再等，最多三轮，之后停下汇报，不要换新键再写。503 `EVIDENCE_UNAVAILABLE` 不是忙（证据存储或数据库不可用），没有等多久的说法：重试一次仍不行就停下汇报。
- 422 `INVALID_REQUEST`：按报错改载荷，再试一次。常见原因：空块写成了 `{"text": ""}`（应省掉这个块）；照抄的组件多了 `ref` 字段，或 `refs`、`scope` 还是读回的结构而不是字符串；时刻比写入时刻晚。
- 403：这枚凭证写不了这个对象的快照：Agent 凭证要在对象所在的域持 AGENT，本人的人凭证要本人是这个对象或它主干上某一级的责任人。事件写成了就保留，在汇报里说明，请本人找管理员。
- 404：对象 id 不对或看不到。汇报，请本人检查配置。
- 409 `VERSION_CONFLICT` 或引用被拒：对象刚出了新版本，重新 `world_get_object` 取版本号再写。
- 事件写成、快照失败：不要再记一条事件，修好快照后引用同一个 `event_id` 重写快照。
- 409 `PROTOCOL_BINDING_CONFLICT`、`PROTOCOL_NOT_SUPPORTED` 或 `PROTOCOL_WRITE_DISABLED`：连接认的契约版本和 scope 的对不上，多半是 scope 刚升级。停下，不要重试，汇报「scope 的契约版本变了」：请本人重启 Codex 或 Claude Code，让插件连接重新认 scope 的版本（见 [references/scheduling.md](references/scheduling.md)）。
- 工具不可用、world 连接连不上或要求重新登录：停下，汇报「world 插件连接不可用」，不要改 MCP 配置。
- `mode` 为 `check_only` 时 `world_app_sources_*` 不可用、报错或选择失效：按真实原因和处理人写进汇报，那一路的第 4、5 小步照做，不转去从会话提进展，不改 MCP 配置。
