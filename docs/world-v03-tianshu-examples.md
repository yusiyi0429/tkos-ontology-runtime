# tkos.world/0.3 给天枢的实测请求与返回示例

对象：天枢服务端接入本体的工程师。本文是《tkos.world/0.3 接口变化清单》（`docs/world-v03-tianshu-interface-changes.md`，下称 0.3 清单）承诺的实测示例，按天枢的接入顺序分节。第 1–11 节与 0.2 的示例（`docs/world-v02-tianshu-examples.md`）同序：第 5、6、7、11 节按 0.3 改了，其余各节的请求形状同 0.2，只是请求信封的 `contract_version` 是 `tkos.world/0.3`（说明里的「0.2 清单」指《tkos.world/0.2 接口变化清单》）；第 12、13 节是 0.3 新增的门。

**怎么生成的**：`deploy/world-02/examples.py` 在冒烟 scope 上按下面的顺序逐步真打 HTTP 接口，每一步断言返回码与关键字段，记下全部请求与返回，再脱敏渲染成本文。本文以服务提交 `27ed031`、本机隔离栈上的运行 `20261015-031907-81f9`（下文写作 `<run>`）为准；实例重建或契约改动后按 `deploy/world-02/README.md` 第 7 节后的说明重新生成。

**占位规则**：

- 同一次运行里的每个 id 按它指向什么换成占位，前后一致：`<scope>`；域 `<domain:eo>`；主体 `<principal:tianshu>`（冒号后是冒烟名单的主体键）；骨架对象 `<company>`、`<strategy>`、`<unit:eo>`；本次新建的对象按类型编号，如 `<mission-1>`、`<task-1>`、`<snapshot-1>`；事件 `<event-3>`、修订 `<revision-5>`、回执 `<receipt-2>`（事件的 `action_id` 就是产生它的回执 id）、上下文包 `<context-pack-1>`、角色指派 `<assignment:tianshu:AGENT@eo>`。引用里的 id 同样替换，例如 `<mission-1>@3#definition/m-ac1`、`event:<event-3>`。真实接口里这些位置都是 uuid。天枢执行事项的 id 在请求里是真 uuid（`todo:` 加 uuid），本文写作 `todo:<todo-uuid>`。
- 时刻是实跑时刻，格式原样：请求里按天枢的习惯写 `+08:00`，返回里服务统一给 UTC。
- 显示名一律是冒烟名单的角色名；分页游标写作 `<cursor>`，真实值是不透明字符串，原样带回即可。冒烟名单里的 `eo-owner`（显示名 E&O Mission Owner）持 OWNER 角色，按 Content Pact 这个角色叫 Mission DRI（角色码与判权不变）。
- 「身份」是这个请求带哪个主体的凭证（放在请求头里，本文不列出凭证）。天枢的请求都用天枢服务主体的凭证；人本人的请求（登记与撤销委托等）只是为了示例完整。
- 过长的返回截短了：超过 6 项的数组留前 3 项，超过 1200 字的文本留开头（取上下文一节更紧：超过 2 项留 1 项，文本留 1500 字），截掉的在原处写明「截去 N 项」或「截去 N 字」。请求都是完整的。

**各步结果**：

| 节 | 内容 | 结果 |
|-|-|-|
|  | 准备（不是天枢的调用） | 通过 |
| 1 | 列对象、按外部引用查回 | 通过 |
| 2 | 写外部引用 | 通过 |
| 3 | 每周同步：来源事件与执行状态快照 | 通过 |
| 4 | 会议事件 | 通过 |
| 5 | 代记门：周期目标与 Mission 的承诺、确认 | 通过 |
| 6 | Task 全景：天枢补计划条目的时间边界 | 通过 |
| 7 | Task：代建、指派与生命周期 | 通过 |
| 8 | 执行计划：Co-Agent 再加一条 | 通过 |
| 9 | 议题：提出、路由、承接、处置、退回形成 | 通过 |
| 10 | 取上下文 | 通过 |
| 11 | 典型错误 | 通过 |
| 12 | Task 计划确认之后的改动：确认 Task 改动、确认治理点变更 | 通过 |
| 13 | 再确认 Mission 与基线 | 通过 |
|  | 收尾：撤销委托 | 通过 |

## 天枢能改什么：以自己身份与按委托

服务判权分两步，前一步不能代替后一步：先看写入声明（契约第 9.3 节：Agent 的修订碰到正式块或正式属性，声明必须要求人工验收并写验收人，否则 422）；再看谁能改（契约第 3.2、12 节：须是这个对象或它主干上某一级的责任人，否则 403）。人工验收声明只是附加条件，不给权限。登记里只有 Activity 的责任人可以是 Agent，所以天枢以自己身份改不了别的对象的正式块，也改不了无门对象的任何内容。要改，得由对象主干上的责任人把修订族委托给天枢，天枢带 `on_behalf_of` 代他改（契约第 14 节）：代记写入不带写入声明，判权按被代的人算。

| 改什么 | 天枢以自己身份 | 按委托（代主干上的责任人） |
|-|-|-|
| 有门对象（Strategy、长期目标、周期目标、Mission）的活动块与活动属性，例如 Mission 的 `execution_plan`、`external_refs`；终态除外 | 能改：带写入声明，可以不要求人工验收；天枢要在对象所在的域持 AGENT（第 2、6、8 节） | 能改 |
| 有门对象的正式块与正式属性，例如 Mission 的 `definition`、`title` | 不能，草稿也不能：带了人工验收是 403，没带是 422 | 草稿时能改；过了草稿是 409：已承诺的先由确认人退回，有了正式内容的走门，承诺带候选、确认接受时写回（第 5 节） |
| Mission 计划 `mission_plan`（DRI 维护块） | 不能（403） | 草稿时同正式块；成立后只能代 Mission DRI 改，代 RU DRI 是 403 |
| 无门对象（责任单元、Task；Company 同理）的任何块与属性，包括 `external_refs` 和 Task 的 `plan` | 不能（403，见第 11 节「天枢改责任单元的外部引用」） | 能改，随时可改；Task 计划确认以后，删治理点或改判断人要先确认治理点变更（第 12 节） |
| 天枢自己负责的 Activity | 能改；碰正式块 `instruction` 要声明人工验收，不然 422 | — |
| 建对象 | 不能（403，见第 11 节） | 能，建对象族（第 7 节） |
| 外部事件（会议等）、状态快照 | 能写，带写入声明（第 3、4 节） | — |

- 委托不放大被代的人的权限：他不是目标主干上的责任人，代改也是 403。
- 预检时声明不全先返回 422，补全以后才看到 403；403 才是「谁能改」的答案。
- 本节不是运行生成的：各格由隔离栈测试 `tests/test_world_v03_tianshu_permissions_db.py` 经真 API 守着（Company 没有单测，判权同责任单元），Mission 计划一行另见 `tests/test_world_v03_mission_plan_db.py`。

## 准备（不是天枢的调用）

以下由人本人经 HTTP 记，只列结果，不列请求；骨架（Company、Strategy、两个责任单元）沿用冒烟 scope 已有的一套。责任单元（能力域）的外部引用由 E&O 写好：单元的 DRI 本人写，天枢只写 Mission 的（天枢改单元的是 403，见第 11 节）。

- `eo-dri`（E&O DRI）给 E&O 责任单元写能力域的外部引用 `tianshu`/`capability:05`（骨架，重跑原样再写）：`<unit:eo>`
- `ceo`（CEO）建公司级长期目标并确认：`<long-term-goal-1>`
- `eo-dri`（E&O DRI）建 E&O 长期目标，CEO 确认：`<long-term-goal-2>`
- `eo-dri`（E&O DRI）建本期周期目标（草稿，第 5 节代记承诺与确认）：`<period-goal-1>`
- `eo-dri`（E&O DRI）建 Mission（草稿）并指派 E&O Mission Owner（Mission DRI）：`<mission-1>`

## 1. 列对象、按外部引用查回

0.2 清单第十项：按外部引用查回 E&O 写好的能力域；按单元、类型、周期列 Mission；取对象的三组读投影。本次 Mission 的外部引用还没写，按它查回空列表。

**按外部引用查回责任单元：E&O 写好的能力域 `capability:05`**

`GET /v1/world/objects?external_system=tianshu&external_id=capability:05`，身份：`tianshu`（天枢服务主体）

返回 `200`：

```json
{
  "items": [
    {
      "object_id": "<unit:eo>",
      "object_type": "ResponsibilityUnit",
      "type_display_name": "责任单元",
      "category": {"id": "business_object", "display_name": "业务对象"},
      "title": "E&O",
      "version": 4,
      "revision_id": "<revision-9>",
      "object_version": 5,
      "lifecycle": null,
      "domain_id": "<domain:eo>",
      "external_refs": [{"id": "capability:05", "url": null, "system": "tianshu"}],
      "contract_version": "tkos.world/0.3"
    }
  ],
  "next_cursor": null
}
```

**列 E&O 单元本期的 Mission：按建立时刻升序分页，每页 5 条，把上一页的 `next_cursor` 原样带回取下一页；这里列出本次 Mission 所在的那一页**

`GET /v1/world/objects?unit_id=<unit:eo>&type=Mission&period=2026-10&limit=5&cursor=<cursor>`，身份：`tianshu`（天枢服务主体）

返回 `200`：

```json
{
  "items": [
    {
      "object_id": "<mission-1>",
      "object_type": "Mission",
      "type_display_name": "Mission",
      "category": {"id": "business_object", "display_name": "业务对象"},
      "title": "示例 <run> Mission",
      "version": 2,
      "revision_id": "<revision-15>",
      "object_version": 2,
      "lifecycle": {
        "status": "draft",
        "display_name": "草稿",
        "event_id": "<event-7>",
        "upgraded_from": null
      },
      "domain_id": "<domain:eo>",
      "external_refs": [],
      "contract_version": "tkos.world/0.3"
    }
  ],
  "next_cursor": null
}
```

**取对象：`business`、`identity`、`records` 三组**

`GET /v1/world/objects/<mission-1>`，身份：`tianshu`（天枢服务主体）

返回 `200`：

```json
{
  "object_id": "<mission-1>",
  "business": {
    "object_id": "<mission-1>",
    "object_type": "Mission",
    "type_display_name": "Mission",
    "category": {"id": "business_object", "display_name": "业务对象"},
    "candidate": false,
    "version": 2,
    "revision_id": "<revision-15>",
    "object_version": 2,
    "title": "示例 <run> Mission",
    "attributes": {
      "core_battle": false,
      "responsible": "<principal:eo-owner>",
      "external_refs": []
    },
    "relations": [
      {
        "field": "goal_ref",
        "relation": "serves",
        "value": {
          "block": null,
          "component": null,
          "object_id": "<period-goal-1>",
          "revision_id": "<revision-13>",
          "object_version": 1,
          "ref": "<period-goal-1>@1"
        }
      },
      {"field": "depends_on", "relation": "depends_on", "value": []},
      {"field": "contributes_to", "relation": "contributes_to", "value": []}
    ],
    "referenced_by": [],
    "supersedes": {
      "object_id": "<mission-1>",
      "object_version": 1,
      "revision_id": "<revision-14>",
      "block": null,
      "component": null,
      "ref": "<mission-1>@1"
    },
    "blocks": [
      {
        "id": "definition",
        "display_name": "战役定义",
        "kind": "definition",
        "class": "formal",
        "value": {
          "refs": [],
          "text": "示例：Mission 定义",
          "artifacts": [],
          "components": [
            {
              "id": "m-ac1",
              "refs": [
                {
                  "block": "target",
                  "component": "pg-ac1",
                  "object_id": "<period-goal-1>",
                  "revision_id": "<revision-13>",
                  "object_version": 1,
                  "ref": "<period-goal-1>@1#target/pg-ac1"
                }
              ],
              "text": "示例：交付可用",
              "type": "acceptance_criterion",
              "scope": null,
              "artifacts": [],
              "attributes": {},
              "ref": "<mission-1>@2#definition/m-ac1"
            }
          ]
        },
        "empty": false,
        "text": "示例：Mission 定义",
        "components": [
          {
            "id": "m-ac1",
            "refs": [
              {
                "block": "target",
                "component": "pg-ac1",
                "object_id": "<period-goal-1>",
                "revision_id": "<revision-13>",
                "object_version": 1,
                "ref": "<period-goal-1>@1#target/pg-ac1"
              }
            ],
            "text": "示例：交付可用",
            "type": "acceptance_criterion",
            "scope": null,
            "artifacts": [],
            "attributes": {},
            "ref": "<mission-1>@2#definition/m-ac1"
          }
        ],
        "ref": "<mission-1>@2#definition"
      },
      {
        "id": "mission_plan",
        "display_name": "Mission 计划",
        "kind": "definition",
        "class": "dri_maintained",
        "value": {
          "refs": [],
          "text": "",
          "artifacts": [],
          "components": [
            {
              "id": "mp-path",
              "refs": [],
              "text": "示例：核心路径",
              "type": "core_path",
              "scope": null,
              "artifacts": [],
              "attributes": {},
              "ref": "<mission-1>@2#mission_plan/mp-path"
            }
          ]
        },
        "empty": false,
        "text": "",
        "components": [
          {
            "id": "mp-path",
            "refs": [],
            "text": "示例：核心路径",
            "type": "core_path",
            "scope": null,
            "artifacts": [],
            "attributes": {},
            "ref": "<mission-1>@2#mission_plan/mp-path"
          }
        ],
        "ref": "<mission-1>@2#mission_plan"
      },
      {
        "id": "execution_plan",
        "display_name": "Task 全景",
        "kind": "plan",
        "class": "activity",
        "value": null,
        "empty": true,
        "text": "Task 全景：暂无",
        "components": [],
        "ref": "<mission-1>@2#execution_plan"
      }
    ],
    "component_ledger": [
      {
        "id": "m-ac1",
        "type": "acceptance_criterion",
        "block": "definition",
        "added_in_version": 1,
        "removed_in_version": null
      },
      {
        "id": "mp-path",
        "type": "core_path",
        "block": "mission_plan",
        "added_in_version": 1,
        "removed_in_version": null
      }
    ],
    "projection": {"id": "task_expectations", "display_name": "Task 预期结果与质量标准", "items": []},
    "formal": {"lifecycle_status": "draft", "effective_revision_id": null},
    "round": null,
    "baseline": null,
    "plan_confirmation": null,
    "pending_change": null
  },
  "identity": {
    "responsible": {
      "roles": {"human": "OWNER"},
      "source": "attribute",
      "principals": [
        {
          "principal_id": "<principal:eo-owner>",
          "principal_type": "human",
          "display_name": "E&O Mission Owner"
        }
      ]
    },
    "delegations": []
  },
  "records": {
    "lifecycle": {
      "status": "draft",
      "display_name": "草稿",
      "event_id": "<event-7>",
      "upgraded_from": null
    },
    "latest_state": null,
    "confirmed_review": null,
    "open_issues": []
  },
  "protocol": {
    "registration_status": "registered",
    "interpretation_status": "world_v0_3",
    "protocol_id": "tkos.world",
    "contract_version": "tkos.world/0.3",
    "method_profile_ref": {
      "profile_id": "urn:tkos:world",
      "revision": "0.3.0",
      "canonical_hash": "cdf2e8cee4c5b2b9a762f4cd54fd48e760a8be5ccaa64b40ac05729203ae7e7d"
    },
    "binding_version": 1,
    "record_origin": "synthetic",
    "note": "World 0.3 draft; 0.2 read in three groups, events interpreted under the contract version they were recorded with, lifecycle replayed across an in-place upgrade."
  }
}
```

**按外部引用查找本次的 Mission：还没写过这一对时 `items` 为空**

