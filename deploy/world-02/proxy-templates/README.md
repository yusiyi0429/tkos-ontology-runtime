# 代录模板（proxy.py 用）

从 2026-10 已做过的代录抽出来的载荷形状：Mission 建对象、周期目标改正式块里的组件、周期目标改标题、Mission 改挂 `goal_ref`、Task 全景（执行计划）、长期目标改版。正文与 id 一律写成 `<填：…>`，`proxy.py` 见到没换掉的占位就拒绝。真名不写进模板，也不写进仓库。

## 共通的规则

- **引用**：`<对象 id>@<版本号>` 的版本号取 `business.version`（修订序号），不取 `business.object_version`（并发版本；门、开始、交付这类动作不出修订也会让它加一，写进引用会被 422 拒绝，#149）。`proxy.py … version <对象 id>` 会给出该写的引用。
- **合并修订**按组件 id 合并：给出的 id 已有就换掉那一条，没有就新增，`{"id": "…", "removed": true}` 删掉那一条。块里的 `text`、`refs`、`artifacts` 给出就整体替换。补丁只写要改的，其余不动。
- **草稿与已确认**：Mission、周期目标、长期目标都有门。还没有正式内容（草稿）时，正式块与正式属性可以直接修订；有了正式内容以后，正式块只能由本人走一轮改（`gate.py commit` 带候选），代录不做。活动块（Mission 的 `execution_plan`）随时可以直接修订。
  - Mission：正式块 `definition`、`mission_plan`，正式属性 `title`、`goal_ref`；活动块 `execution_plan`。
  - 周期目标：正式块 `alignment`、`target`，正式属性 `title`、`period`、`goal_ref`、`review_ref`。
  - 长期目标：正式块 `alignment`、`target`，正式属性 `title`、`scope`、`horizon`、`parent_ref`、`goal_ref`。
- **写入身份**：写入用专用的代录身份（只在公司域持 CEO，要代录的单元分区各持 VERIFIER，见 `../README.md` 第 16 节），记在它名下；代录说明以代录人自己的人身份（现为 `eo-dri`）记，`--for` 写替谁录。门永远不代录。

## mission-create.json：建 Mission

`proxy.py … create Mission --domain <周期目标所在的域键> --payload mission-create.json --source "<谁 几号几点 飞书>" --for <同事>`

- `goal_ref`：所属周期目标，钉到 `business.version`。是否钉最新版由本人定（10/12 的两个 Method Mission 先钉第 1 版，后来按本人要求改挂）。
- `definition` 的组件 id：`contribution`、`outcome`（战役结果，只有一条）、`ac-1`、`ac-2`…（验收标准，按原文条数编号）、`time-boundary`、`scope-boundary`。
- `mission_plan` 的组件 id：`core-path`、`trade-off-1`…、`dependency-1`…、`milestone-1`…，按原文条数编号。
- 原文没有的组件整条删掉，不留空字符串。
- **建完以后本人还要做的**：
  - 指派 Mission Owner：只有所属周期目标的 DRI（在该域持 DOMAIN_DRI）能指派，代录身份不能，要请 DRI 本人指派（10/12 实测，不是该单元 DRI 的人被拒 403）。`proxy.py assign` 会先读周期目标的责任人并提示。
  - 承诺（立项）：Mission Owner 本人（`gate.py commit`）。
  - 确认（成立）：所在单元的 DRI（`gate.py confirm`）。

## period-goal-revise-component.json：改周期目标正式块里的一条组件

`proxy.py … revise <周期目标 id> --base <business.version> --payload period-goal-revise-component.json --source "…" --for <同事>`

- 只给要换的那一条：`id`、`type` 照对象当前的那一条抄（`version` 能看到），`text` 换成本人的原文。其余组件不动。
- 只在草稿期可以直接改（见上）。
- **改完以后**：承诺是单元 DRI 本人，确认是 CEO 本人或天枢按委托代记。代录不做门。

## period-goal-revise-title.json：改周期目标的标题

`proxy.py … revise <周期目标 id> --base <business.version> --payload period-goal-revise-title.json --source "…" --for <同事>`

- 标题是正式属性，草稿期可以直接改。挂在它下面的 Mission 的 `goal_ref` 不会跟着动；要改挂，用下一份模板，并先问本人。

## mission-repin-goal.json：Mission 改挂到周期目标的新版本

`proxy.py … revise <Mission id> --base <Mission 的 business.version> --payload mission-repin-goal.json --source "…" --for <同事>`

- `goal_ref` 是 Mission 的正式属性，只在 Mission 还是草稿时可以直接改挂。
- 一个 Mission 一条命令；改挂会让 Mission 出新版本，`--base` 填改挂前的版本。

## mission-task-landscape.json：Task 全景写进 Mission 的执行计划

`proxy.py … revise <Mission id> --base <business.version> --payload mission-task-landscape.json --source "…" --for <同事>`

- `execution_plan` 是活动块，Mission 确认前后都能直接修订。
- 每个 Task 一条 `plan_item`，id 按本人原文的编号写 `t01`、`t02`…，接着已有的编号；同一个 id 就是改那一条。
- `attributes.responsible` 写 Task DRI 的主体 id（`ids.json` 的 `principal_id`）；`expected_output`、`quality_standard` 照原文，原文没有就删掉这个属性。
- 这里只写计划条目，不建 Task 对象。

## long-term-goal-revise.json：长期目标改版

`proxy.py … revise <长期目标 id> --base <business.version> --payload long-term-goal-revise.json --source "…" --for <同事>`

- `target` 的组件 id：`outcome`（目标结果）、`success-1`…（成功标准）、`realization`（实现逻辑）。只给要换的。
- 时间范围是属性 `horizon`，要改就在补丁顶层加 `"horizon": "…"`。
- 只在草稿期可以直接改。确认是 CEO 本人或天枢按委托代记；长期目标的门不在 `gate.py` 里。
