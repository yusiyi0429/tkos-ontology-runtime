# 建配置（没有 `daily.json` 时）

工具读不出「我是谁」，所以先问。

1. 问一次本人的名字。提示里已经给了名字、要写的对象 id 或 principal id 的，直接用，不再问。
2. 按名字找本人负责的对象，依次找：本月的 Mission（`world_list_objects`，`type` 为 `Mission`，`period` 为本月 `YYYY-MM`），没有就找本月的周期目标（`type` 为 `PeriodGoal`），再没有就找责任单元（`type` 为 `ResponsibilityUnit`）。对候选逐个 `world_get_object`，看 `identity` 里的责任人是不是本人；找到的列给本人，确认写哪几个。
3. 找不到本人负责的对象（例如本人是单元成员、责任人是别人）：直说没找到，请本人给出要写的对象 id 和自己的 principal id（管理员那里有）。不要按会话内容把别人负责的对象推荐给本人。
4. 本人给的对象 id 先 `world_get_object` 核对存在。`person.principal_id` 取责任人里本人的 principal id，本人给了就用给的；`person.name` 用本人的名字。
5. 问一次要不要只读某些目录下的会话：本机还有个人项目、其他公司的项目，不想让日进展读到的，请本人说出做公司任务的那些目录，照着写进 `session_dirs`；在别处开的工作树、Codex 应用里新开对话的目录（例如 `~/.codex/worktrees`、`~/Documents/Codex`）里也做公司任务的，一并写上。告诉本人：写了以后，别的目录里的会话就不读了，哪怕和公司任务有关。不需要就不写。
6. 写好文件，给本人看一眼内容。