`GET /v1/world/objects?external_system=tianshu&external_id=mission:demo-<run>`，身份：`tianshu`（天枢服务主体）

返回 `200`：

```json
{"items": [], "next_cursor": null}
```


## 2. 写外部引用

0.2 清单第九项：天枢以 Agent 身份修订 Mission 的 `external_refs`，带写入声明，只改活动属性时 `human_acceptance.required` 为 false。每个写入都先以同一请求体调 `/v1/actions/prepare`，再把返回的 `expected_versions` 带回 `/v1/actions` 提交；本节列出两段，之后只列提交与出错的 prepare。

**天枢修订 Mission 的外部引用：先 prepare**

`POST /v1/actions/prepare`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_revise_object",
  "contract_version": "tkos.world/0.3",
  "target": {"object_id": "<mission-1>", "revision_id": "<revision-15>", "expected_version": 2},
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:009",
  "reason": "world-02 天枢接入示例",
  "params": {
    "payload": {"external_refs": [{"system": "tianshu", "id": "mission:demo-<run>"}]},
    "declaration": {
      "scene": "<mission-1>@2",
      "trigger": "天枢 Mission 关联本体",
      "human_acceptance": {"required": false}
    }
  }
}
```

返回 `200`：

```json
{
  "action_type": "world_revise_object",
  "auth_epoch": 5,
  "target": {"object_id": "<mission-1>", "expected_version": 2, "revision_id": "<revision-15>"},
  "expected_versions": []
}
```

**再以同一请求体（带上 prepare 返回的 `expected_versions`）提交，返回回执**

`POST /v1/actions`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_revise_object",
  "contract_version": "tkos.world/0.3",
  "target": {"object_id": "<mission-1>", "revision_id": "<revision-15>", "expected_version": 2},
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:009",
  "reason": "world-02 天枢接入示例",
  "params": {
    "payload": {"external_refs": [{"system": "tianshu", "id": "mission:demo-<run>"}]},
    "declaration": {
      "scene": "<mission-1>@2",
      "trigger": "天枢 Mission 关联本体",
      "human_acceptance": {"required": false}
    }
  }
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-9>",
  "action_type": "world_revise_object",
  "actor_id": "<principal:tianshu>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "ref": "<mission-1>@3",
    "version": 3,
    "event_id": "<event-14>",
    "domain_id": "<domain:eo>",
    "object_id": "<mission-1>",
    "declaration": {
      "scene": {
        "ref": "<mission-1>@2",
        "block": null,
        "component": null,
        "object_id": "<mission-1>",
        "revision_id": "<revision-15>",
        "object_version": 2
      },
      "trigger": "天枢 Mission 关联本体",
      "human_acceptance": {"required": false}
    },
    "revision_id": "<revision-16>",
    "contract_version": "tkos.world/0.3",
    "referenced_object_ids": ["<mission-1>", "<period-goal-1>"],
    "required_assignment_ids": ["<assignment:tianshu:AGENT@eo>"]
  },
  "object_versions": [{"object_id": "<mission-1>", "object_version": 3}],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:08.411775+00:00"
}
```

**按外部引用查回本次的 Mission**

`GET /v1/world/objects?external_system=tianshu&external_id=mission:demo-<run>`，身份：`tianshu`（天枢服务主体）

返回 `200`：

```json
{
  "items": [
    {
      "object_id": "<mission-1>",
      "object_type": "Mission",
      "type_display_name": "Mission",
      "category": {"id": "business_object", "display_name": "业务对象"},
      "title": "示例 <run> Mission",
      "version": 3,
      "revision_id": "<revision-16>",
      "object_version": 3,
      "lifecycle": {
        "status": "draft",
        "display_name": "草稿",
        "event_id": "<event-7>",
        "upgraded_from": null
      },
      "domain_id": "<domain:eo>",
      "external_refs": [{"id": "mission:demo-<run>", "url": null, "system": "tianshu"}],
      "contract_version": "tkos.world/0.3"
    }
  ],
  "next_cursor": null
}
```


## 3. 每周同步：来源事件与执行状态快照

0.2 清单第四项：先记一条外部事件作来源，再写引用它的执行状态快照。进展条目的组件 id 用天枢执行事项 id（`todo:` 加天枢的 uuid），本期条目放 `attributes.entries`，多个链接放组件的 `artifacts`；问题写成 `issues` 块里的 `issue` 组件，组件 id 用天枢 issue id。幂等键按清单的建议写。

**先记来源外部事件（`category: other`）**

`POST /v1/actions`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_record_event",
  "contract_version": "tkos.world/0.3",
  "target": null,
  "expected_versions": [],
  "idempotency_key": "tianshu:weekly-sync:<mission-1>:2026-W42",
  "reason": "world-02 天枢接入示例",
  "params": {
    "category": "other",
    "subject_refs": ["<mission-1>@3"],
    "occurred_at": "2026-10-15T11:18:08+08:00",
    "content": {"text": "天枢每周同步 2026-W42"},
    "declaration": {
      "scene": "<mission-1>@3",
      "trigger": "天枢每周同步",
      "human_acceptance": {"required": false}
    }
  }
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-10>",
  "action_type": "world_record_event",
  "actor_id": "<principal:tianshu>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "event_id": "<event-15>",
    "domain_id": "<domain:eo>",
    "declaration": {
      "scene": {
        "ref": "<mission-1>@3",
        "block": null,
        "component": null,
        "object_id": "<mission-1>",
        "revision_id": "<revision-16>",
        "object_version": 3
      },
      "trigger": "天枢每周同步",
      "human_acceptance": {"required": false}
    },
    "occurred_at": "2026-10-15T03:18:08Z",
    "subject_refs": [
      {
        "ref": "<mission-1>@3",
        "block": null,
        "component": null,
        "object_id": "<mission-1>",
        "revision_id": "<revision-16>",
        "object_version": 3
      }
    ],
    "contract_version": "tkos.world/0.3",
    "referenced_object_ids": ["<mission-1>"],
    "required_assignment_ids": []
  },
  "object_versions": [],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:08.464021+00:00"
}
```

**再写执行状态快照，`source_event_refs` 引用上一步的事件**

`POST /v1/actions`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_refresh_state",
  "contract_version": "tkos.world/0.3",
  "target": null,
  "expected_versions": [],
  "idempotency_key": "tianshu:weekly:<mission-1>:2026-W42",
  "reason": "world-02 天枢接入示例",
  "params": {
    "declaration": {
      "scene": "<mission-1>@3",
      "trigger": "天枢每周同步",
      "human_acceptance": {"required": false}
    },
    "payload": {
      "title": "示例 <run> 执行状态 2026-W42",
      "subject_ref": "<mission-1>@3",
      "as_of": "2026-10-15T11:18:38+08:00",
      "period": "2026-10",
      "payload_type": "execution_state",
      "source_event_refs": ["event:<event-15>"],
      "blocks": {
        "progress": {
          "components": [
            {
              "id": "todo:<todo-uuid>",
              "type": "progress_item",
              "text": "接入 0.2 的本周进展",
              "artifacts": [
                "https://example.com/tianshu/todo/1",
                "https://example.com/tianshu/pr/1"
              ],
              "attributes": {
                "principal_id": "<principal:eo-owner>",
                "principal_name": "E&O Mission Owner",
                "external_status": "进行中",
                "entries": [
                  {
                    "at": "2026-10-13T11:19:08+08:00",
                    "source": "web",
                    "text": "对齐 0.2 接口变化清单"
                  },
                  {
                    "at": "2026-10-14T11:19:08+08:00",
                    "source": "github",
                    "text": "提交接入改动",
                    "url": "https://example.com/tianshu/pr/1"
                  }
                ]
              }
            }
          ]
        },
        "issues": {
          "components": [
            {
              "id": "issue:demo-<run>-1",
              "type": "issue",
              "text": "每周同步里发现的问题",
              "attributes": {
                "core_question": "天枢里的指派要不要同步成本体的 Task 指派？",
                "responsible_hint": "<principal:eo-owner>"
              }
            }
          ]
        },
        "materials": {"artifacts": ["https://example.com/tianshu/weekly/1"]}
      }
    }
  }
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-11>",
  "action_type": "world_refresh_state",
  "actor_id": "<principal:tianshu>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "ref": "<snapshot-1>@1",
    "as_of": "2026-10-15T03:18:38Z",
    "version": 1,
    "event_id": "<event-16>",
    "domain_id": "<domain:eo>",
    "generator": "<principal:tianshu>",
    "object_id": "<snapshot-1>",
    "declaration": {
      "scene": {
        "ref": "<mission-1>@3",
        "block": null,
        "component": null,
        "object_id": "<mission-1>",
        "revision_id": "<revision-16>",
        "object_version": 3
      },
      "trigger": "天枢每周同步",
      "human_acceptance": {"required": false}
    },
    "revision_id": "<revision-17>",
    "subject_refs": [
      {
        "ref": "<mission-1>@3",
        "block": null,
        "component": null,
        "object_id": "<mission-1>",
        "revision_id": "<revision-16>",
        "object_version": 3
      }
    ],
    "contract_version": "tkos.world/0.3",
    "referenced_object_ids": ["<snapshot-1>", "<mission-1>"],
    "required_assignment_ids": ["<assignment:tianshu:AGENT@eo>"]
  },
  "object_versions": [{"object_id": "<snapshot-1>", "object_version": 1}],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:08.498587+00:00"
}
```

**取状态：最新快照，带生成者、来源事件与未经确认标记**

`GET /v1/world/objects/<mission-1>/state`，身份：`tianshu`（天枢服务主体）

返回 `200`：

```json
{
  "object_id": "<mission-1>",
  "as_of": null,
  "snapshot": {
    "object_id": "<snapshot-1>",
    "object_type": "StateSnapshot",
    "category": {"id": "time_record", "display_name": "时间记录"},
    "version": 1,
    "revision_id": "<revision-17>",
    "ref": "<snapshot-1>@1",
    "title": "示例 <run> 执行状态 2026-W42",
    "subject_ref": {
      "block": null,
      "component": null,
      "object_id": "<mission-1>",
      "revision_id": "<revision-16>",
      "object_version": 3,
      "ref": "<mission-1>@3"
    },
    "as_of": "2026-10-15T03:18:38Z",
    "period": "2026-10",
    "generator": {
      "principal_id": "<principal:tianshu>",
      "principal_type": "agent",
      "display_name": "天枢服务主体"
    },
    "source_event_refs": [{"event_id": "<event-15>", "ref": "event:<event-15>"}],
    "payload_type": {"id": "execution_state", "display_name": "执行状态"},
    "blocks": [
      {
        "id": "current_state",
        "display_name": "当前状态",
        "kind": "state",
        "class": null,
        "value": null,
        "empty": true,
        "text": "当前状态：暂无",
        "components": [],
        "ref": "<snapshot-1>@1#current_state"
      },
      {
        "id": "progress",
        "display_name": "进展",
        "kind": "state",
        "class": null,
        "value": {
          "refs": [],
          "text": "",
          "artifacts": [],
          "components": [
            {
              "id": "todo:<todo-uuid>",
              "refs": [],
              "text": "接入 0.2 的本周进展",
              "type": "progress_item",
              "scope": null,
              "artifacts": [
                "https://example.com/tianshu/todo/1",
                "https://example.com/tianshu/pr/1"
              ],
              "attributes": {
                "entries": [
                  {
                    "at": "2026-10-13T03:19:08Z",
                    "url": null,
                    "text": "对齐 0.2 接口变化清单",
                    "source": "web"
                  },
                  {
                    "at": "2026-10-14T03:19:08Z",
                    "url": "https://example.com/tianshu/pr/1",
                    "text": "提交接入改动",
                    "source": "github"
                  }
                ],
                "principal_id": "<principal:eo-owner>",
                "principal_name": "E&O Mission Owner",
                "external_status": "进行中"
              },
              "ref": "<snapshot-1>@1#progress/todo:<todo-uuid>"
            }
          ]
        },
        "empty": false,
        "text": "",
        "components": [
          {
            "id": "todo:<todo-uuid>",
            "refs": [],
            "text": "接入 0.2 的本周进展",
            "type": "progress_item",
            "scope": null,
            "artifacts": [
              "https://example.com/tianshu/todo/1",
              "https://example.com/tianshu/pr/1"
            ],
            "attributes": {
              "entries": [
                {
                  "at": "2026-10-13T03:19:08Z",
                  "url": null,
                  "text": "对齐 0.2 接口变化清单",
                  "source": "web"
                },
                {
                  "at": "2026-10-14T03:19:08Z",
                  "url": "https://example.com/tianshu/pr/1",
                  "text": "提交接入改动",
                  "source": "github"
                }
              ],
              "principal_id": "<principal:eo-owner>",
              "principal_name": "E&O Mission Owner",
              "external_status": "进行中"
            },
            "ref": "<snapshot-1>@1#progress/todo:<todo-uuid>"
          }
        ],
        "ref": "<snapshot-1>@1#progress"
      },
      {
        "id": "milestones",
        "display_name": "里程碑判定",
        "kind": "state",
        "class": null,
        "value": null,
        "empty": true,
        "text": "里程碑判定：暂无",
        "components": [],
        "ref": "<snapshot-1>@1#milestones"
      },
      {
        "id": "blockers",
        "display_name": "关键风险与阻塞",
        "kind": "state",
        "class": null,
        "value": null,
        "empty": true,
        "text": "关键风险与阻塞：暂无",
        "components": [],
        "ref": "<snapshot-1>@1#blockers"
      },
      {
        "id": "issues",
        "display_name": "问题",
        "kind": "state",
        "class": null,
        "value": {
          "refs": [],
          "text": "",
          "artifacts": [],
          "components": [
            {
              "id": "issue:demo-<run>-1",
              "refs": [],
              "text": "每周同步里发现的问题",
              "type": "issue",
              "scope": null,
              "artifacts": [],
              "attributes": {
                "core_question": "天枢里的指派要不要同步成本体的 Task 指派？",
                "responsible_hint": "<principal:eo-owner>"
              },
              "ref": "<snapshot-1>@1#issues/issue:demo-<run>-1"
            }
          ]
        },
        "empty": false,
        "text": "",
        "components": [
          {
            "id": "issue:demo-<run>-1",
            "refs": [],
            "text": "每周同步里发现的问题",
            "type": "issue",
            "scope": null,
            "artifacts": [],
            "attributes": {
              "core_question": "天枢里的指派要不要同步成本体的 Task 指派？",
              "responsible_hint": "<principal:eo-owner>"
            },
            "ref": "<snapshot-1>@1#issues/issue:demo-<run>-1"
          }
        ],
        "ref": "<snapshot-1>@1#issues"
      },
      {
        "id": "materials",
        "display_name": "材料",
        "kind": "state",
        "class": null,
        "value": {
          "refs": [],
          "text": "",
          "artifacts": ["https://example.com/tianshu/weekly/1"],
          "components": []
        },
        "empty": false,
        "text": "",
        "components": [],
        "ref": "<snapshot-1>@1#materials"
      }
    ],
    "unconfirmed": true
  }
}
```


## 4. 会议事件

0.2 清单第十一项：外部事件可以补记过去的时刻（这里补记两小时前的会），读取按发生时刻升序并标迟记。

**记会议事件（`category: meeting`，补记两小时前的会，主体可以多个）**

