# 会议：从妙记起草会议事件

一场会一条外部事件，记的是定了什么、谁负责、下一道门是什么，不是纪要本身：纪要留在飞书，事件里给链接。会议事件挂在本人负责的对象上，下次有人对那个对象取上下文，就能在「发生了什么」里看到这场会的决定。本人看过草稿才写；定时运行不写会议事件。

和 [payloads.md](payloads.md) 一样：引用写成 `<对象 id>@<版本>`，版本取 `world_get_object` 返回 `business` 组里的 `version`（修订序号），不是 `object_version`；时刻带时区；不要给 `idempotency_key`。

## 1. 找今天开过的会

```bash
lark-cli vc +search --start <日期> --end <日期> --format json --as user 2>/dev/null
lark-cli minutes +search --owner-ids me --start <日期> --end <日期> --format json --as user 2>/dev/null
```

- 日期写 `YYYY-MM-DD`；`--end` 写同一天就是到当天 23:59。
- 第一条列今天已结束的视频会议；第二条列你自己录的妙记，线下会的录音也在这里。同一场会常有两份录音（组织者的和你自己的），按开始时间重叠合并成一场；读内容优先用你自己那份，权限一定有。几十秒的尾巴录音并进同一场会，或忽略。
- 进度行走 stderr，要丢掉（`2>/dev/null`），不然 JSON 解析不了。
- 没有 `lark-cli`、用户身份没登录、或命令报缺权限：跳过会议这一步，汇报里写一句。不要为此申请授权或改权限。

## 2. 读摘要

```bash
lark-cli vc +detail --meeting-ids <id1>,<id2> --as user --format json 2>/dev/null
lark-cli minutes +detail --as user --minute-tokens <token1>,<token2> --summary --todo --format json 2>/dev/null
```

- `vc +detail` 给起止时间和 `minute_token`；`minutes +detail` 只要 `--summary --todo`，不要 `--transcript`（它往当前目录写文件）。总结拿不准、要确认谁负责时，才读逐字稿核对那一段。
- 妙记链接是 `https://<飞书域名>/minutes/<minute_token>`，搜索结果里的 `app_link` 就是它。

## 3. 定主体

- 能挂的对象：配置里的目标对象，加上本人负责的其他对象——对候选 `world_get_object`，`identity` 里的责任人是本人才算，例如本人承诺过的周期目标。
- 一场会里和这些对象有关的决定写成一条事件：`subject_refs` 列出全部相关对象，`scene` 是最主要的那个。
- 会上的决定和本人的对象都对不上（别人的 Mission、还没建进本体的对象）：不写，汇报里单列「没有可挂的对象」。这个清单就是建模的待办。
- 一场会只牵涉一个对象的一件小事，也照常记一条，不要并进日进展里完事。

## 4. 起草、确认

内容的写法：

- 第一行固定 `【会议】<主题> <YYYY-MM-DD HH:MM>`，用来查重。
- 然后分三段：定了什么（结论、确认的方向）；谁负责什么、到什么时候（会上点了名的）；下一道门或待办（要承诺、确认、评审的）。只写和主体对象有关的，别的域的决定不写。
- 每条一句话。AI 总结是起草的材料，不是载荷：不照搬它的分级标题，不出现「说话人 2」——认不出是谁就写「会上」。
- `artifacts` 放妙记链接；有智能纪要文档也加上。
- `occurred_at` 是会议开始时刻。

本人在场：把每场会的草稿（主体、时刻、内容）列给本人看，他说可以再写，改了就按改的写。定时运行：不写会议事件。会上定下的、算得上进展或突破的结论（例如定了方向、打通了、推翻了原判断），按 SKILL.md 第 2 步的写法写进对应目标对象的日进展，一条一句话，不写「参加了某会」，也不带时间点；只是开了会、还没有结论的不写。参加过哪些会只写进汇报：「N 场会待本人确认」，逐场列主题与妙记链接。试点一周后再定要不要让本人自己录的会直接写。

## 5. 查重与写入

写前对每个主体 `world_get_events`（`since` 为当天 00:00，带时区）：已有事件的 `artifacts` 含同一个妙记链接，或 `content.text` 以同一个 `【会议】<主题>` 开头，就是记过了，跳过。

<!-- validate: record_event -->
```json
{
  "category": "meeting",
  "subject_refs": ["b4e12011-3582-408c-b805-d7e1373e18d5@2", "78f375bd-2e07-48c4-9107-9420f1ed38c2@3"],
  "occurred_at": "2026-10-12T17:06:00+08:00",
  "content": {
    "text": "【会议】上下文系统架构与建设方向讨论 2026-10-12 17:06\n\n定了什么：\n- 上下文系统是服务全企业的运行底座，不是某个 Agent 的工具；只做读写和权限没有壁垒\n- 先定它在 TKOS 终局里的位置与价值，再排二期优先级；现有可跑通版本的工作照常推进\n\n谁负责：\n- 李四牵头梳理它与其他系统的交互全景，张三参与，与赵六对齐\n\n下一道门：\n- 全景对齐后，10 月目标里的「架构 V1」按它修订再承诺",
    "artifacts": ["https://example.feishu.cn/minutes/obcexample000000000000000"]
  },
  "declaration": {
    "scene": "b4e12011-3582-408c-b805-d7e1373e18d5@2",
    "trigger": "张三确认后记录（tkos-world-daily 会议）",
    "human_acceptance": {"required": false}
  }
}
```

- `category` 固定 `meeting`；本人明确说这场是评审、要记成评审的，用 `review`。
- 返回的 `event_id` 记下：当天写这个对象的日进展快照时，`source_event_refs` 一并列上。
- 记错了不能改，再记一条 `correction` 指向它，模板在 tkos-world skill 里。