`POST /v1/actions`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_record_event",
  "contract_version": "tkos.world/0.3",
  "target": null,
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:012",
  "reason": "world-02 天枢接入示例",
  "params": {
    "category": "meeting",
    "subject_refs": ["<mission-1>@3", "<period-goal-1>@1"],
    "occurred_at": "2026-10-15T09:19:08+08:00",
    "content": {"text": "E&O 周会：确认本周计划与问题", "artifacts": ["https://example.com/tianshu/minutes/1"]},
    "declaration": {
      "scene": "<mission-1>@3",
      "trigger": "天枢同步会议纪要",
      "human_acceptance": {"required": false}
    }
  }
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-12>",
  "action_type": "world_record_event",
  "actor_id": "<principal:tianshu>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "event_id": "<event-17>",
    "domain_id": "<domain:eo>",
    "declaration": {
      "scene": {
        "ref": "<mission-1>@3",
        "block": null,
        "component": null,
        "object_id": "<mission-1>",
        "revision_id": "<revision-16>",
        "object_version": 3
      },
      "trigger": "天枢同步会议纪要",
      "human_acceptance": {"required": false}
    },
    "occurred_at": "2026-10-15T01:19:08Z",
    "subject_refs": [
      {
        "ref": "<mission-1>@3",
        "block": null,
        "component": null,
        "object_id": "<mission-1>",
        "revision_id": "<revision-16>",
        "object_version": 3
      },
      {
        "ref": "<period-goal-1>@1",
        "block": null,
        "component": null,
        "object_id": "<period-goal-1>",
        "revision_id": "<revision-13>",
        "object_version": 1
      }
    ],
    "contract_version": "tkos.world/0.3",
    "referenced_object_ids": ["<mission-1>", "<period-goal-1>"],
    "required_assignment_ids": []
  },
  "object_versions": [],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:08.555866+00:00"
}
```

**取事件：按发生时刻升序，补记的会标迟记**

`GET /v1/world/objects/<mission-1>/events`，身份：`tianshu`（天枢服务主体）

返回 `200`：

```json
{
  "object_id": "<mission-1>",
  "since": null,
  "events": [
    {
      "event_id": "<event-17>",
      "scope_id": "<scope>",
      "kind": "event.recorded",
      "class": "record",
      "category": "meeting",
      "outcome": null,
      "disposition": null,
      "subject_refs": [
        {
          "block": null,
          "component": null,
          "object_id": "<mission-1>",
          "revision_id": "<revision-16>",
          "object_version": 3,
          "ref": "<mission-1>@3"
        },
        {
          "block": null,
          "component": null,
          "object_id": "<period-goal-1>",
          "revision_id": "<revision-13>",
          "object_version": 1,
          "ref": "<period-goal-1>@1"
        }
      ],
      "principal": {
        "principal_id": "<principal:tianshu>",
        "principal_type": "agent",
        "display_name": "天枢服务主体"
      },
      "on_behalf_of": null,
      "external_confirmation": null,
      "occurred_at": "2026-10-15T01:19:08Z",
      "recorded_at": "2026-10-15T03:19:08.555472Z",
      "late": true,
      "content": {
        "refs": [],
        "text": "E&O 周会：确认本周计划与问题",
        "artifacts": ["https://example.com/tianshu/minutes/1"],
        "components": []
      },
      "detail": null,
      "action": "world_record_event",
      "action_id": "<receipt-12>",
      "supersedes_event_id": null,
      "corrected_by": [],
      "withdrawn_by": []
    },
    {
      "event_id": "<event-15>",
      "scope_id": "<scope>",
      "kind": "event.recorded",
      "class": "record",
      "category": "other",
      "outcome": null,
      "disposition": null,
      "subject_refs": [
        {
          "block": null,
          "component": null,
          "object_id": "<mission-1>",
          "revision_id": "<revision-16>",
          "object_version": 3,
          "ref": "<mission-1>@3"
        }
      ],
      "principal": {
        "principal_id": "<principal:tianshu>",
        "principal_type": "agent",
        "display_name": "天枢服务主体"
      },
      "on_behalf_of": null,
      "external_confirmation": null,
      "occurred_at": "2026-10-15T03:18:08Z",
      "recorded_at": "2026-10-15T03:19:08.463604Z",
      "late": true,
      "content": {"refs": [], "text": "天枢每周同步 2026-W42", "artifacts": [], "components": []},
      "detail": null,
      "action": "world_record_event",
      "action_id": "<receipt-10>",
      "supersedes_event_id": null,
      "corrected_by": [],
      "withdrawn_by": []
    },
    {
      "event_id": "<event-16>",
      "scope_id": "<scope>",
      "kind": "state.refreshed",
      "class": "record",
      "category": null,
      "outcome": null,
      "disposition": null,
      "subject_refs": [
        {
          "block": null,
          "component": null,
          "object_id": "<snapshot-1>",
          "revision_id": "<revision-17>",
          "object_version": 1,
          "ref": "<snapshot-1>@1"
        },
        {
          "block": null,
          "component": null,
          "object_id": "<mission-1>",
          "revision_id": "<revision-16>",
          "object_version": 3,
          "ref": "<mission-1>@3"
        }
      ],
      "principal": {
        "principal_id": "<principal:tianshu>",
        "principal_type": "agent",
        "display_name": "天枢服务主体"
      },
      "on_behalf_of": null,
      "external_confirmation": null,
      "occurred_at": "2026-10-15T03:18:38Z",
      "recorded_at": "2026-10-15T03:19:08.498147Z",
      "late": true,
      "content": null,
      "detail": null,
      "action": "world_refresh_state",
      "action_id": "<receipt-11>",
      "supersedes_event_id": null,
      "corrected_by": [],
      "withdrawn_by": []
    },
    {
      "event_id": "<event-7>",
      "scope_id": "<scope>",
      "kind": "object.created",
      "class": "record",
      "category": null,
      "outcome": null,
      "disposition": null,
      "subject_refs": [
        {
          "block": null,
          "component": null,
          "object_id": "<mission-1>",
          "revision_id": "<revision-14>",
          "object_version": 1,
          "ref": "<mission-1>@1"
        }
      ],
      "principal": {
        "principal_id": "<principal:eo-dri>",
        "principal_type": "human",
        "display_name": "E&O DRI"
      },
      "on_behalf_of": null,
      "external_confirmation": null,
      "occurred_at": "2026-10-15T03:19:08.266990Z",
      "recorded_at": "2026-10-15T03:19:08.266990Z",
      "late": false,
      "content": null,
      "detail": null,
      "action": "world_create_object",
      "action_id": "<receipt-7>",
      "supersedes_event_id": null,
      "corrected_by": [],
      "withdrawn_by": []
    },
    {
      "event_id": "<event-8>",
      "scope_id": "<scope>",
      "kind": "assign",
      "class": "record",
      "category": null,
      "outcome": null,
      "disposition": null,
      "subject_refs": [
        {
          "block": null,
          "component": null,
          "object_id": "<mission-1>",
          "revision_id": "<revision-15>",
          "object_version": 2,
          "ref": "<mission-1>@2"
        }
      ],
      "principal": {
        "principal_id": "<principal:eo-dri>",
        "principal_type": "human",
        "display_name": "E&O DRI"
      },
      "on_behalf_of": null,
      "external_confirmation": null,
      "occurred_at": "2026-10-15T03:19:08.309967Z",
      "recorded_at": "2026-10-15T03:19:08.309967Z",
      "late": false,
      "content": null,
      "detail": {"principal_id": "<principal:eo-owner>"},
      "action": "world_assign",
      "action_id": "<receipt-8>",
      "supersedes_event_id": null,
      "corrected_by": [],
      "withdrawn_by": []
    },
    {
      "event_id": "<event-14>",
      "scope_id": "<scope>",
      "kind": "object.revised",
      "class": "record",
      "category": null,
      "outcome": null,
      "disposition": null,
      "subject_refs": [
        {
          "block": null,
          "component": null,
          "object_id": "<mission-1>",
          "revision_id": "<revision-16>",
          "object_version": 3,
          "ref": "<mission-1>@3"
        }
      ],
      "principal": {
        "principal_id": "<principal:tianshu>",
        "principal_type": "agent",
        "display_name": "天枢服务主体"
      },
      "on_behalf_of": null,
      "external_confirmation": null,
      "occurred_at": "2026-10-15T03:19:08.411153Z",
      "recorded_at": "2026-10-15T03:19:08.411153Z",
      "late": false,
      "content": null,
      "detail": null,
      "action": "world_revise_object",
      "action_id": "<receipt-9>",
      "supersedes_event_id": null,
      "corrected_by": [],
      "withdrawn_by": []
    }
  ]
}
```


## 5. 代记门：周期目标与 Mission 的承诺、确认

0.2 清单第八项、0.3 清单第五项：人本人先登记委托，天枢再带 `on_behalf_of` 代记，代记写入不带写入声明。0.3 新增建对象（`create`）与修订（`revise`）两族，要本人另行登记：这里 E&O Mission Owner 多登记建对象族（第 7、12 节代他建 Task），E&O 执行者（持 IC，这里是 Task DRI）多登记门与修订两族（确认 Task 计划、确认治理点变更属门族，见第 7、12 节）。承诺可以带候选内容 `params.payload`（合并补丁）。0.3 起承诺 Mission 必须带 Task 全景（执行计划块 `execution_plan`），至少一条计划条目写明 Task 名称（条目文字）与 Task DRI（`responsible`），所以任务卡提交时候选里带上执行事项那一条（组件 id 用天枢执行事项 id）；确认接受时候选写回为新修订，这一版就是 Mission 的基线（第 13 节）。

**CEO 本人登记委托（gate，E&O 域，一小时）**

`POST /v1/actions`，身份：`ceo`（CEO）

```json
{
  "action_type": "world_grant_delegation",
  "contract_version": "tkos.world/0.3",
  "target": null,
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:013",
  "reason": "world-02 天枢接入示例",
  "params": {
    "delegate_principal_id": "<principal:tianshu>",
    "families": ["gate"],
    "domain_ids": ["<domain:eo>"],
    "valid_until": "2026-10-15T12:19:08+08:00"
  }
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-13>",
  "action_type": "world_grant_delegation",
  "actor_id": "<principal:ceo>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "detail": {
      "families": ["gate"],
      "domain_ids": ["<domain:eo>"],
      "valid_until": "2026-10-15T04:19:08Z",
      "delegate_principal_id": "<principal:tianshu>"
    },
    "event_id": "<event-18>",
    "domain_id": "<domain:company>",
    "subject_refs": [
      {
        "ref": "<company>@1",
        "block": null,
        "component": null,
        "object_id": "<company>",
        "revision_id": "<revision-10>",
        "object_version": 1
      }
    ],
    "contract_version": "tkos.world/0.3",
    "referenced_object_ids": ["<company>"],
    "required_assignment_ids": []
  },
  "object_versions": [],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:08.581270+00:00"
}
```

**E&O DRI 本人登记委托（gate，E&O 域，一小时）**

`POST /v1/actions`，身份：`eo-dri`（E&O DRI）

```json
{
  "action_type": "world_grant_delegation",
  "contract_version": "tkos.world/0.3",
  "target": null,
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:014",
  "reason": "world-02 天枢接入示例",
  "params": {
    "delegate_principal_id": "<principal:tianshu>",
    "families": ["gate"],
    "domain_ids": ["<domain:eo>"],
    "valid_until": "2026-10-15T12:19:08+08:00"
  }
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-14>",
  "action_type": "world_grant_delegation",
  "actor_id": "<principal:eo-dri>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "detail": {
      "families": ["gate"],
      "domain_ids": ["<domain:eo>"],
      "valid_until": "2026-10-15T04:19:08Z",
      "delegate_principal_id": "<principal:tianshu>"
    },
    "event_id": "<event-19>",
    "domain_id": "<domain:company>",
    "subject_refs": [
      {
        "ref": "<company>@1",
        "block": null,
        "component": null,
        "object_id": "<company>",
        "revision_id": "<revision-10>",
        "object_version": 1
      }
    ],
    "contract_version": "tkos.world/0.3",
    "referenced_object_ids": ["<company>"],
    "required_assignment_ids": []
  },
  "object_versions": [],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:08.597410+00:00"
}
```

**E&O Mission Owner 本人登记委托（gate、assign、lifecycle、issue、create，E&O 域，一小时）**

`POST /v1/actions`，身份：`eo-owner`（E&O Mission Owner）

```json
{
  "action_type": "world_grant_delegation",
  "contract_version": "tkos.world/0.3",
  "target": null,
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:015",
  "reason": "world-02 天枢接入示例",
  "params": {
    "delegate_principal_id": "<principal:tianshu>",
    "families": ["gate", "assign", "lifecycle", "issue", "create"],
    "domain_ids": ["<domain:eo>"],
    "valid_until": "2026-10-15T12:19:08+08:00"
  }
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-15>",
  "action_type": "world_grant_delegation",
  "actor_id": "<principal:eo-owner>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "detail": {
      "families": ["gate", "assign", "lifecycle", "issue", "create"],
      "domain_ids": ["<domain:eo>"],
      "valid_until": "2026-10-15T04:19:08Z",
      "delegate_principal_id": "<principal:tianshu>"
    },
    "event_id": "<event-20>",
    "domain_id": "<domain:company>",
    "subject_refs": [
      {
        "ref": "<company>@1",
        "block": null,
        "component": null,
        "object_id": "<company>",
        "revision_id": "<revision-10>",
        "object_version": 1
      }
    ],
    "contract_version": "tkos.world/0.3",
    "referenced_object_ids": ["<company>"],
    "required_assignment_ids": []
  },
  "object_versions": [],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:08.614283+00:00"
}
```

**E&O 执行者 本人登记委托（gate、lifecycle、revise，E&O 域，一小时）**

`POST /v1/actions`，身份：`eo-ic`（E&O 执行者）

```json
{
  "action_type": "world_grant_delegation",
  "contract_version": "tkos.world/0.3",
  "target": null,
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:016",
  "reason": "world-02 天枢接入示例",
  "params": {
    "delegate_principal_id": "<principal:tianshu>",
    "families": ["gate", "lifecycle", "revise"],
    "domain_ids": ["<domain:eo>"],
    "valid_until": "2026-10-15T12:19:08+08:00"
  }
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-16>",
  "action_type": "world_grant_delegation",
  "actor_id": "<principal:eo-ic>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "detail": {
      "families": ["gate", "lifecycle", "revise"],
      "domain_ids": ["<domain:eo>"],
      "valid_until": "2026-10-15T04:19:08Z",
      "delegate_principal_id": "<principal:tianshu>"
    },
    "event_id": "<event-21>",
    "domain_id": "<domain:company>",
    "subject_refs": [
      {
        "ref": "<company>@1",
        "block": null,
        "component": null,
        "object_id": "<company>",
        "revision_id": "<revision-10>",
        "object_version": 1
      }
    ],
    "contract_version": "tkos.world/0.3",
    "referenced_object_ids": ["<company>"],
    "required_assignment_ids": []
  },
  "object_versions": [],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:08.630361+00:00"
}
```

**代 E&O DRI 承诺周期目标（月度计划提交），带候选内容：定位与承接块、目标定义块**

`POST /v1/actions`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_commit_period_goal",
  "contract_version": "tkos.world/0.3",
  "target": {"object_id": "<period-goal-1>", "revision_id": "<revision-13>", "expected_version": 1},
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:018",
  "reason": "world-02 天枢接入示例",
  "params": {
    "payload": {
      "blocks": {
        "alignment": {
          "components": [
            {
              "id": "pg-why",
              "type": "why_this_period",
              "text": "示例：本期必要性（月度计划里写的）"
            }
          ]
        },
        "target": {
          "components": [
            {
              "id": "pg-time",
              "type": "time_boundary",
              "text": "示例：本月底前"
            }
          ]
        }
      }
    },
    "on_behalf_of": {
      "principal_id": "<principal:eo-dri>",
      "external_record_id": "tianshu:plan-submit:<run>-017",
      "external_confirmed_at": "2026-10-15T11:16:08+08:00"
    }
  }
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-17>",
  "action_type": "world_commit_period_goal",
  "actor_id": "<principal:tianshu>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "ref": "<period-goal-1>@1",
    "version": 1,
    "event_id": "<event-22>",
    "domain_id": "<domain:eo>",
    "object_id": "<period-goal-1>",
    "revision_id": "<revision-13>",
    "on_behalf_of": {
      "principal_id": "<principal:eo-dri>",
      "external_record_id": "tianshu:plan-submit:<run>-017",
      "delegation_event_id": "<event-19>",
      "external_confirmed_at": "2026-10-15T03:16:08Z"
    },
    "contract_version": "tkos.world/0.3",
    "referenced_object_ids": ["<period-goal-1>", "<long-term-goal-2>"],
    "required_assignment_ids": ["<assignment:eo-dri:DOMAIN_DRI@eo>"]
  },
  "object_versions": [{"object_id": "<period-goal-1>", "object_version": 2}],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:08.683711+00:00"
}
```

**代 CEO 确认周期目标（月度计划签发），候选写回为新修订**

`POST /v1/actions`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_confirm_period_goal",
  "contract_version": "tkos.world/0.3",
  "target": {"object_id": "<period-goal-1>", "revision_id": "<revision-13>", "expected_version": 2},
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:020",
  "reason": "world-02 天枢接入示例",
  "params": {
    "outcome": "accepted",
    "on_behalf_of": {
      "principal_id": "<principal:ceo>",
      "external_record_id": "tianshu:plan-sign:<run>-019",
      "external_confirmed_at": "2026-10-15T11:16:08+08:00"
    }
  }
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-18>",
  "action_type": "world_confirm_period_goal",
  "actor_id": "<principal:tianshu>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "ref": "<period-goal-1>@2",
    "version": 2,
    "event_id": "<event-23>",
    "domain_id": "<domain:eo>",
    "object_id": "<period-goal-1>",
    "revision_id": "<revision-18>",
    "on_behalf_of": {
      "principal_id": "<principal:ceo>",
      "external_record_id": "tianshu:plan-sign:<run>-019",
      "delegation_event_id": "<event-18>",
      "external_confirmed_at": "2026-10-15T03:16:08Z"
    },
    "contract_version": "tkos.world/0.3",
    "referenced_object_ids": ["<period-goal-1>", "<long-term-goal-2>"],
    "required_assignment_ids": ["<assignment:ceo:CEO@eo>"]
  },
  "object_versions": [{"object_id": "<period-goal-1>", "object_version": 3}],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:08.739069+00:00"
}
```

**代 Mission DRI 承诺 Mission（任务卡提交），带候选内容：战役定义块、Mission 计划块与 Task 全景（0.3 承诺必须带，至少一条写明 Task 名称与 Task DRI）**

`POST /v1/actions`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_commit_mission",
  "contract_version": "tkos.world/0.3",
  "target": {"object_id": "<mission-1>", "revision_id": "<revision-16>", "expected_version": 3},
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:022",
  "reason": "world-02 天枢接入示例",
  "params": {
    "payload": {
      "blocks": {
        "definition": {
          "components": [
            {
              "id": "m-outcome",
              "type": "outcome",
              "text": "示例：战役结果（任务卡里写的）"
            },
            {
              "id": "m-time",
              "type": "time_boundary",
              "text": "示例：10 月 16 日前"
            }
          ]
        },
        "mission_plan": {
          "components": [
            {
              "id": "mp-ms1",
              "type": "milestone",
              "text": "示例：10 月 12 日开始试用"
            }
          ]
        },
        "execution_plan": {
          "components": [
            {
              "id": "todo:<todo-uuid>",
              "type": "plan_item",
              "text": "示例：接入改动（天枢执行事项）",
              "attributes": {
                "responsible": "<principal:eo-ic>"
              }
            }
          ]
        }
      }
    },
    "on_behalf_of": {
      "principal_id": "<principal:eo-owner>",
      "external_record_id": "tianshu:card-submit:<run>-021",
      "external_confirmed_at": "2026-10-15T11:16:08+08:00"
    }
  }
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-19>",
  "action_type": "world_commit_mission",
  "actor_id": "<principal:tianshu>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "ref": "<mission-1>@3",
    "version": 3,
    "event_id": "<event-24>",
    "domain_id": "<domain:eo>",
    "object_id": "<mission-1>",
    "revision_id": "<revision-16>",
    "on_behalf_of": {
      "principal_id": "<principal:eo-owner>",
      "external_record_id": "tianshu:card-submit:<run>-021",
      "delegation_event_id": "<event-20>",
      "external_confirmed_at": "2026-10-15T03:16:08Z"
    },
    "contract_version": "tkos.world/0.3",
    "responsible_through": "<mission-1>",
    "referenced_object_ids": ["<mission-1>", "<period-goal-1>"],
    "required_assignment_ids": ["<assignment:eo-owner:OWNER@eo>"]
  },
  "object_versions": [{"object_id": "<mission-1>", "object_version": 4}],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:08.806392+00:00"
}
```

**代 E&O DRI 确认 Mission（任务卡确认），候选写回为新修订**

`POST /v1/actions`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_confirm_mission",
  "contract_version": "tkos.world/0.3",
  "target": {"object_id": "<mission-1>", "revision_id": "<revision-16>", "expected_version": 4},
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:024",
  "reason": "world-02 天枢接入示例",
  "params": {
    "outcome": "accepted",
    "on_behalf_of": {
      "principal_id": "<principal:eo-dri>",
      "external_record_id": "tianshu:card-confirm:<run>-023",
      "external_confirmed_at": "2026-10-15T11:16:08+08:00"
    }
  }
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-20>",
  "action_type": "world_confirm_mission",
  "actor_id": "<principal:tianshu>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "ref": "<mission-1>@4",
    "version": 4,
    "event_id": "<event-25>",
    "domain_id": "<domain:eo>",
    "object_id": "<mission-1>",
    "revision_id": "<revision-19>",
    "on_behalf_of": {
      "principal_id": "<principal:eo-dri>",
      "external_record_id": "tianshu:card-confirm:<run>-023",
      "delegation_event_id": "<event-19>",
      "external_confirmed_at": "2026-10-15T03:16:08Z"
    },
    "contract_version": "tkos.world/0.3",
    "referenced_object_ids": ["<mission-1>", "<period-goal-1>"],
    "required_assignment_ids": ["<assignment:eo-dri:DOMAIN_DRI@eo>"]
  },
  "object_versions": [{"object_id": "<mission-1>", "object_version": 5}],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:08.851706+00:00"
}
```

**取 Mission 的事件（`since` 之后）：记录者是天枢，另有被代记的人与外部确认记录**

`GET /v1/world/objects/<mission-1>/events?since=2026-10-15T03:19:08.645109Z`，身份：`tianshu`（天枢服务主体）

返回 `200`：

```json
{
  "object_id": "<mission-1>",
  "since": "2026-10-15T03:19:08.645109Z",
  "events": [
    {
      "event_id": "<event-24>",
      "scope_id": "<scope>",
      "kind": "commit",
      "class": "gate",
      "category": null,
      "outcome": null,
      "disposition": null,
      "subject_refs": [
        {
          "block": null,
          "component": null,
          "object_id": "<mission-1>",
          "revision_id": "<revision-16>",
          "object_version": 3,
          "ref": "<mission-1>@3"
        }
      ],
      "principal": {
        "principal_id": "<principal:tianshu>",
        "principal_type": "agent",
        "display_name": "天枢服务主体"
      },
      "on_behalf_of": {"principal_id": "<principal:eo-owner>", "display_name": "E&O Mission Owner"},
      "external_confirmation": {
        "external_record_id": "tianshu:card-submit:<run>-021",
        "external_confirmed_at": "2026-10-15T03:16:08Z"
      },
      "occurred_at": "2026-10-15T03:19:08.806009Z",
      "recorded_at": "2026-10-15T03:19:08.806009Z",
      "late": false,
      "content": null,
      "detail": {
        "candidate": {
          "blocks": {
            "definition": {
              "components": [
                {
                  "id": "m-outcome",
                  "text": "示例：战役结果（任务卡里写的）",
                  "type": "outcome"
                },
                {
                  "id": "m-time",
                  "text": "示例：10 月 16 日前",
                  "type": "time_boundary"
                }
              ]
            },
            "mission_plan": {
              "components": [
                {
                  "id": "mp-ms1",
                  "text": "示例：10 月 12 日开始试用",
                  "type": "milestone"
                }
              ]
            },
            "execution_plan": {
              "components": [
                {
                  "id": "todo:<todo-uuid>",
                  "text": "示例：接入改动（天枢执行事项）",
                  "type": "plan_item",
                  "attributes": {
                    "responsible": "<principal:eo-ic>"
                  }
                }
              ]
            }
          }
        }
      },
      "action": "world_commit_mission",
      "action_id": "<receipt-19>",
      "supersedes_event_id": null,
      "corrected_by": [],
      "withdrawn_by": []
    },
    {
      "event_id": "<event-25>",
      "scope_id": "<scope>",
      "kind": "confirm",
      "class": "gate",
      "category": null,
      "outcome": "accepted",
      "disposition": null,
      "subject_refs": [
        {
          "block": null,
          "component": null,
          "object_id": "<mission-1>",
          "revision_id": "<revision-19>",
          "object_version": 4,
          "ref": "<mission-1>@4"
        }
      ],
      "principal": {
        "principal_id": "<principal:tianshu>",
        "principal_type": "agent",
        "display_name": "天枢服务主体"
      },
      "on_behalf_of": {"principal_id": "<principal:eo-dri>", "display_name": "E&O DRI"},
      "external_confirmation": {
        "external_record_id": "tianshu:card-confirm:<run>-023",
        "external_confirmed_at": "2026-10-15T03:16:08Z"
      },
      "occurred_at": "2026-10-15T03:19:08.851238Z",
      "recorded_at": "2026-10-15T03:19:08.851238Z",
      "late": false,
      "content": null,
      "detail": null,
      "action": "world_confirm_mission",
      "action_id": "<receipt-20>",
      "supersedes_event_id": null,
      "corrected_by": [],
      "withdrawn_by": []
    }
  ]
}
```


## 6. Task 全景：天枢补计划条目的时间边界

0.2 清单第二项、0.3 清单第六项：Task 全景仍是活动块，Mission 成立后天枢以 Agent 身份直接修订，带写入声明、不要求人工验收。0.3 给计划条目加了可选的结构化属性，这里给任务卡带进来的那一条补上开始、完成时间（`start_date`、`finish_date`，写 `YYYY-MM-DD`）与类型标签 `type_label`。组件按 id 合并、整条替换，`responsible` 要照写。

**天枢修订 Mission 的 Task 全景：给计划条目补上开始、完成时间与类型标签，组件整条替换、`responsible` 照写**

`POST /v1/actions`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_revise_object",
  "contract_version": "tkos.world/0.3",
  "target": {"object_id": "<mission-1>", "revision_id": "<revision-19>", "expected_version": 5},
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:025",
  "reason": "world-02 天枢接入示例",
  "params": {
    "payload": {
      "blocks": {
        "execution_plan": {
          "components": [
            {
              "id": "todo:<todo-uuid>",
              "type": "plan_item",
              "text": "示例：接入改动（天枢执行事项）",
              "attributes": {
                "responsible": "<principal:eo-ic>",
                "start_date": "2026-10-15",
                "finish_date": "2026-10-22",
                "type_label": "Human Activity"
              }
            }
          ]
        }
      }
    },
    "declaration": {
      "scene": "<mission-1>@4",
      "trigger": "天枢同步执行事项到执行计划",
      "human_acceptance": {"required": false}
    }
  }
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-21>",
  "action_type": "world_revise_object",
  "actor_id": "<principal:tianshu>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "ref": "<mission-1>@5",
    "version": 5,
    "event_id": "<event-26>",
    "domain_id": "<domain:eo>",
    "object_id": "<mission-1>",
    "declaration": {
      "scene": {
        "ref": "<mission-1>@4",
        "block": null,
        "component": null,
        "object_id": "<mission-1>",
        "revision_id": "<revision-19>",
        "object_version": 4
      },
      "trigger": "天枢同步执行事项到执行计划",
      "human_acceptance": {"required": false}
    },
    "revision_id": "<revision-20>",
    "contract_version": "tkos.world/0.3",
    "referenced_object_ids": ["<mission-1>", "<period-goal-1>"],
    "required_assignment_ids": ["<assignment:tianshu:AGENT@eo>"]
  },
  "object_versions": [{"object_id": "<mission-1>", "object_version": 6}],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:08.941881+00:00"
}
```


## 7. Task：代建、指派与生命周期

0.3 清单第二至五项：天枢代 Mission DRI 建 Task（建对象族；`external_refs` 写同一个执行事项 id，验收条件是任务定义块 `definition` 里的成功 / 验收标准组件），再代他指派。Task 计划确认过才能开始，所以先代 Task DRI 确认 Task 计划（门族），再代他开始。完成由 Task DRI 确认（`world_confirm_completion`，生命周期族），必须引用证据：事件、对象版本或材料链接至少一项。0.3 没有交付、验收与退回：打回改为提问题，已完成的改为重开，重开引用证据或问题组件（这里引用第 3 节快照里的问题）。两条被拒的请求都在 prepare 就返回，库里不留记录；重开之后再确认完成一次，没有列出。

**天枢代 Mission DRI 建 Task（建对象族），`external_refs` 写同一个执行事项 id**

`POST /v1/actions`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_create_object",
  "contract_version": "tkos.world/0.3",
  "target": null,
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:027",
  "reason": "world-02 天枢接入示例",
  "params": {
    "domain_id": "<domain:eo>",
    "object_type": "Task",
    "on_behalf_of": {
      "principal_id": "<principal:eo-owner>",
      "external_record_id": "tianshu:task-create:<run>-026",
      "external_confirmed_at": "2026-10-15T11:16:08+08:00"
    },
    "payload": {
      "title": "示例 <run> Task",
      "parent_ref": "<mission-1>@5",
      "external_refs": [{"system": "tianshu", "id": "todo:<todo-uuid>"}],
      "blocks": {
        "definition": {
          "text": "示例：Task 定义",
          "components": [
            {
              "id": "t-ac1",
              "type": "acceptance_criterion",
              "text": "示例：验收一",
              "refs": [
                "<mission-1>@5#definition/m-ac1"
              ]
            }
          ]
        },
        "plan": {
          "components": [
            {
              "id": "tp-1",
              "type": "plan_item",
              "text": "示例：先做一段"
            }
          ]
        }
      }
    }
  }
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-22>",
  "action_type": "world_create_object",
  "actor_id": "<principal:tianshu>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "ref": "<task-1>@1",
    "version": 1,
    "event_id": "<event-27>",
    "domain_id": "<domain:eo>",
    "object_id": "<task-1>",
    "revision_id": "<revision-21>",
    "on_behalf_of": {
      "principal_id": "<principal:eo-owner>",
      "external_record_id": "tianshu:task-create:<run>-026",
      "delegation_event_id": "<event-20>",
      "external_confirmed_at": "2026-10-15T03:16:08Z"
    },
    "contract_version": "tkos.world/0.3",
    "responsible_through": "<mission-1>",
    "referenced_object_ids": ["<mission-1>", "<task-1>"],
    "required_assignment_ids": ["<assignment:eo-owner:OWNER@eo>"]
  },
  "object_versions": [{"object_id": "<task-1>", "object_version": 1}],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:09.019969+00:00"
}
```

**代 Mission DRI 指派 Task DRI**

`POST /v1/actions`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_assign",
  "contract_version": "tkos.world/0.3",
  "target": {"object_id": "<task-1>", "revision_id": "<revision-21>", "expected_version": 1},
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:029",
  "reason": "world-02 天枢接入示例",
  "params": {
    "principal_id": "<principal:eo-ic>",
    "on_behalf_of": {
      "principal_id": "<principal:eo-owner>",
      "external_record_id": "tianshu:assign:<run>-028",
      "external_confirmed_at": "2026-10-15T11:16:09+08:00"
    }
  }
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-23>",
  "action_type": "world_assign",
  "actor_id": "<principal:tianshu>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "ref": "<task-1>@2",
    "version": 2,
    "assignee": "<principal:eo-ic>",
    "event_id": "<event-28>",
    "domain_id": "<domain:eo>",
    "object_id": "<task-1>",
    "revision_id": "<revision-22>",
    "on_behalf_of": {
      "principal_id": "<principal:eo-owner>",
      "external_record_id": "tianshu:assign:<run>-028",
      "delegation_event_id": "<event-20>",
      "external_confirmed_at": "2026-10-15T03:16:09Z"
    },
    "contract_version": "tkos.world/0.3",
    "responsible_through": "<mission-1>",
    "referenced_object_ids": ["<task-1>"],
    "required_assignment_ids": ["<assignment:eo-owner:OWNER@eo>"]
  },
  "object_versions": [{"object_id": "<task-1>", "object_version": 2}],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:09.078340+00:00"
}
```

**Task 计划还没确认就开始：409（守卫 `task_plan_confirmed`）**

`POST /v1/actions/prepare`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_start",
  "contract_version": "tkos.world/0.3",
  "target": {"object_id": "<task-1>", "revision_id": "<revision-22>", "expected_version": 2},
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:031",
  "reason": "world-02 天枢接入示例",
  "params": {
    "on_behalf_of": {
      "principal_id": "<principal:eo-ic>",
      "external_record_id": "tianshu:start:<run>-030",
      "external_confirmed_at": "2026-10-15T11:16:09+08:00"
    }
  }
}
```

返回 `409`：

```json
{"error": {"code": "INVALID_STATE", "message": "world_start needs task_plan_confirmed."}}
```

**代 Task DRI 确认 Task 计划（门族），钉住当前修订**

`POST /v1/actions`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_confirm_task_plan",
  "contract_version": "tkos.world/0.3",
  "target": {"object_id": "<task-1>", "revision_id": "<revision-22>", "expected_version": 2},
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:033",
  "reason": "world-02 天枢接入示例",
  "params": {
    "content": {"text": "按第 1 版 Task 计划执行"},
    "on_behalf_of": {
      "principal_id": "<principal:eo-ic>",
      "external_record_id": "tianshu:task-plan-confirm:<run>-032",
      "external_confirmed_at": "2026-10-15T11:16:09+08:00"
    }
  }
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-24>",
  "action_type": "world_confirm_task_plan",
  "actor_id": "<principal:tianshu>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "ref": "<task-1>@2",
    "version": 2,
    "event_id": "<event-29>",
    "domain_id": "<domain:eo>",
    "object_id": "<task-1>",
    "revision_id": "<revision-22>",
    "on_behalf_of": {
      "principal_id": "<principal:eo-ic>",
      "external_record_id": "tianshu:task-plan-confirm:<run>-032",
      "delegation_event_id": "<event-21>",
      "external_confirmed_at": "2026-10-15T03:16:09Z"
    },
    "contract_version": "tkos.world/0.3",
    "responsible_through": "<task-1>",
    "referenced_object_ids": ["<task-1>"],
    "required_assignment_ids": ["<assignment:eo-ic:IC@eo>"]
  },
  "object_versions": [{"object_id": "<task-1>", "object_version": 3}],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:09.170338+00:00"
}
```

**取 Task：`business.plan_confirmation` 是「已确认」，钉住确认时的版本**

`GET /v1/world/objects/<task-1>`，身份：`tianshu`（天枢服务主体）

返回 `200`（只列 `business.plan_confirmation`）：

```json
{
  "business": {
    "plan_confirmation": {
      "status": "已确认",
      "confirmed_event_id": "<event-29>",
      "confirmed_version": 2,
      "current_version": 2,
      "changes": []
    }
  }
}
```

**代 Task DRI 开始**

`POST /v1/actions`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_start",
  "contract_version": "tkos.world/0.3",
  "target": {"object_id": "<task-1>", "revision_id": "<revision-22>", "expected_version": 3},
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:035",
  "reason": "world-02 天枢接入示例",
  "params": {
    "on_behalf_of": {
      "principal_id": "<principal:eo-ic>",
      "external_record_id": "tianshu:start:<run>-034",
      "external_confirmed_at": "2026-10-15T11:16:09+08:00"
    }
  }
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-25>",
  "action_type": "world_start",
  "actor_id": "<principal:tianshu>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "ref": "<task-1>@2",
    "version": 2,
    "event_id": "<event-30>",
    "domain_id": "<domain:eo>",
    "object_id": "<task-1>",
    "revision_id": "<revision-22>",
    "on_behalf_of": {
      "principal_id": "<principal:eo-ic>",
      "external_record_id": "tianshu:start:<run>-034",
      "delegation_event_id": "<event-21>",
      "external_confirmed_at": "2026-10-15T03:16:09Z"
    },
    "contract_version": "tkos.world/0.3",
    "responsible_through": "<task-1>",
    "referenced_object_ids": ["<task-1>"],
    "required_assignment_ids": ["<assignment:eo-ic:IC@eo>"]
  },
  "object_versions": [{"object_id": "<task-1>", "object_version": 4}],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:09.233866+00:00"
}
```

**确认完成没有引用证据：409（守卫 `evidence_cited`）**

`POST /v1/actions/prepare`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_confirm_completion",
  "contract_version": "tkos.world/0.3",
  "target": {"object_id": "<task-1>", "revision_id": "<revision-22>", "expected_version": 4},
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:037",
  "reason": "world-02 天枢接入示例",
  "params": {
    "content": {"text": "执行事项完成"},
    "on_behalf_of": {
      "principal_id": "<principal:eo-ic>",
      "external_record_id": "tianshu:complete:<run>-036",
      "external_confirmed_at": "2026-10-15T11:16:09+08:00"
    }
  }
}
```

返回 `409`：

```json
{"error": {"code": "INVALID_STATE", "message": "world_confirm_completion needs evidence_cited."}}
```

**代 Task DRI 确认完成（生命周期族），引用证据：事件与材料链接，Task 进入已关闭**

`POST /v1/actions`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_confirm_completion",
  "contract_version": "tkos.world/0.3",
  "target": {"object_id": "<task-1>", "revision_id": "<revision-22>", "expected_version": 4},
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:039",
  "reason": "world-02 天枢接入示例",
  "params": {
    "content": {
      "text": "执行事项完成：验收一满足，交付记录与材料见引用",
      "refs": ["event:<event-15>"],
      "artifacts": ["https://example.com/tianshu/todo/1"]
    },
    "on_behalf_of": {
      "principal_id": "<principal:eo-ic>",
      "external_record_id": "tianshu:complete:<run>-038",
      "external_confirmed_at": "2026-10-15T11:16:09+08:00"
    }
  }
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-26>",
  "action_type": "world_confirm_completion",
  "actor_id": "<principal:tianshu>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "ref": "<task-1>@2",
    "version": 2,
    "event_id": "<event-31>",
    "domain_id": "<domain:eo>",
    "object_id": "<task-1>",
    "revision_id": "<revision-22>",
    "on_behalf_of": {
      "principal_id": "<principal:eo-ic>",
      "external_record_id": "tianshu:complete:<run>-038",
      "delegation_event_id": "<event-21>",
      "external_confirmed_at": "2026-10-15T03:16:09Z"
    },
    "contract_version": "tkos.world/0.3",
    "responsible_through": "<task-1>",
    "referenced_object_ids": ["<task-1>"],
    "required_assignment_ids": ["<assignment:eo-ic:IC@eo>"]
  },
  "object_versions": [{"object_id": "<task-1>", "object_version": 5}],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:09.323199+00:00"
}
```

**代 Mission DRI 重开，引用第 3 节快照里的问题组件，Task 回到进行中**

`POST /v1/actions`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_reopen",
  "contract_version": "tkos.world/0.3",
  "target": {"object_id": "<task-1>", "revision_id": "<revision-22>", "expected_version": 5},
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:041",
  "reason": "world-02 天枢接入示例",
  "params": {
    "content": {"text": "重开：每周同步里发现的问题要先处理", "refs": ["<snapshot-1>@1#issues/issue:demo-<run>-1"]},
    "on_behalf_of": {
      "principal_id": "<principal:eo-owner>",
      "external_record_id": "tianshu:reopen:<run>-040",
      "external_confirmed_at": "2026-10-15T11:16:09+08:00"
    }
  }
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-27>",
  "action_type": "world_reopen",
  "actor_id": "<principal:tianshu>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "ref": "<task-1>@2",
    "version": 2,
    "event_id": "<event-32>",
    "domain_id": "<domain:eo>",
    "object_id": "<task-1>",
    "revision_id": "<revision-22>",
    "on_behalf_of": {
      "principal_id": "<principal:eo-owner>",
      "external_record_id": "tianshu:reopen:<run>-040",
      "delegation_event_id": "<event-20>",
      "external_confirmed_at": "2026-10-15T03:16:09Z"
    },
    "contract_version": "tkos.world/0.3",
    "responsible_through": "<mission-1>",
    "referenced_object_ids": ["<snapshot-1>", "<task-1>"],
    "required_assignment_ids": ["<assignment:eo-owner:OWNER@eo>"]
  },
  "object_versions": [{"object_id": "<task-1>", "object_version": 6}],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:09.386265+00:00"
}
```


## 8. 执行计划：Co-Agent 再加一条

0.2 清单第二项：E&O 的 Co-Agent 直接修订同一个执行计划块。组件按 id 合并：补丁里只有新条目，天枢写的那条保留。

**Co-Agent 修订 Mission 的执行计划块：补丁里只有新的一条**

`POST /v1/actions`，身份：`eo-coagent`（E&O Co-Agent）

```json
{
  "action_type": "world_revise_object",
  "contract_version": "tkos.world/0.3",
  "target": {"object_id": "<mission-1>", "revision_id": "<revision-20>", "expected_version": 6},
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:044",
  "reason": "world-02 天枢接入示例",
  "params": {
    "payload": {
      "blocks": {
        "execution_plan": {
          "text": "按周会结论更新",
          "components": [
            {
              "id": "plan:demo-<run>-1",
              "type": "plan_item",
              "text": "示例：联调与验收",
              "attributes": {
                "responsible": "<principal:eo-owner>"
              }
            }
          ]
        }
      }
    },
    "declaration": {
      "scene": "<mission-1>@5",
      "trigger": "按周会结论更新执行计划",
      "human_acceptance": {"required": false}
    }
  }
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-29>",
  "action_type": "world_revise_object",
  "actor_id": "<principal:eo-coagent>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "ref": "<mission-1>@6",
    "version": 6,
    "event_id": "<event-34>",
    "domain_id": "<domain:eo>",
    "object_id": "<mission-1>",
    "declaration": {
      "scene": {
        "ref": "<mission-1>@5",
        "block": null,
        "component": null,
        "object_id": "<mission-1>",
        "revision_id": "<revision-20>",
        "object_version": 5
      },
      "trigger": "按周会结论更新执行计划",
      "human_acceptance": {"required": false}
    },
    "revision_id": "<revision-23>",
    "contract_version": "tkos.world/0.3",
    "referenced_object_ids": ["<mission-1>", "<period-goal-1>"],
    "required_assignment_ids": ["<assignment:eo-coagent:AGENT@eo>"]
  },
  "object_versions": [{"object_id": "<mission-1>", "object_version": 7}],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:09.518304+00:00"
}
```


## 9. 议题：提出、路由、承接、处置、退回形成

0.2 清单第七、八项：五个动作都不带 `target`，以 `params.issue_ref`（快照 `issues` 块里问题组件的组件引用）指明问题。天枢以自己的身份提出、路由（带写入声明）；承接、退回形成与处置由天枢按承接人第 5 节登记的议题族委托代记，不带写入声明。委托的域按问题所在的域（主受影响对象的域）判。

**天枢提出问题（写入声明必带）**

`POST /v1/actions`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_raise_issue",
  "contract_version": "tkos.world/0.3",
  "target": null,
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:045",
  "reason": "world-02 天枢接入示例",
  "params": {
    "issue_ref": "<snapshot-1>@1#issues/issue:demo-<run>-1",
    "content": {"text": "每周同步提出"},
    "declaration": {
      "scene": "<mission-1>@6",
      "trigger": "每周同步发现的问题",
      "human_acceptance": {"required": false}
    }
  }
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-30>",
  "action_type": "world_raise_issue",
  "actor_id": "<principal:tianshu>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "issue": {
      "status": "pending_routing",
      "component_id": "issue:demo-<run>-1",
      "display_name": "待路由",
      "primary_affected_object_id": "<mission-1>"
    },
    "event_id": "<event-35>",
    "domain_id": "<domain:eo>",
    "declaration": {
      "scene": {
        "ref": "<mission-1>@6",
        "block": null,
        "component": null,
        "object_id": "<mission-1>",
        "revision_id": "<revision-23>",
        "object_version": 6
      },
      "trigger": "每周同步发现的问题",
      "human_acceptance": {"required": false}
    },
    "subject_refs": [
      {
        "ref": "<snapshot-1>@1#issues/issue:demo-<run>-1",
        "block": "issues",
        "component": "issue:demo-<run>-1",
        "object_id": "<snapshot-1>",
        "revision_id": "<revision-17>",
        "object_version": 1
      },
      {
        "ref": "<mission-1>@6",
        "block": null,
        "component": null,
        "object_id": "<mission-1>",
        "revision_id": "<revision-23>",
        "object_version": 6
      }
    ],
    "contract_version": "tkos.world/0.3",
    "referenced_object_ids": ["<snapshot-1>", "<mission-1>"],
    "required_assignment_ids": ["<assignment:tianshu:AGENT@eo>"]
  },
  "object_versions": [],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:09.582527+00:00"
}
```

**天枢把问题路由给 E&O Mission Owner**

`POST /v1/actions`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_route_issue",
  "contract_version": "tkos.world/0.3",
  "target": null,
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:046",
  "reason": "world-02 天枢接入示例",
  "params": {
    "issue_ref": "<snapshot-1>@1#issues/issue:demo-<run>-1",
    "to_principal_id": "<principal:eo-owner>",
    "declaration": {
      "scene": "<mission-1>@6",
      "trigger": "每周同步发现的问题",
      "human_acceptance": {"required": false}
    }
  }
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-31>",
  "action_type": "world_route_issue",
  "actor_id": "<principal:tianshu>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "issue": {
      "status": "routed",
      "component_id": "issue:demo-<run>-1",
      "display_name": "已路由",
      "primary_affected_object_id": "<mission-1>"
    },
    "detail": {"to_principal_id": "<principal:eo-owner>"},
    "event_id": "<event-36>",
    "domain_id": "<domain:eo>",
    "declaration": {
      "scene": {
        "ref": "<mission-1>@6",
        "block": null,
        "component": null,
        "object_id": "<mission-1>",
        "revision_id": "<revision-23>",
        "object_version": 6
      },
      "trigger": "每周同步发现的问题",
      "human_acceptance": {"required": false}
    },
    "subject_refs": [
      {
        "ref": "<snapshot-1>@1#issues/issue:demo-<run>-1",
        "block": "issues",
        "component": "issue:demo-<run>-1",
        "object_id": "<snapshot-1>",
        "revision_id": "<revision-17>",
        "object_version": 1
      },
      {
        "ref": "<mission-1>@6",
        "block": null,
        "component": null,
        "object_id": "<mission-1>",
        "revision_id": "<revision-23>",
        "object_version": 6
      }
    ],
    "contract_version": "tkos.world/0.3",
    "referenced_object_ids": ["<snapshot-1>", "<mission-1>"],
    "required_assignment_ids": ["<assignment:tianshu:AGENT@eo>"]
  },
  "object_versions": [],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:09.607029+00:00"
}
```

**代承接人承接（不带写入声明）**

`POST /v1/actions`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_own_issue",
  "contract_version": "tkos.world/0.3",
  "target": null,
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:048",
  "reason": "world-02 天枢接入示例",
  "params": {
    "issue_ref": "<snapshot-1>@1#issues/issue:demo-<run>-1",
    "on_behalf_of": {
      "principal_id": "<principal:eo-owner>",
      "external_record_id": "tianshu:own_issue:<run>-047",
      "external_confirmed_at": "2026-10-15T11:16:09+08:00"
    }
  }
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-32>",
  "action_type": "world_own_issue",
  "actor_id": "<principal:tianshu>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "issue": {
      "status": "owned",
      "component_id": "issue:demo-<run>-1",
      "display_name": "已承接",
      "primary_affected_object_id": "<mission-1>"
    },
    "event_id": "<event-37>",
    "domain_id": "<domain:eo>",
    "on_behalf_of": {
      "principal_id": "<principal:eo-owner>",
      "external_record_id": "tianshu:own_issue:<run>-047",
      "delegation_event_id": "<event-20>",
      "external_confirmed_at": "2026-10-15T03:16:09Z"
    },
    "subject_refs": [
      {
        "ref": "<snapshot-1>@1#issues/issue:demo-<run>-1",
        "block": "issues",
        "component": "issue:demo-<run>-1",
        "object_id": "<snapshot-1>",
        "revision_id": "<revision-17>",
        "object_version": 1
      },
      {
        "ref": "<mission-1>@6",
        "block": null,
        "component": null,
        "object_id": "<mission-1>",
        "revision_id": "<revision-23>",
        "object_version": 6
      }
    ],
    "contract_version": "tkos.world/0.3",
    "referenced_object_ids": ["<snapshot-1>", "<mission-1>"],
    "required_assignment_ids": ["<assignment:eo-owner:OWNER@eo>"]
  },
  "object_versions": [],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:09.632003+00:00"
}
```

**代承接人退回形成**

`POST /v1/actions`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_return_issue",
  "contract_version": "tkos.world/0.3",
  "target": null,
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:050",
  "reason": "world-02 天枢接入示例",
  "params": {
    "issue_ref": "<snapshot-1>@1#issues/issue:demo-<run>-1",
    "content": {"text": "核心问题要先补齐再路由"},
    "on_behalf_of": {
      "principal_id": "<principal:eo-owner>",
      "external_record_id": "tianshu:return_issue:<run>-049",
      "external_confirmed_at": "2026-10-15T11:16:09+08:00"
    }
  }
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-33>",
  "action_type": "world_return_issue",
  "actor_id": "<principal:tianshu>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "issue": {
      "status": "forming",
      "component_id": "issue:demo-<run>-1",
      "display_name": "形成中",
      "primary_affected_object_id": "<mission-1>"
    },
    "event_id": "<event-38>",
    "domain_id": "<domain:eo>",
    "on_behalf_of": {
      "principal_id": "<principal:eo-owner>",
      "external_record_id": "tianshu:return_issue:<run>-049",
      "delegation_event_id": "<event-20>",
      "external_confirmed_at": "2026-10-15T03:16:09Z"
    },
    "subject_refs": [
      {
        "ref": "<snapshot-1>@1#issues/issue:demo-<run>-1",
        "block": "issues",
        "component": "issue:demo-<run>-1",
        "object_id": "<snapshot-1>",
        "revision_id": "<revision-17>",
        "object_version": 1
      },
      {
        "ref": "<mission-1>@6",
        "block": null,
        "component": null,
        "object_id": "<mission-1>",
        "revision_id": "<revision-23>",
        "object_version": 6
      }
    ],
    "contract_version": "tkos.world/0.3",
    "responsible_through": "<mission-1>",
    "referenced_object_ids": ["<snapshot-1>", "<mission-1>"],
    "required_assignment_ids": ["<assignment:eo-owner:OWNER@eo>"]
  },
  "object_versions": [],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:09.657914+00:00"
}
```

**代承接人处置（本层处理，理由写在 `content.text`）**

`POST /v1/actions`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_dispose_issue",
  "contract_version": "tkos.world/0.3",
  "target": null,
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:056",
  "reason": "world-02 天枢接入示例",
  "params": {
    "issue_ref": "<snapshot-1>@1#issues/issue:demo-<run>-1",
    "disposition": "current_layer_action",
    "content": {"text": "本层处理：在执行计划里加一条同步指派的计划条目"},
    "on_behalf_of": {
      "principal_id": "<principal:eo-owner>",
      "external_record_id": "tianshu:dispose_issue:<run>-055",
      "external_confirmed_at": "2026-10-15T11:16:09+08:00"
    }
  }
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-37>",
  "action_type": "world_dispose_issue",
  "actor_id": "<principal:tianshu>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "issue": {
      "status": "disposed",
      "component_id": "issue:demo-<run>-1",
      "display_name": "已处置",
      "primary_affected_object_id": "<mission-1>"
    },
    "event_id": "<event-42>",
    "domain_id": "<domain:eo>",
    "disposition": "current_layer_action",
    "on_behalf_of": {
      "principal_id": "<principal:eo-owner>",
      "external_record_id": "tianshu:dispose_issue:<run>-055",
      "delegation_event_id": "<event-20>",
      "external_confirmed_at": "2026-10-15T03:16:09Z"
    },
    "subject_refs": [
      {
        "ref": "<snapshot-1>@1#issues/issue:demo-<run>-1",
        "block": "issues",
        "component": "issue:demo-<run>-1",
        "object_id": "<snapshot-1>",
        "revision_id": "<revision-17>",
        "object_version": 1
      },
      {
        "ref": "<mission-1>@6",
        "block": null,
        "component": null,
        "object_id": "<mission-1>",
        "revision_id": "<revision-23>",
        "object_version": 6
      }
    ],
    "contract_version": "tkos.world/0.3",
    "referenced_object_ids": ["<snapshot-1>", "<mission-1>"],
    "required_assignment_ids": ["<assignment:eo-owner:OWNER@eo>"]
  },
  "object_versions": [],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:09.758717+00:00"
}
```

**取 Mission 的事件（`since` 之后）：议题事件，代记的带被代记的人与外部确认记录**

`GET /v1/world/objects/<mission-1>/events?since=2026-10-15T03:19:09.548863Z`，身份：`tianshu`（天枢服务主体）

返回 `200`：

```json
{
  "object_id": "<mission-1>",
  "since": "2026-10-15T03:19:09.548863Z",
  "events": [
    {
      "event_id": "<event-35>",
      "scope_id": "<scope>",
      "kind": "issue.raised",
      "class": "record",
      "category": null,
      "outcome": null,
      "disposition": null,
      "subject_refs": [
        {
          "block": "issues",
          "component": "issue:demo-<run>-1",
          "object_id": "<snapshot-1>",
          "revision_id": "<revision-17>",
          "object_version": 1,
          "ref": "<snapshot-1>@1#issues/issue:demo-<run>-1"
        },
        {
          "block": null,
          "component": null,
          "object_id": "<mission-1>",
          "revision_id": "<revision-23>",
          "object_version": 6,
          "ref": "<mission-1>@6"
        }
      ],
      "principal": {
        "principal_id": "<principal:tianshu>",
        "principal_type": "agent",
        "display_name": "天枢服务主体"
      },
      "on_behalf_of": null,
      "external_confirmation": null,
      "occurred_at": "2026-10-15T03:19:09.582040Z",
      "recorded_at": "2026-10-15T03:19:09.582040Z",
      "late": false,
      "content": {"refs": [], "text": "每周同步提出", "artifacts": [], "components": []},
      "detail": null,
      "action": "world_raise_issue",
      "action_id": "<receipt-30>",
      "supersedes_event_id": null,
      "corrected_by": [],
      "withdrawn_by": []
    },
    {
      "event_id": "<event-36>",
      "scope_id": "<scope>",
      "kind": "issue.routed",
      "class": "record",
      "category": null,
      "outcome": null,
      "disposition": null,
      "subject_refs": [
        {
          "block": "issues",
          "component": "issue:demo-<run>-1",
          "object_id": "<snapshot-1>",
          "revision_id": "<revision-17>",
          "object_version": 1,
          "ref": "<snapshot-1>@1#issues/issue:demo-<run>-1"
        },
        {
          "block": null,
          "component": null,
          "object_id": "<mission-1>",
          "revision_id": "<revision-23>",
          "object_version": 6,
          "ref": "<mission-1>@6"
        }
      ],
      "principal": {
        "principal_id": "<principal:tianshu>",
        "principal_type": "agent",
        "display_name": "天枢服务主体"
      },
      "on_behalf_of": null,
      "external_confirmation": null,
      "occurred_at": "2026-10-15T03:19:09.606426Z",
      "recorded_at": "2026-10-15T03:19:09.606426Z",
      "late": false,
      "content": null,
      "detail": {"to_principal_id": "<principal:eo-owner>"},
      "action": "world_route_issue",
      "action_id": "<receipt-31>",
      "supersedes_event_id": null,
      "corrected_by": [],
      "withdrawn_by": []
    },
    {
      "event_id": "<event-37>",
      "scope_id": "<scope>",
      "kind": "issue.owned",
      "class": "record",
      "category": null,
      "outcome": null,
      "disposition": null,
      "subject_refs": [
        {
          "block": "issues",
          "component": "issue:demo-<run>-1",
          "object_id": "<snapshot-1>",
          "revision_id": "<revision-17>",
          "object_version": 1,
          "ref": "<snapshot-1>@1#issues/issue:demo-<run>-1"
        },
        {
          "block": null,
          "component": null,
          "object_id": "<mission-1>",
          "revision_id": "<revision-23>",
          "object_version": 6,
          "ref": "<mission-1>@6"
        }
      ],
      "principal": {
        "principal_id": "<principal:tianshu>",
        "principal_type": "agent",
        "display_name": "天枢服务主体"
      },
      "on_behalf_of": {"principal_id": "<principal:eo-owner>", "display_name": "E&O Mission Owner"},
      "external_confirmation": {
        "external_record_id": "tianshu:own_issue:<run>-047",
        "external_confirmed_at": "2026-10-15T03:16:09Z"
      },
      "occurred_at": "2026-10-15T03:19:09.631557Z",
      "recorded_at": "2026-10-15T03:19:09.631557Z",
      "late": false,
      "content": null,
      "detail": null,
      "action": "world_own_issue",
      "action_id": "<receipt-32>",
      "supersedes_event_id": null,
      "corrected_by": [],
      "withdrawn_by": []
    },
    "……（截去 5 项）"
  ]
}
```


## 10. 取上下文

0.2 清单第十项：从 Mission 出发取上下文；有门的对象另带「形成时带入」。返回很长，下面截短了。

**从 Mission 出发取上下文**

`POST /v1/world/objects/<mission-1>/context`，身份：`tianshu`（天枢服务主体）

```json
{"question": "这个 Mission 为什么做、做什么、谁负责、现在怎样？"}
```

返回 `200`：

```json
{
  "contract_version": "tkos.world/0.3",
  "context_pack_id": "<context-pack-1>",
  "created_at": "2026-10-15T03:19:09.813417Z",
  "object_id": "<mission-1>",
  "question": "这个 Mission 为什么做、做什么、谁负责、现在怎样？",
  "context_pack": {
    "contract_version": "tkos.world/0.3",
    "question": "这个 Mission 为什么做、做什么、谁负责、现在怎样？",
    "start": "<mission-1>@6",
    "layers": [
      {
        "level": 0,
        "object": {
          "object_id": "<mission-1>",
          "object_type": "Mission",
          "type_display_name": "Mission",
          "title": "示例 <run> Mission",
          "version": 6,
          "ref": "<mission-1>@6",
          "pinned": {
            "object_id": "<mission-1>",
            "object_version": 6,
            "revision_id": "<revision-23>",
            "block": null,
            "component": null,
            "ref": "<mission-1>@6"
          },
          "lifecycle": {
            "status": "established",
            "display_name": "已成立",
            "event_id": "<event-25>",
            "upgraded_from": null
          },
          "formal": true,
          "responsible": {
            "roles": {"human": "OWNER"},
            "source": "attribute",
            "principals": [
              {
                "principal_id": "<principal:eo-owner>",
                "principal_type": "human",
                "display_name": "E&O Mission Owner"
              }
            ]
          }
        },
        "blocks": [
          {
            "id": "definition",
            "display_name": "战役定义",
            "kind": "definition",
            "class": "formal",
            "value": {
              "refs": [],
              "text": "示例：Mission 定义",
              "artifacts": [],
              "components": [
                {
                  "id": "m-ac1",
                  "refs": [
                    {
                      "block": "target",
                      "component": "pg-ac1",
                      "object_id": "<period-goal-1>",
                      "revision_id": "<revision-13>",
                      "object_version": 1,
                      "ref": "<period-goal-1>@1#target/pg-ac1"
                    }
                  ],
                  "text": "示例：交付可用",
                  "type": "acceptance_criterion",
                  "scope": null,
                  "artifacts": [],
                  "attributes": {},
                  "ref": "<mission-1>@6#definition/m-ac1",
                  "pinned": {
                    "object_id": "<mission-1>",
                    "object_version": 6,
                    "revision_id": "<revision-23>",
                    "block": "definition",
                    "component": "m-ac1",
                    "ref": "<mission-1>@6#definition/m-ac1"
                  }
                },
                "……（截去 2 项）"
              ]
            },
            "empty": false,
            "text": "示例：Mission 定义",
            "components": [
              {
                "id": "m-ac1",
                "refs": [
                  {
                    "block": "target",
                    "component": "pg-ac1",
                    "object_id": "<period-goal-1>",
                    "revision_id": "<revision-13>",
                    "object_version": 1,
                    "ref": "<period-goal-1>@1#target/pg-ac1"
                  }
                ],
                "text": "示例：交付可用",
                "type": "acceptance_criterion",
                "scope": null,
                "artifacts": [],
                "attributes": {},
                "ref": "<mission-1>@6#definition/m-ac1",
                "pinned": {
                  "object_id": "<mission-1>",
                  "object_version": 6,
                  "revision_id": "<revision-23>",
                  "block": "definition",
                  "component": "m-ac1",
                  "ref": "<mission-1>@6#definition/m-ac1"
                }
              },
              "……（截去 2 项）"
            ],
            "ref": "<mission-1>@6#definition",
            "pinned": {
              "object_id": "<mission-1>",
              "object_version": 6,
              "revision_id": "<revision-23>",
              "block": "definition",
              "component": null,
              "ref": "<mission-1>@6#definition"
            }
          },
          "……（截去 2 项）"
        ],
        "relations": [],
        "referenced_by": [],
        "hop": null,
        "state": {
          "object_id": "<snapshot-1>",
          "object_type": "StateSnapshot",
          "category": {"id": "time_record", "display_name": "时间记录"},
          "version": 1,
          "revision_id": "<revision-17>",
          "ref": "<snapshot-1>@1",
          "title": "示例 <run> 执行状态 2026-W42",
          "subject_ref": {
            "block": null,
            "component": null,
            "object_id": "<mission-1>",
            "revision_id": "<revision-16>",
            "object_version": 3,
            "ref": "<mission-1>@3"
          },
          "as_of": "2026-10-15T03:18:38Z",
          "period": "2026-10",
          "generator": {
            "principal_id": "<principal:tianshu>",
            "principal_type": "agent",
            "display_name": "天枢服务主体"
          },
          "source_event_refs": [
            {
              "event_id": "<event-15>",
              "ref": "event:<event-15>"
            }
          ],
          "payload_type": {"id": "execution_state", "display_name": "执行状态"},
          "blocks": [
            {
              "id": "current_state",
              "display_name": "当前状态",
              "kind": "state",
              "class": null,
              "value": null,
              "empty": true,
              "text": "当前状态：暂无",
              "components": [],
              "ref": "<snapshot-1>@1#current_state",
              "pinned": {
                "object_id": "<snapshot-1>",
                "object_version": 1,
                "revision_id": "<revision-17>",
                "block": "current_state",
                "component": null,
                "ref": "<snapshot-1>@1#current_state"
              }
            },
            "……（截去 5 项）"
          ],
          "unconfirmed": true,
          "pinned": {
            "object_id": "<snapshot-1>",
            "object_version": 1,
            "revision_id": "<revision-17>",
            "block": null,
            "component": null,
            "ref": "<snapshot-1>@1"
          }
        },
        "events": [
          {
            "event_id": "<event-42>",
            "scope_id": "<scope>",
            "kind": "issue.disposed",
            "class": "record",
            "category": null,
            "outcome": null,
            "disposition": "current_layer_action",
            "subject_refs": [
              {
                "block": "issues",
                "component": "issue:demo-<run>-1",
                "object_id": "<snapshot-1>",
                "revision_id": "<revision-17>",
                "object_version": 1,
                "ref": "<snapshot-1>@1#issues/issue:demo-<run>-1"
              },
              {
                "block": null,
                "component": null,
                "object_id": "<mission-1>",
                "revision_id": "<revision-23>",
                "object_version": 6,
                "ref": "<mission-1>@6"
              }
            ],
            "principal": {
              "principal_id": "<principal:tianshu>",
              "principal_type": "agent",
              "display_name": "天枢服务主体"
            },
            "on_behalf_of": {
              "principal_id": "<principal:eo-owner>",
              "display_name": "E&O Mission Owner"
            },
            "external_confirmation": {
              "external_record_id": "tianshu:dispose_issue:<run>-055",
              "external_confirmed_at": "2026-10-15T03:16:09Z"
            },
            "occurred_at": "2026-10-15T03:19:09.758192Z",
            "recorded_at": "2026-10-15T03:19:09.758192Z",
            "late": false,
            "content": {
              "refs": [],
              "text": "本层处理：在执行计划里加一条同步指派的计划条目",
              "artifacts": [],
              "components": []
            },
            "detail": null,
            "action": "world_dispose_issue",
            "action_id": "<receipt-37>",
            "supersedes_event_id": null,
            "corrected_by": [],
            "withdrawn_by": [],
            "ref": "event:<event-42>",
            "assignee": null
          },
          "……（截去 11 项）"
        ],
        "projection": {
          "id": "task_expectations",
          "display_name": "Task 预期结果与质量标准",
          "items": [
            {
              "object_id": "<task-1>",
              "object_type": "Task",
              "type_display_name": "Task",
              "title": "示例 <run> Task",
              "ref": "<task-1>@2",
              "pinned": {
                "object_id": "<task-1>",
                "object_version": 2,
                "revision_id": "<revision-22>",
                "block": null,
                "component": null,
                "ref": "<task-1>@2"
              },
              "components": [
                {
                  "id": "t-ac1",
                  "refs": [
                    {
                      "block": "definition",
                      "component": "m-ac1",
                      "object_id": "<mission-1>",
                      "revision_id": "<revision-20>",
                      "object_version": 5,
                      "ref": "<mission-1>@5#definition/m-ac1"
                    }
                  ],
                  "text": "示例：验收一",
                  "type": "acceptance_criterion",
                  "scope": null,
                  "artifacts": [],
                  "attributes": {},
                  "ref": "<task-1>@2#definition/t-ac1",
                  "pinned": {
                    "object_id": "<task-1>",
                    "object_version": 2,
                    "revision_id": "<revision-22>",
                    "block": "definition",
                    "component": "t-ac1",
                    "ref": "<task-1>@2#definition/t-ac1"
                  }
                }
              ]
            }
          ]
        }
      },
      "……（截去 5 项）"
    ],
    "carried": {"issues": []},
    "markdown": "# 上下文\n\n问题：这个 Mission 为什么做、做什么、谁负责、现在怎样？\n\n出发对象：`<mission-1>@6`\n\n## 六问指引\n按问题给出处，内容在下文各节。\n- 为什么：周期目标 `<period-goal-1>@2#alignment`、`<period-goal-1>@2#target` → 长期目标 `<long-term-goal-2>@1#target` → 公司级长期目标 `<long-term-goal-1>@1#target` → 责任单元 `<unit:eo>@4#definition` → 战略 `<strategy>@1#responsibility_structure` → 公司 `<company>@1#identity`\n- 做什么：当前对象 `<mission-1>@6#definition`、`<mission-1>@6#mission_plan`、`<mission-1>@6#execution_plan`；当前对象的投影项「Task 预期结果与质量标准」（1 项，读取时从下级对象投影）\n- 谁负责：当前对象 `<mission-1>@6`：E&O Mission Owner，指派事件 `event:<event-8>`（2026-10-15T03:19:08.309967Z，E&O DRI 指派给 E&O Mission Owner）\n- 现在怎样：当前对象 已成立（事件 `event:<event-25>`）；最新快照 当前对象 `<snapshot-1>@1`（快照都未经确认）\n- 发生了什么：窗口内没有外部事件；另有 12 条门、生命周期与其余记录事件\n- 凭什么：验收标准与约束 `<mission-1>@6#definition/m-ac1`、`<mission-1>@6#definition/m-time`、`<period-goal-1>@2#target/pg-ac1`、`<period-goal-1>@2#target/pg-time`；上层已确认 周期目标 `<period-goal-1>@2`、长期目标 `<long-term-goal-2>@1`、公司级长期目标 `<long-term-goal-1>@1`；文档链接在快照 `<snapshot-1>@1#materials`\n\n## 为什么\n\n### 周期目标·定位与承接 `<period-goal-1>@2#alignment`\n- 本周期必要性 `<period-goal-1>@2#alignment/pg-why`：示例：本期必要性（月度计划里写的）\n\n### 周期目标·目标定义 `<period-goal-1>@2#target`\n- 目标结果 / 战役结果 / 工作结果 `<period-goal-1>@2#target/pg-o1`：示例：本期结果\n  引用：`<long-term-goal-2>@1#target/uo-1`\n- 成功 / 验收标准 `<period-goal-1>@2#target/pg-ac1`：示例：本期验收\n- 时间边界 `<period-goal-1>@2#target/pg-time`：示例：本月底前\n\n### 长期目标·定位与承接 `<long-term-goal-2>@1#alignment`\n定位与承接：暂无\n\n### 长期目标·目标定义 `<long-term-goal-2>@1#target`\n- 目标结果 / 战役结果 / 工作结果 `<long-term-goal-2……（截去 4689 字）"
  },
  "plan": {
    "walked": [
      {
        "from": "<mission-1>@6",
        "field": "goal_ref",
        "pinned": "<period-goal-1>@1",
        "read": "<period-goal-1>@2"
      },
      "……（截去 4 项）"
    ],
    "hops": [
      {
        "from": "<long-term-goal-2>@1",
        "field": "goal_ref",
        "pinned": "<long-term-goal-1>@1",
        "read": "<long-term-goal-1>@1"
      }
    ],
    "shown_not_followed": [],
    "taken": [
      {"kind": "block", "level": 1, "key": "block:<period-goal-1>@2#alignment"},
      "……（截去 25 项）"
    ],
    "trimmed": [
      {"kind": "event", "level": 0, "key": "event:<event-24>", "reason": "over_level_cap"},
      "……（截去 5 项）"
    ],
    "state_and_events_from_levels": [0],
    "over_budget": false
  },
  "coverage": {
    "why": {
      "question": "为什么",
      "answered": true,
      "evidence": [{"ref": "<period-goal-1>@2#alignment/pg-why"}, "……（截去 10 项）"],
      "gap": null
    },
    "what": {
      "question": "做什么",
      "answered": true,
      "evidence": [{"ref": "<mission-1>@6#definition"}, "……（截去 5 项）"],
      "gap": null
    },
    "who": {
      "question": "谁负责",
      "answered": true,
      "evidence": [{"ref": "<mission-1>@6"}],
      "gap": null
    },
    "now": {
      "question": "现在怎样",
      "answered": true,
      "evidence": [{"ref": "<snapshot-1>@1"}],
      "gap": null
    },
    "happened": {
      "question": "发生了什么",
      "answered": true,
      "evidence": [{"ref": "event:<event-42>"}, "……（截去 11 项）"],
      "gap": null
    },
    "basis": {
      "question": "凭什么",
      "answered": true,
      "evidence": [{"ref": "<period-goal-1>@2#alignment/pg-why"}, "……（截去 7 项）"],
      "gap": null
    }
  },
  "budget": {
    "max_chars": 100000,
    "max_events_per_object": 10,
    "recent_days": 30,
    "window_start": "2026-09-15T03:19:09.789982Z",
    "used_chars": 8721,
    "estimated_tokens": 4361,
    "over_budget": false
  }
}
```


## 11. 典型错误

错误都在 prepare 就返回，库里不留任何记录。返回形状是 `{"error": {"code", "message"}}`。前五条同 0.2；后两条是 0.3 才有的：调 0.3 里已经没有的动作，和切换之后还声明 0.2 的写入（0.3 清单第八项）。

**块放在 payload 顶层（应在 `payload.blocks` 里）：422**

`POST /v1/actions/prepare`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_refresh_state",
  "contract_version": "tkos.world/0.3",
  "target": null,
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:057",
  "reason": "world-02 天枢接入示例",
  "params": {
    "declaration": {
      "scene": "<mission-1>@6",
      "trigger": "天枢每周同步",
      "human_acceptance": {"required": false}
    },
    "payload": {
      "title": "示例 <run> 执行状态（块放错）",
      "subject_ref": "<mission-1>@6",
      "as_of": "2026-10-15T11:19:04+08:00",
      "period": "2026-10",
      "payload_type": "execution_state",
      "source_event_refs": ["event:<event-15>"],
      "progress": {"text": "块应当放在 payload.blocks 里"}
    }
  }
}
```

返回 `422`：

```json
{
  "error": {
    "code": "INVALID_REQUEST",
    "message": "The snapshot does not satisfy the world 0.3 state shell or its payload type."
  }
}
```

**Agent 建对象：403（建对象不在 Agent 面上）；0.3 里代人建对象带 `on_behalf_of`，见第 7 节**

`POST /v1/actions/prepare`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_create_object",
  "contract_version": "tkos.world/0.3",
  "target": null,
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:058",
  "reason": "world-02 天枢接入示例",
  "params": {
    "domain_id": "<domain:eo>",
    "object_type": "Task",
    "payload": {"title": "示例 <run> 天枢建的 Task", "parent_ref": "<mission-1>@6", "blocks": {}},
    "declaration": {
      "scene": "<mission-1>@6",
      "trigger": "天枢每周同步",
      "human_acceptance": {"required": false}
    }
  }
}
```

返回 `403`：

```json
{
  "error": {
    "code": "FORBIDDEN",
    "message": "An Agent does not create objects; creation is not on the Agent face."
  }
}
```

**天枢改责任单元的外部引用：403（单元没有门，天枢不是它的责任人；单元的外部引用由 E&O 写）**

`POST /v1/actions/prepare`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_revise_object",
  "contract_version": "tkos.world/0.3",
  "target": {"object_id": "<unit:eo>", "revision_id": "<revision-9>", "expected_version": 5},
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:059",
  "reason": "world-02 天枢接入示例",
  "params": {
    "payload": {"external_refs": [{"system": "tianshu", "id": "capability:05"}]},
    "declaration": {
      "scene": "<unit:eo>@4",
      "trigger": "天枢能力域关联本体责任单元",
      "human_acceptance": {"required": false}
    }
  }
}
```

返回 `403`：

```json
{
  "error": {
    "code": "FORBIDDEN",
    "message": "Only a responsible person up the spine writes this object; the activity blocks and attributes of a gated object also a responsible below it or an Agent of its domain."
  }
}
```

**委托不含该族：E&O DRI 只登记了门，天枢代他指派 Mission DRI 是 403**

`POST /v1/actions/prepare`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_assign",
  "contract_version": "tkos.world/0.3",
  "target": {"object_id": "<mission-1>", "revision_id": "<revision-23>", "expected_version": 7},
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:061",
  "reason": "world-02 天枢接入示例",
  "params": {
    "principal_id": "<principal:eo-owner>",
    "on_behalf_of": {
      "principal_id": "<principal:eo-dri>",
      "external_record_id": "tianshu:assign-owner:<run>-060",
      "external_confirmed_at": "2026-10-15T11:16:09+08:00"
    }
  }
}
```

返回 `403`：

```json
{
  "error": {
    "code": "FORBIDDEN",
    "message": "No delegation in force lets this service principal record this family of actions in this domain on behalf of that person."
  }
}
```

**同一外部引用挂到第二个对象：409（错误信息写出已有这一对的对象）**

`POST /v1/actions/prepare`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_revise_object",
  "contract_version": "tkos.world/0.3",
  "target": {"object_id": "<period-goal-1>", "revision_id": "<revision-18>", "expected_version": 3},
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:062",
  "reason": "world-02 天枢接入示例",
  "params": {
    "payload": {"external_refs": [{"system": "tianshu", "id": "mission:demo-<run>"}]},
    "declaration": {
      "scene": "<period-goal-1>@2",
      "trigger": "天枢 Mission 关联本体",
      "human_acceptance": {"required": false}
    }
  }
}
```

返回 `409`：

```json
{
  "error": {
    "code": "INVALID_STATE",
    "message": "The external reference (tianshu, mission:demo-<run>) already points to object <mission-1> in this scope."
  }
}
```

**声明 0.3 调验收通过（`world_accept`）：0.3 的接口里没有这个动作，422（退回 `world_reject` 同样）；打回改为提问题**

`POST /v1/actions/prepare`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_accept",
  "contract_version": "tkos.world/0.3",
  "target": {"object_id": "<task-1>", "revision_id": "<revision-22>", "expected_version": 7},
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:064",
  "reason": "world-02 天枢接入示例",
  "params": {
    "on_behalf_of": {
      "principal_id": "<principal:eo-owner>",
      "external_record_id": "tianshu:accept:<run>-063",
      "external_confirmed_at": "2026-10-15T11:16:09+08:00"
    }
  }
}
```

返回 `422`：

```json
{"error": {"code": "INVALID_REQUEST", "message": "Request does not match the governed API schema"}}
```

**切换之后还声明 `tkos.world/0.2`：有目标的写入 409 `PROTOCOL_BINDING_CONFLICT`（别的路径的错误码见 0.3 清单第八项）**

`POST /v1/actions/prepare`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_revise_object",
  "contract_version": "tkos.world/0.2",
  "target": {"object_id": "<mission-1>", "revision_id": "<revision-23>", "expected_version": 7},
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:065",
  "reason": "world-02 天枢接入示例",
  "params": {
    "payload": {"external_refs": [{"system": "tianshu", "id": "mission:demo-<run>"}]},
    "declaration": {
      "scene": "<mission-1>@6",
      "trigger": "天枢 Mission 关联本体",
      "human_acceptance": {"required": false}
    }
  }
}
```

返回 `409`：

```json
{
  "error": {
    "code": "PROTOCOL_BINDING_CONFLICT",
    "message": "A referenced object is registered under a conflicting protocol."
  }
}
```


## 12. Task 计划确认之后的改动：确认 Task 改动、确认治理点变更

0.3 清单第三项：Task 计划确认之后，Task DRI 改了工作结果或验收标准，读侧 `business.pending_change` 列出待确认的组件，Mission DRI 记一条确认 Task 改动（`world_confirm_task_change`，门族）之后 Task 才能确认完成；删掉治理点或改它的判断人，要先由有权 DRI 记确认治理点变更（`world_confirm_checkpoint_change`，门族，带四项说明），一条确认放行一次删改。判断人在 Task 之上的治理点由 Mission DRI 记（决 0.3-9），这里的判断人就是 Mission DRI。另建一个 Task 来演示，修订都由天枢按 Task DRI 的修订族委托代记。

**天枢代 Mission DRI 建第二个 Task：Task 计划块 `task_plan` 里有一个治理点，判断人（`judge`）是 Mission DRI**

`POST /v1/actions`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_create_object",
  "contract_version": "tkos.world/0.3",
  "target": null,
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:067",
  "reason": "world-02 天枢接入示例",
  "params": {
    "domain_id": "<domain:eo>",
    "object_type": "Task",
    "on_behalf_of": {
      "principal_id": "<principal:eo-owner>",
      "external_record_id": "tianshu:task-create:<run>-066",
      "external_confirmed_at": "2026-10-15T11:16:10+08:00"
    },
    "payload": {
      "title": "示例 <run> Task 二",
      "parent_ref": "<mission-1>@6",
      "blocks": {
        "definition": {
          "text": "示例：第二个 Task",
          "components": [
            {
              "id": "t2-out",
              "type": "outcome",
              "text": "示例：工作结果"
            },
            {
              "id": "t2-ac1",
              "type": "acceptance_criterion",
              "text": "示例：验收一"
            }
          ]
        },
        "task_plan": {
          "components": [
            {
              "id": "t2-gp1",
              "type": "governance_point",
              "text": "示例：上线前由 Mission DRI 把关",
              "attributes": {
                "judge": "<principal:eo-owner>"
              }
            }
          ]
        },
        "plan": {
          "components": [
            {
              "id": "t2-p1",
              "type": "plan_item",
              "text": "示例：先做一段"
            }
          ]
        }
      }
    }
  }
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-38>",
  "action_type": "world_create_object",
  "actor_id": "<principal:tianshu>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "ref": "<task-2>@1",
    "version": 1,
    "event_id": "<event-44>",
    "domain_id": "<domain:eo>",
    "object_id": "<task-2>",
    "revision_id": "<revision-24>",
    "on_behalf_of": {
      "principal_id": "<principal:eo-owner>",
      "external_record_id": "tianshu:task-create:<run>-066",
      "delegation_event_id": "<event-20>",
      "external_confirmed_at": "2026-10-15T03:16:10Z"
    },
    "contract_version": "tkos.world/0.3",
    "responsible_through": "<mission-1>",
    "referenced_object_ids": ["<mission-1>", "<task-2>"],
    "required_assignment_ids": ["<assignment:eo-owner:OWNER@eo>"]
  },
  "object_versions": [{"object_id": "<task-2>", "object_version": 1}],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:10.074792+00:00"
}
```

**Task 计划确认之后，代 Task DRI 改验收标准（修订族，代记不带写入声明）**

`POST /v1/actions`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_revise_object",
  "contract_version": "tkos.world/0.3",
  "target": {"object_id": "<task-2>", "revision_id": "<revision-25>", "expected_version": 3},
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:073",
  "reason": "world-02 天枢接入示例",
  "params": {
    "payload": {
      "blocks": {
        "definition": {
          "components": [
            {
              "id": "t2-ac1",
              "type": "acceptance_criterion",
              "text": "示例：验收一，另加性能要求"
            }
          ]
        }
      }
    },
    "on_behalf_of": {
      "principal_id": "<principal:eo-ic>",
      "external_record_id": "tianshu:task-revise:<run>-072",
      "external_confirmed_at": "2026-10-15T11:16:10+08:00"
    }
  }
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-41>",
  "action_type": "world_revise_object",
  "actor_id": "<principal:tianshu>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "ref": "<task-2>@3",
    "version": 3,
    "event_id": "<event-47>",
    "domain_id": "<domain:eo>",
    "object_id": "<task-2>",
    "revision_id": "<revision-26>",
    "on_behalf_of": {
      "principal_id": "<principal:eo-ic>",
      "external_record_id": "tianshu:task-revise:<run>-072",
      "delegation_event_id": "<event-21>",
      "external_confirmed_at": "2026-10-15T03:16:10Z"
    },
    "contract_version": "tkos.world/0.3",
    "responsible_through": "<task-2>",
    "referenced_object_ids": ["<mission-1>", "<task-2>"],
    "required_assignment_ids": ["<assignment:eo-ic:IC@eo>"]
  },
  "object_versions": [{"object_id": "<task-2>", "object_version": 4}],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:10.212555+00:00"
}
```

**取 Task：`business.pending_change` 列出待 Mission DRI 确认的组件**

`GET /v1/world/objects/<task-2>`，身份：`tianshu`（天枢服务主体）

返回 `200`（只列 `business.pending_change`）：

```json
{"business": {"pending_change": {"since_version": 2, "components": ["t2-ac1"]}}}
```

**代 Mission DRI 确认 Task 改动（门族），钉住改后的修订**

`POST /v1/actions`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_confirm_task_change",
  "contract_version": "tkos.world/0.3",
  "target": {"object_id": "<task-2>", "revision_id": "<revision-26>", "expected_version": 4},
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:075",
  "reason": "world-02 天枢接入示例",
  "params": {
    "content": {"text": "同意加上性能要求"},
    "on_behalf_of": {
      "principal_id": "<principal:eo-owner>",
      "external_record_id": "tianshu:task-change-confirm:<run>-074",
      "external_confirmed_at": "2026-10-15T11:16:10+08:00"
    }
  }
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-42>",
  "action_type": "world_confirm_task_change",
  "actor_id": "<principal:tianshu>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "ref": "<task-2>@3",
    "version": 3,
    "event_id": "<event-48>",
    "domain_id": "<domain:eo>",
    "object_id": "<task-2>",
    "revision_id": "<revision-26>",
    "on_behalf_of": {
      "principal_id": "<principal:eo-owner>",
      "external_record_id": "tianshu:task-change-confirm:<run>-074",
      "delegation_event_id": "<event-20>",
      "external_confirmed_at": "2026-10-15T03:16:10Z"
    },
    "contract_version": "tkos.world/0.3",
    "responsible_through": "<mission-1>",
    "referenced_object_ids": ["<task-2>"],
    "required_assignment_ids": ["<assignment:eo-owner:OWNER@eo>"]
  },
  "object_versions": [{"object_id": "<task-2>", "object_version": 5}],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:10.271196+00:00"
}
```

**没有确认在先就删治理点：409（守卫 `checkpoint_change_confirmed`，错误信息写出组件 id）**

`POST /v1/actions/prepare`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_revise_object",
  "contract_version": "tkos.world/0.3",
  "target": {"object_id": "<task-2>", "revision_id": "<revision-26>", "expected_version": 5},
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:077",
  "reason": "world-02 天枢接入示例",
  "params": {
    "payload": {"blocks": {"task_plan": {"components": [{"id": "t2-gp1", "removed": true}]}}},
    "on_behalf_of": {
      "principal_id": "<principal:eo-ic>",
      "external_record_id": "tianshu:task-revise:<run>-076",
      "external_confirmed_at": "2026-10-15T11:16:10+08:00"
    }
  }
}
```

返回 `409`：

```json
{
  "error": {
    "code": "INVALID_STATE",
    "message": "world_revise_object needs checkpoint_change_confirmed: removing a governance point or changing its judge after the Task plan is confirmed needs a confirmation of that change first (t2-gp1)."
  }
}
```

**代 Mission DRI 确认治理点变更（门族；判断人在 Task 之上，由 Mission DRI 记），带四项说明**

`POST /v1/actions`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_confirm_checkpoint_change",
  "contract_version": "tkos.world/0.3",
  "target": {"object_id": "<task-2>", "revision_id": "<revision-26>", "expected_version": 5},
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:079",
  "reason": "world-02 天枢接入示例",
  "params": {
    "checkpoint_ref": "<task-2>@3#task_plan/t2-gp1",
    "explanation": {
      "purpose": "原来要在上线前由 Mission DRI 把关数据口径。",
      "evidence": "口径已在周会上书面确认，见会议事件。",
      "residual_risk": "口径以后再变时没有单独把关。",
      "fallback": "口径变更改走问题上报。"
    },
    "on_behalf_of": {
      "principal_id": "<principal:eo-owner>",
      "external_record_id": "tianshu:checkpoint-change:<run>-078",
      "external_confirmed_at": "2026-10-15T11:16:10+08:00"
    }
  }
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-43>",
  "action_type": "world_confirm_checkpoint_change",
  "actor_id": "<principal:tianshu>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "ref": "<task-2>@3",
    "version": 3,
    "event_id": "<event-49>",
    "domain_id": "<domain:eo>",
    "object_id": "<task-2>",
    "revision_id": "<revision-26>",
    "on_behalf_of": {
      "principal_id": "<principal:eo-owner>",
      "external_record_id": "tianshu:checkpoint-change:<run>-078",
      "delegation_event_id": "<event-20>",
      "external_confirmed_at": "2026-10-15T03:16:10Z"
    },
    "contract_version": "tkos.world/0.3",
    "responsible_through": "<mission-1>",
    "referenced_object_ids": ["<task-2>"],
    "required_assignment_ids": ["<assignment:eo-owner:OWNER@eo>"]
  },
  "object_versions": [{"object_id": "<task-2>", "object_version": 6}],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:10.378126+00:00"
}
```

**再代 Task DRI 删掉这个治理点：放行**

`POST /v1/actions`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_revise_object",
  "contract_version": "tkos.world/0.3",
  "target": {"object_id": "<task-2>", "revision_id": "<revision-26>", "expected_version": 6},
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:081",
  "reason": "world-02 天枢接入示例",
  "params": {
    "payload": {"blocks": {"task_plan": {"components": [{"id": "t2-gp1", "removed": true}]}}},
    "on_behalf_of": {
      "principal_id": "<principal:eo-ic>",
      "external_record_id": "tianshu:task-revise:<run>-080",
      "external_confirmed_at": "2026-10-15T11:16:10+08:00"
    }
  }
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-44>",
  "action_type": "world_revise_object",
  "actor_id": "<principal:tianshu>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "ref": "<task-2>@4",
    "version": 4,
    "event_id": "<event-50>",
    "domain_id": "<domain:eo>",
    "object_id": "<task-2>",
    "revision_id": "<revision-27>",
    "on_behalf_of": {
      "principal_id": "<principal:eo-ic>",
      "external_record_id": "tianshu:task-revise:<run>-080",
      "delegation_event_id": "<event-21>",
      "external_confirmed_at": "2026-10-15T03:16:10Z"
    },
    "contract_version": "tkos.world/0.3",
    "responsible_through": "<task-2>",
    "referenced_object_ids": ["<mission-1>", "<task-2>"],
    "required_assignment_ids": ["<assignment:eo-ic:IC@eo>"]
  },
  "object_versions": [{"object_id": "<task-2>", "object_version": 7}],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:10.424963+00:00"
}
```


## 13. 再确认 Mission 与基线

0.3 清单第三、七项：取对象的 `business.baseline` 是 Mission 的基线（最近一次立项确认、再确认或一轮写回钉住的版本），`changes` 列出 Mission 计划与 Task 全景相对基线改了的组件。RU DRI 再确认 Mission（`world_reconfirm_mission`，门族，这里由天枢代记）把当前版本定为新基线：不带候选、不出新修订、状态不变。

**取 Mission：`business.baseline` 钉在任务卡确认时的版本，`changes` 列出之后 Task 全景的变化**

`GET /v1/world/objects/<mission-1>`，身份：`tianshu`（天枢服务主体）

返回 `200`（只列 `business.baseline`）：

```json
{
  "business": {
    "baseline": {
      "confirmed_event_id": "<event-25>",
      "confirmed_version": 4,
      "current_version": 6,
      "changes": [
        {
          "block": "execution_plan",
          "component_id": "todo:<todo-uuid>",
          "change": "rewritten"
        },
        {
          "block": "execution_plan",
          "component_id": "plan:demo-<run>-1",
          "change": "added"
        }
      ]
    }
  }
}
```

**代 RU DRI 再确认 Mission（门族）：把当前版本定为新基线，不出新修订**

`POST /v1/actions`，身份：`tianshu`（天枢服务主体）

```json
{
  "action_type": "world_reconfirm_mission",
  "contract_version": "tkos.world/0.3",
  "target": {"object_id": "<mission-1>", "revision_id": "<revision-23>", "expected_version": 7},
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:083",
  "reason": "world-02 天枢接入示例",
  "params": {
    "content": {"text": "按当前 Task 全景继续"},
    "on_behalf_of": {
      "principal_id": "<principal:eo-dri>",
      "external_record_id": "tianshu:mission-reconfirm:<run>-082",
      "external_confirmed_at": "2026-10-15T11:16:10+08:00"
    }
  }
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-45>",
  "action_type": "world_reconfirm_mission",
  "actor_id": "<principal:tianshu>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "ref": "<mission-1>@6",
    "version": 6,
    "event_id": "<event-51>",
    "domain_id": "<domain:eo>",
    "object_id": "<mission-1>",
    "revision_id": "<revision-23>",
    "on_behalf_of": {
      "principal_id": "<principal:eo-dri>",
      "external_record_id": "tianshu:mission-reconfirm:<run>-082",
      "delegation_event_id": "<event-19>",
      "external_confirmed_at": "2026-10-15T03:16:10Z"
    },
    "contract_version": "tkos.world/0.3",
    "referenced_object_ids": ["<mission-1>"],
    "required_assignment_ids": ["<assignment:eo-dri:DOMAIN_DRI@eo>"]
  },
  "object_versions": [{"object_id": "<mission-1>", "object_version": 8}],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:10.500779+00:00"
}
```

**再取 Mission：基线移到再确认钉住的版本，`changes` 为空，版本不变**

`GET /v1/world/objects/<mission-1>`，身份：`tianshu`（天枢服务主体）

返回 `200`（只列 `business.baseline`）：

```json
{
  "business": {
    "baseline": {
      "confirmed_event_id": "<event-51>",
      "confirmed_version": 6,
      "current_version": 6,
      "changes": []
    }
  }
}
```


## 收尾：撤销委托

委托人本人撤销委托，引用登记那条事件，即时生效。每个人的撤销请求形状相同，只列第一条。

**CEO 本人撤销委托**

`POST /v1/actions`，身份：`ceo`（CEO）

```json
{
  "action_type": "world_revoke_delegation",
  "contract_version": "tkos.world/0.3",
  "target": null,
  "expected_versions": [],
  "idempotency_key": "world-02-examples:<run>:084",
  "reason": "world-02 天枢接入示例",
  "params": {"delegation_event_id": "<event-18>"}
}
```

返回 `200`：

```json
{
  "receipt_id": "<receipt-46>",
  "action_type": "world_revoke_delegation",
  "actor_id": "<principal:ceo>",
  "auth_epoch": 5,
  "status": "committed",
  "result": {
    "detail": {"delegation_event_id": "<event-18>"},
    "event_id": "<event-52>",
    "domain_id": "<domain:company>",
    "subject_refs": [
      {
        "ref": "<company>@1",
        "block": null,
        "component": null,
        "object_id": "<company>",
        "revision_id": "<revision-10>",
        "object_version": 1
      }
    ],
    "contract_version": "tkos.world/0.3",
    "referenced_object_ids": ["<company>"],
    "required_assignment_ids": []
  },
  "object_versions": [],
  "effect_task_ids": [],
  "recorded_at": "2026-10-15T03:19:10.550514+00:00"
}
```
