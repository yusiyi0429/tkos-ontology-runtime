"""tkos.world/0.3 独立验收矩阵（票 #176）：由 0.3 登记（与升级要解释的 0.2 登记）推出矩阵的格，把每条检查归到格上，判覆盖。

格分票面十六项：
- 每个动作（0.3 登记的全部动作）× {通过, 拒绝}；
- 每张 0.3 状态表（登记 ``lifecycles`` 与 ``issue.lifecycle``）的每一行 × {进入, 拒绝, 幂等}，定义同 0.2；
- 每个守卫（登记 ``guards``）× {成立时放行, 不成立时拒绝}；
- 升级的对照表：0.2 登记里每个类型的每个状态（加 Issue）升级后读成什么（契约 0.3 第 1.3 节）；
- 其余各项（读侧、分界上的规则、没切的客户端、回执重放、控制面、数据库约束、跨版本查询、结构化字段、代记、计划改动的
  规则、Agent 面、同库回归）的主题格，能从登记枚举的就从登记推（0.2 的动作与它们在第 1.2 节的错误码、带一轮的类型、
  形成期带候选的类型、0.2 与 0.3 各自独有的事件种类、0.3 新增的组件类型与属性、委托的动作族）。

``CHECKS`` 是「场景 → 检查名 → 它证明的格」的对照，每条检查只属于一个场景（报告里的组），可以不证明任何格，但必须列在
这里。``NOT_APPLICABLE`` 写明理由的格不算未覆盖。本模块只读两版登记，不导入被测实现。
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = json.loads((ROOT / 'docs/contracts/world-registry-0.3.json').read_text())
REGISTRY_02 = json.loads((ROOT / 'docs/contracts/world-registry-0.2.json').read_text())

SOURCES = {
    'protocol': 'tkos.world/0.3',
    'ticket': 'GitHub issue #176',
    'decision': 'docs/adr/0011-world-03-in-place-upgrade.md',
    'contract': 'docs/contracts/tkos-world-0.3.md',
    'registry': 'docs/contracts/world-registry-0.3.json',
    'registry_0_2': 'docs/contracts/world-registry-0.2.json',
}

# ------------------------------------------------------------------ 票面十六项
ITEMS = {
    'actions': '每个动作至少一条通过、一条拒绝',
    'lifecycles': '每张 0.3 状态表的每一格（进入、拒绝、幂等）',
    'guards': '每个守卫成立时放行、不成立时拒绝',
    'upgrade_mapping': '升级的对照表：每个 0.2 状态升级后读成什么',
    'read_side': '0.3 读侧：解释标签、升级前的状态、按行的版本读事件',
    'boundary': '分界上的规则（契约 0.3 第 1.4 节）',
    'unswitched_clients': '没切的客户端：0.2 的请求按路径被拒（契约 0.3 第 1.2 节）',
    'replay': '回执重放',
    'control_plane': '原地升级的控制面',
    'database': '迁移 0041 的绑定门与事件约束',
    'cross_version': '跨版本查询：0.2 的行在 0.3 里照常算数',
    'structured_fields': '结构化字段（0.3 新增的组件类型、属性与快照块）',
    'delegation': '代记：0.3 的动作族、登记、撤销与拒绝',
    'plan_rules': '计划改动的规则：DRI 维护块、带计划的一轮、基线、Task 改动确认',
    'agent_face': 'MCP 与命令行的 0.3 Agent 面',
    'regression': '同库回归：没升级的 0.2 scope 照常；0.1 的写入已退役，留下的 0.1 scope 照旧能读',
}
ACTION_KINDS = {'passes': '通过', 'refused': '拒绝'}
ROW_KINDS = {'enter': '进入', 'refused': '拒绝', 'idempotent': '幂等'}
GUARD_KINDS = {'holds': '成立时放行', 'refuses': '不成立时拒绝（INVALID_STATE）'}
TYPE_NAMES = {**{item['type']: item['display_name'] for item in REGISTRY['objects']}, 'Issue': '问题'}
SNAKE = {'Strategy': 'strategy', 'LongTermGoal': 'long_term_goal', 'PeriodGoal': 'period_goal', 'Mission': 'mission',
         'Task': 'task', 'Activity': 'activity', 'Issue': 'issue'}

# 契约 0.3 第 1.3 节的对照表（0.2 状态 → 0.3 状态），只列改了的；没列的同名。抄自契约正文，不从被测实现推。
MAPPED = {('Activity', 'delivered'): 'closed', ('Activity', 'adjusting'): 'in_progress',
          ('Task', 'delivered'): 'in_progress', ('Task', 'adjusting'): 'in_progress',
          ('Mission', 'delivered'): 'in_progress', ('Mission', 'adjusting'): 'in_progress'}


def tables(registry=REGISTRY):
    """状态表：各类对象的（登记 lifecycles），加 Issue 的（issue.lifecycle）。"""
    return {**registry['lifecycles'], 'Issue': registry['issue']['lifecycle']}


def row_key(object_type, row):
    """状态表一行的键：<类型>:<起始>><进入>:<动作>[:<结果>][:<处置>]（同 0.2）。"""
    key = f"{object_type}:{row['from']}>{row['to']}:{row['action']}"
    return key + ''.join(':' + value for value in (row['outcome'], row['disposition']) if value)


def cell_check(object_type, row, kind):
    """state_cells 场景为这一行这一栏记的检查名（同 0.2）。"""
    extra = ''.join('_' + value for value in (row['outcome'], row['disposition']) if value)
    return f"cell_{SNAKE[object_type]}_{row['from']}_{row['action'][len('world_'):]}{extra}_to_{row['to']}_{kind}"


def rows(registry=REGISTRY):
    """全部状态表行：[(类型, 行)]，按登记顺序。"""
    return [(object_type, row) for object_type, spec in tables(registry).items() for row in spec['transitions']]


def mapped(object_type, state):
    """0.2 的这个状态升级后读成的 0.3 状态（契约 0.3 第 1.3 节）。"""
    return MAPPED.get((object_type, state), state)


def states_02(registry_02=REGISTRY_02):
    """升级要解释的 0.2 状态：[(类型, 状态)]，各类对象的加 Issue 的，按登记顺序。"""
    return [(object_type, state['id']) for object_type, spec in tables(registry_02).items()
            for state in spec['states']]


def mapping_check(object_type, state):
    """mapping 场景为这个 0.2 状态记的检查名。"""
    return f'mapping_{SNAKE[object_type]}_{state}_reads_as_{mapped(object_type, state)}'


def unswitched_code(action, registry_02=REGISTRY_02, registry=REGISTRY):
    """没切的客户端（请求声明 0.2）对升级后的 scope 记这个 0.2 动作时拿到的错误码（契约 0.3 第 1.2 节，ADR-0011 决定 4）：
    建对象、写快照看所在域的默认契约；有目标的动作先按 0.3 的激活策略判权（0.3 已去掉的动作在这一步就是 FORBIDDEN），
    再由目标动作闸门比对声明的版本与对象的绑定；其余（外部事件、委托、问题）先查 0.2 的支持登记，写开关已关。"""
    spec = {item['action']: item for item in registry_02['actions']}[action]
    if action in ('world_create_object', 'world_refresh_state'):
        return 'PROTOCOL_NOT_SUPPORTED'
    if spec['target_types']:
        kept = {item['action'] for item in registry['actions']}
        return 'PROTOCOL_BINDING_CONFLICT' if action in kept else 'FORBIDDEN'
    return 'PROTOCOL_WRITE_DISABLED'


def unswitched_check(action):
    """unswitched_clients 场景为这个 0.2 动作记的检查名。"""
    return f'unswitched_{action[len("world_"):]}_is_refused_with_{unswitched_code(action).lower()}'


def kinds_only_in(registry, other):
    """registry 有、other 没有的事件种类，按登记顺序。"""
    theirs = {item['kind'] for item in other['event_kinds']}
    return [item['kind'] for item in registry['event_kinds'] if item['kind'] not in theirs]


def newly_delegable_kinds(registry=REGISTRY, registry_02=REGISTRY_02):
    """0.2 也有、0.3 才可以代记的事件种类（0.3 新增的建对象、修订两族带来的）：0.2 的行代记它们要被拒。0.3 独有的种类
    在 0.2 的行上本来就被种类约束拒，不重复列。"""
    def delegable(reg):
        kinds = {item['action']: item['event_kind'] for item in reg['actions']}
        return {kinds[action] for family in reg['delegation']['families'] for action in family['actions']}
    shared = {item['kind'] for item in registry_02['event_kinds']}
    before = delegable(registry_02)
    return [item['kind'] for item in registry['event_kinds']
            if item['kind'] in delegable(registry) and item['kind'] in shared and item['kind'] not in before]


def kind_token(kind):
    return kind.replace('.', '_')


def structured(registry=REGISTRY, registry_02=REGISTRY_02):
    """0.3 新增的结构化字段（契约 0.3 第 4 节）：{组件类型: [格]}，含新组件类型本身与各类型新增的属性；快照 payload 的
    新块另列在 '__payload__' 下。"""
    old = {item['id']: item for item in registry_02['components']['types']}
    found = {}
    for item in registry['components']['types']:
        cells = [] if item['id'] in old else [f"structured:component:{item['id']}"]
        before = {attribute['id'] for attribute in old.get(item['id'], {}).get('attributes', [])}
        cells += [f"structured:attribute:{item['id']}.{attribute['id']}" for attribute in item['attributes']
                  if attribute['id'] not in before]
        if cells:
            found[item['id']] = cells
    payloads = {item['id']: {block['id'] for block in item['blocks']} for item in registry_02['state']['payload_types']}
    found['__payload__'] = [f"structured:payload_block:{item['id']}.{block['id']}"
                            for item in registry['state']['payload_types'] for block in item['blocks']
                            if block['id'] not in payloads.get(item['id'], set())]
    return found


def rounds_02(registry_02=REGISTRY_02):
    """0.2 里能开一轮的类型（登记 rounds.opened_by 不为空）。长期目标没有开轮动作，不在其中。"""
    return [t for t, spec in registry_02['lifecycles'].items() if (spec.get('rounds') or {}).get('opened_by')]


def formation_candidates_02(registry_02=REGISTRY_02):
    """0.2 里承诺时带候选、确认接受才写回的类型（登记 rounds.candidate_carried_by 是承诺动作）。"""
    return [t for t, spec in registry_02['lifecycles'].items()
            if (spec.get('rounds') or {}).get('candidate_carried_by', '').startswith('world_commit_')]


# ------------------------------------------------------------------ 主题格
def topic_cells(registry=REGISTRY, registry_02=REGISTRY_02):
    """票面除动作与状态表以外各项的格 → 中文说明。"""
    cells = {}
    cells['guards'] = {f"guard:{item['id']}:{kind}": f"守卫 {item['id']}（{item['description']}）：{text}"
                       for item in registry['guards'] for kind, text in GUARD_KINDS.items()}
    states = {t: {s['id']: s['display_name'] for s in spec['states']} for t, spec in tables(registry_02).items()}
    states_03 = {t: {s['id']: s['display_name'] for s in spec['states']} for t, spec in tables(registry).items()}
    cells['upgrade_mapping'] = {
        **{f'mapping:{t}:{s}': (f"{TYPE_NAMES[t]} 升级前{states[t][s]} → 升级后{states_03[t][mapped(t, s)]}：状态、"
                                f"推出它的事件{'不变，读侧标出升级前的状态' if mapped(t, s) != s else '与 upgraded_from（为空）不变'}")
           for t, s in states_02(registry_02)},
        'mapping:no_events_written': '升级不记事件、不写回执：分界由事件行的版本标出，切换时刻在追加的绑定行里',
        'mapping:rounds_and_formal_carried': '进行中的一轮、正式内容指针与形成期候选原样带过去',
        'mapping:upgraded_from_cleared_and_restored': '0.3 的事件推出新状态后 upgraded_from 去掉，撤回它回到映射出的状态时重新出现',
        'mapping:dry_run_counts': '干跑按（类型、0.2 状态、0.3 状态）计数，另数形成期候选，每个对象映射成什么，与 0.2 读出的状态一致',
        'mapping:dry_run_open_rounds': '干跑数出的带过去的一轮与 0.2 读出的进行中的一轮一致（含 Strategy 在草稿、已达成判断时'
                                       '指定本轮开的一轮，契约 0.3 第 10.1、1.4 节）',
    }
    cells['read_side'] = {
        'read:interpretation': '升级后每个对象的解释标签是 world_v0_3、契约版本 0.3',
        'read:upgraded_from:object': '取对象的生命周期带 upgraded_from（被映射的才有）',
        'read:upgraded_from:list': '列对象的对象头带 upgraded_from',
        'read:upgraded_from:context': '取上下文的表头写明升级前的状态',
        'read:events_by_row_version': '取事件按每一行的版本解释种类（0.2 的验收通过、退回照常读出）',
    }
    withdrawal = {'gate': '门事件', 'lifecycle': '生命周期事件'}
    boundary = {f'boundary:withdrawal:{name}': f'升级前记的{withdrawal[name]}，升级后不能撤回'
                for name in registry['rules']['withdrawal']['classes']}
    for t in rounds_02(registry_02):
        boundary[f'boundary:round:{t}'] = f'{TYPE_NAMES[t]}：0.2 开的一轮原样延续，由 0.3 的确认写回候选'
        for state in registry_02['lifecycles'][t]['rounds']['allowed_in']:
            if mapped(t, state) != state:
                boundary[f'boundary:round:{t}:opened_in:{state}'] = (
                    f'{TYPE_NAMES[t]}：开在{states[t][state]}的一轮，对象映射到{states_03[t][mapped(t, state)]}后照样延续、写回')
    boundary['boundary:round:Mission:voided_by_completion'] = '一轮进行中 Mission DRI 确认完成，这一轮作废（10/14 定）'
    for t in formation_candidates_02(registry_02):
        boundary[f'boundary:formation_candidate:{t}'] = f'{TYPE_NAMES[t]}：0.2 承诺时带的候选随对象带过去，0.3 确认接受时写回'
    boundary['boundary:formation_candidate:returned_void'] = '带过去的候选在 0.3 里被退回即作废'
    boundary['boundary:task_plan:not_started'] = '升级时已指派、还没开始的 Task，开始前要先确认 Task 计划'
    boundary['boundary:task_plan:started'] = '升级时已经开始的 Task 不补确认，可以直接确认完成'
    boundary['boundary:baseline'] = '0.2 成立的 Mission，基线取立项确认事件钉住的修订'
    for family in registry_02['delegation']['families']:
        boundary[f"boundary:delegation:{family['id']}"] = f"0.2 登记的{family['display_name']}族委托升级后照常代记"
    boundary['boundary:delegation:new_families'] = '0.2 的委托不覆盖 0.3 新增的族（建对象、修订），要另行登记'
    boundary['boundary:content_superset'] = '0.2 写下的修订在 0.3 下照样读回、照样合法，0.3 的修订在它上面合并'
    boundary['boundary:cites_pre_upgrade'] = '0.3 的写入可以引用升级前的对象版本与 0.2 事件'
    cells['boundary'] = boundary
    actions_02 = {item['action']: item['display_name'] for item in registry_02['actions']}
    cells['unswitched_clients'] = {f'unswitched:{action}': f'0.2 的{actions_02[action]}（{action}）：{unswitched_code(action)}'
                                   for action in actions_02}
    removed = [action for action in actions_02 if action not in {item['action'] for item in registry['actions']}]
    cells['replay'] = {
        'replay:0_3:original': '0.3 的命令同键重放返回原回执、不写第二条',
        'replay:0_3:conflict': '同键不同请求 IDEMPOTENCY_CONFLICT',
        'replay:0_3:permission_lost': '记录者失去权限后重放被拒',
        'replay:0_2:kept': '升级前提交的 0.2 动作（0.3 里还在的）升级后同键重试返回原回执',
        **{f'replay:0_2:removed:{action}': f'升级前提交的{actions_02[action]}升级后同键重试返回原回执（按回执的版本判权）'
           for action in removed},
        'replay:0_2:delegation_revoked': '升级前代记的 0.2 回执，委托在升级后被 0.3 撤销的，重放被拒',
    }
    cells['control_plane'] = {
        'control:profile_pinned': '0.3 profile 钉住契约与登记字节',
        'control:profile_mismatch_refused': '登记或契约字节与钉定不符时 0.3 profile 整体拒绝、什么都不留',
        'control:support_registry': '0.3 支持登记只列已实现的动作与类型',
        'control:creation_policy': '创建策略的默认契约改成 0.3',
        'control:activation_policies': '每个域的激活策略换成 0.3 已实现的动作（没有验收通过、退回）',
        'control:write_switch_0_2_off': '0.2 的支持登记照旧列出动作，写开关关掉',
        'control:rebind_every_object': '每个绑定在 0.2 的 world 对象追加一行绑定到 0.3（版本加一），旧绑定行保留',
        'control:new_objects_bind_0_3': '升级后建的对象直接绑在 0.3（第 1 版）',
        'control:other_scopes_untouched': '升级只动这一个 scope，别的 scope 的绑定与控制面行不变',
        'control:upgrade_command': '升级命令 tkos-governed-control upgrade-world 一个事务完成五步',
        'control:upgrade_control_event': '升级记一条控制面事件，写明对象数、各状态的映射数、带过去的一轮与形成期候选的个数',
        'control:second_upgrade_refused': '第二次升级被拒（干跑也一样）、什么都不写',
        'control:dry_run_writes_nothing': '干跑不写库',
        'control:upgrade_refusals': '只升到 0.3：别的目标版本被拒',
    }
    database = {
        'db:binding:back_to_0_2': '重绑回 0.2 被拒',
        'db:binding:same_contract': '同版本重绑被拒',
        'db:binding:skipped_version': '跳号的重绑被拒',
        'db:binding:forged_profile': '重绑到契约哈希不符的 0.3 profile 被拒',
        'db:binding:new_binding_forged_profile': '新对象绑到契约哈希不符的 0.3 profile 被拒',
        'db:binding:control_plane_off': '控制面关着时重绑被拒（55000）',
        'db:binding:app_role': '应用角色即使带上控制面设置也不能重绑（55000）',
        'db:binding:rebinding_a_0_3_object': '已经绑在 0.3 的对象不能再重绑',
        **{f'db:event:0_3_row:{kind_token(kind)}': f'0.3 的事件行写 {kind} 被拒'
           for kind in kinds_only_in(registry_02, registry)},
        **{f'db:event:0_2_row:{kind_token(kind)}': f'0.2 的事件行写 0.3 的 {kind} 被拒'
           for kind in kinds_only_in(registry, registry_02)},
        **{f'db:event:0_2_on_behalf:{kind_token(kind)}': f'0.2 的事件行代记 {kind} 被拒'
           for kind in newly_delegable_kinds(registry, registry_02)},
    }
    cells['database'] = database
    cells['cross_version'] = {
        'cross:core_battle_once': '升级前标过的核心战役在 0.3 里不能再标（只标一次）',
        'cross:issue_continues': '升级前提出的问题在 0.3 里接着路由、承接、处置',
        'cross:correction': '0.3 的更正指向升级前的外部事件',
        'cross:delegation_revoked': '升级前登记的委托由 0.3 的撤销撤掉',
        'cross:review_anchors': '升级前确认的公司复盘锚定升级后形成的周期目标',
    }
    named = structured(registry, registry_02)
    cells['structured_fields'] = {
        **{cell: f"新增的{cell.split(':', 2)[1] == 'component' and '组件类型' or '属性'} {cell.split(':', 2)[2]}：写入、读回"
           for key, found in named.items() if key != '__payload__' for cell in found},
        **{cell: f"快照 payload 的新块 {cell.split(':', 2)[2]}：写入、读回" for cell in named['__payload__']},
        'structured:refusals': '取值不成立（指不到的组件 id、自指、不存在的日子、scope 外的判断人、不带证据的里程碑判定）被拒',
        'structured:context_text': '取上下文把新字段写成可读的文字',
    }
    cells['delegation'] = {
        **{f"delegation:passes:{family['id']}": f"代记通过：{family['display_name']}族"
           for family in registry['delegation']['families']},
        'delegation:grant': '登记委托（含 0.3 新增的族）：委托人本人记',
        'delegation:revoke': '撤销委托：委托人本人、即时生效',
        'delegation:recorded_fields': '事件与回执记下记录者、被代记的人、外部确认记录与用到的委托',
        'delegation:refused:revoked': '拒绝：委托已撤销',
        'delegation:refused:agent_creates_itself': '拒绝：Agent 自己不建对象',
        'delegation:refused:no_delegation': '拒绝：被代记的人没有给它委托',
        'delegation:refused:domain_out_of_scope': '拒绝：代记建对象时委托不覆盖新对象的域',
        'delegation:refused:person_may_not_record': '拒绝：被代记的人本人没有这份权限',
        'delegation:refused:request_shape': '拒绝：代记带写入声明',
    }
    cells['plan_rules'] = {
        'plan:dri_maintained_block': 'Mission 计划（DRI 维护块）成立后只有 Mission DRI 本人能直接修订，下级与 Agent 不能',
        'plan:round_carries_plan_and_panorama': 'Mission 的一轮可以带 Mission 计划与 Task 全景，确认接受时写回',
        'plan:baseline': 'Mission 的基线与相对基线的差异（立项确认、再确认、写回钉住的版本）',
        'plan:plan_confirmation_read': 'Task 的计划确认读侧（状态、确认版、相对确认版的变化）',
        'plan:pending_change_read': 'Task 待确认的改动读侧',
        'plan:task_change_confirmed_then_completion': 'Mission DRI 确认 Task 改动之后，Task 能确认完成',
    }
    cells['agent_face'] = {
        'agent_face:tools': 'MCP 的 0.3 工具清单是登记的 agent_face（五读八写，与 0.2 同名）加契约之外的事件检索与等我记的门',
        'agent_face:read': '经 MCP 读已升级 scope 的对象，读到升级前的状态',
        'agent_face:write': '经 MCP 以 0.3 写入（带写入声明），交付即关闭',
        'agent_face:cli': '命令行 tkos-world 的 0.3 面',
        'agent_face:auto_follows_the_scope': '契约版本设 auto 的客户端跟着 scope：升级前声明 0.2，升级后声明 0.3',
        'agent_face:pinned_0_2_refused': '写死 0.2 的客户端在升级后写入被服务端拒，什么都没写进去',
    }
    cells['regression'] = {
        'regression:0_2_writes': '没升级的 0.2 scope 照常接受 0.2 的写入（含验收通过、退回）',
        'regression:0_2_reads': '没升级的 0.2 scope 照旧按 0.2 读',
        'regression:0_2_refuses_0_3': '没升级的 0.2 scope 拒绝 0.3 的请求',
        'regression:0_1_install_refused': '控制面不再装 0.1 的 world profile（#245）：被拒，什么都不写',
        'regression:0_1_writes_refused': '声明 0.1 的写入在 prepare 与 commit 上都回 409 PROTOCOL_NOT_SUPPORTED、信息指向 0.3，'
                                         '库快照不变；没有有效凭证的仍是 401',
        'regression:0_1_scope_reads': '之前留下的 0.1 scope 读回与锁版副本逐字相同（同库回归；新建库上为空真）',
        'regression:0_1_scope_writes_refused': '之前留下的 0.1 scope：0.1 的写入、0.3 的写入都回 409 PROTOCOL_NOT_SUPPORTED，'
                                               '库快照不变（同库回归；新建库上为空真）',
        'regression:0_1_scope_not_upgraded': '之前留下的 0.1 scope（创建策略不默认 0.2）被 upgrade-world 拒，什么都不写'
                                             '（同库回归；新建库上为空真）',
    }
    return cells


def cells(registry=REGISTRY, registry_02=REGISTRY_02):
    """矩阵的全部格：格 id → {'item', 'title'}，按票面十六项的顺序。"""
    display = {item['action']: item['display_name'] for item in registry['actions']}
    found = {}
    for action in display:
        for kind, text in ACTION_KINDS.items():
            found[f'action:{action}:{kind}'] = {'item': 'actions', 'title': f'{display[action]}（{action}）：{text}'}
    for object_type, row in rows(registry):
        states = {s['id']: s['display_name'] for s in tables(registry)[object_type]['states']}
        label = display[row['action']] + ''.join(f'·{value}' for value in (row['outcome'], row['disposition']) if value)
        for kind, text in ROW_KINDS.items():
            found[f'lifecycle:{row_key(object_type, row)}:{kind}'] = {
                'item': 'lifecycles',
                'title': f"{TYPE_NAMES[object_type]} {states[row['from']]}→{states[row['to']]}（{label}）：{text}"}
    for item, named in topic_cells(registry, registry_02).items():
        for cell, title in named.items():
            found[cell] = {'item': item, 'title': title}
    return dict(sorted(found.items(), key=lambda pair: list(ITEMS).index(pair[1]['item'])))


CELLS = cells()

NOT_APPLICABLE = {
    'guard:round_complete:refuses': 'round_complete 与 round_incomplete 互补：一条不成立时另一条成立，Agreement 落到状态表的另一行'
                                    '（见 Strategy 草稿两行 world_agree_strategy 的进入格），不会因此被拒。',
    'guard:round_incomplete:refuses': '同 guard:round_complete:refuses：本轮补齐时 Agreement 推出已达成判断，不会因 round_incomplete '
                                      '不成立被拒。',
}




# ------------------------------------------------------------------ 检查 → 格
def _a(action, kind):
    return f'action:{action}:{kind}'


def P(*actions):
    return tuple(_a(action, 'passes') for action in actions)


def R(*actions):
    return tuple(_a(action, 'refused') for action in actions)


def G(guard, *kinds):
    return tuple(f'guard:{guard}:{kind}' for kind in kinds)


def stale_checks():
    """state_cells 里每个状态表动作第一次出现时补的拒绝（同 0.2 的 #103 补 0.1）：错期望版本；有目标的动作（Issue 的五个
    没有目标）目标不是最新修订；带内容的动作（指派与指定本轮不带）内容引用不存在的版本。"""
    untargeted = {row['action'] for row in tables()['Issue']['transitions']}
    names = {}
    for action in dict.fromkeys(row['action'] for _, row in rows()):
        names[f'{action}_with_a_wrong_expected_version_is_refused'] = R(action)
        if action not in untargeted:
            names[f'{action}_whose_target_is_not_the_latest_revision_is_refused'] = R(action)
        if action not in ('world_assign', 'world_assign_strategy_round'):
            names[f'{action}_citing_an_unknown_version_is_refused'] = R(action)
    return names


def generated_checks():
    """由登记生成的检查名（无库测试不在场景函数里按字面找它们）。"""
    return ({cell_check(t, row, kind) for t, row in rows() for kind in ROW_KINDS}
            | {mapping_check(t, s) for t, s in states_02()} | {unswitched_check(a) for a in unswitched_actions()}
            | set(stale_checks()) | set(_event_probes()))


def unswitched_actions():
    return [item['action'] for item in REGISTRY_02['actions']]


def _event_probes():
    return {
        **{f'a_0_3_event_row_of_kind_{kind_token(kind)}_is_refused': (f'db:event:0_3_row:{kind_token(kind)}',)
           for kind in kinds_only_in(REGISTRY_02, REGISTRY)},
        **{f'a_0_2_event_row_of_kind_{kind_token(kind)}_is_refused': (f'db:event:0_2_row:{kind_token(kind)}',)
           for kind in kinds_only_in(REGISTRY, REGISTRY_02)},
        **{f'a_0_2_event_row_recording_{kind_token(kind)}_on_behalf_is_refused':
           (f'db:event:0_2_on_behalf:{kind_token(kind)}',) for kind in newly_delegable_kinds()},
    }


def _structured(*types):
    named = structured()
    return tuple(cell for key in types for cell in named.get(key, ()))


CHECKS = {
    'migration': {
        'the_upgrade_applied_0041_to_this_database_and_repeating_it_applies_nothing': (),
        'the_applied_migrations_are_exactly_those_of_the_source': (),
        'the_world_migrations_in_the_database_are_exactly_those_of_the_accepted_source': (),
        'the_event_log_holds_0_2_rows_to_the_0_2_kinds_and_0_3_rows_to_their_own_check': (),
        'existing_events_are_0_1_or_0_2_rows_and_none_is_0_3': (),
    },
    'seed': {
        'the_rehearsal_scope_has_the_world_02_shape': (),
        'the_0_2_install_pins_the_0_2_profile_and_defaults_to_0_2': (),
        'every_seeded_object_reads_its_intended_0_2_state': (),
        'every_0_2_issue_state_is_seeded': (),
        'the_rehearsal_scope_holds_only_0_2_rows_before_the_upgrade': (),
        'the_control_scope_is_installed_at_0_2': (),
    },
    'upgrade': {
        'a_0_3_profile_install_with_other_registry_bytes_is_refused_and_nothing_is_left_behind':
            ('control:profile_mismatch_refused',),
        'a_0_3_profile_install_with_other_contract_bytes_is_refused_and_nothing_is_left_behind':
            ('control:profile_mismatch_refused',),
        'the_dry_run_counts_every_0_2_state_and_candidate_as_the_0_2_reads_say': ('mapping:dry_run_counts',),
        'a_dry_run_writes_nothing': ('control:dry_run_writes_nothing',),
        'an_upgrade_to_another_version_is_refused': ('control:upgrade_refusals',),
        'the_upgrade_command_does_what_the_dry_run_computed_in_one_transaction': ('control:upgrade_command',),
        'the_upgrade_records_one_control_event_carrying_its_counts': ('control:upgrade_control_event',),
        'the_dry_run_and_the_upgrade_count_every_open_round_the_0_2_reads_show': ('mapping:dry_run_open_rounds',),
        'the_0_3_profile_is_pinned_to_the_contract_and_registry_bytes': ('control:profile_pinned',),
        'the_0_3_support_registry_lists_only_the_implemented_actions_and_types': ('control:support_registry',),
        'the_scope_creation_policy_defaults_to_world_0_3': ('control:creation_policy',),
        'every_domain_policy_opens_the_implemented_0_3_actions_and_neither_accept_nor_reject':
            ('control:activation_policies',),
        'the_0_2_support_registry_keeps_its_actions_with_writes_switched_off': ('control:write_switch_0_2_off',),
        'every_object_bound_to_0_2_takes_the_next_binding_version_at_0_3_and_keeps_its_old_binding':
            ('control:rebind_every_object',),
        'a_second_upgrade_is_refused_and_writes_nothing': ('control:second_upgrade_refused',),
        'the_other_scopes_are_untouched_by_the_upgrade': ('control:other_scopes_untouched',),
    },
    'mapping': {
        **{mapping_check(t, s): (f'mapping:{t}:{s}',) + (('read:upgraded_from:object',) if mapped(t, s) != s else ())
           for t, s in states_02()},
        'the_upgrade_writes_no_world_event_and_no_receipt': ('mapping:no_events_written',),
        'every_open_round_and_formal_pointer_reads_the_same_after_the_upgrade':
            ('mapping:rounds_and_formal_carried',),
        'the_events_of_every_object_read_the_same_after_the_upgrade_each_by_its_own_version':
            ('read:events_by_row_version',),
        'every_rebound_object_reads_as_world_0_3': ('read:interpretation',),
        'the_list_header_names_the_pre_upgrade_state': ('read:upgraded_from:list',),
        'the_context_names_the_pre_upgrade_state': ('read:upgraded_from:context',),
    },
    'database': {
        'a_rebinding_back_to_0_2_is_refused': ('db:binding:back_to_0_2',),
        'a_rebinding_within_the_same_contract_is_refused': ('db:binding:same_contract',),
        'a_rebinding_that_skips_a_version_is_refused': ('db:binding:skipped_version',),
        'a_rebinding_to_a_forged_0_3_profile_is_refused': ('db:binding:forged_profile',),
        'a_new_binding_to_a_forged_0_3_profile_is_refused': ('db:binding:new_binding_forged_profile',),
        'a_rebinding_with_the_control_plane_off_is_refused_with_55000': ('db:binding:control_plane_off',),
        'the_application_role_cannot_rebind_even_with_the_control_plane_setting': ('db:binding:app_role',),
        'a_0_3_object_cannot_be_rebound': ('db:binding:rebinding_a_0_3_object',),
        'the_owner_rebinding_from_0_2_to_0_3_at_the_next_version_is_admitted': (),
        **_event_probes(),
        'the_0_3_kinds_are_admitted_on_0_3_rows': (),
    },
    'unswitched_clients': {unswitched_check(action): (f'unswitched:{action}',) for action in unswitched_actions()},
    'boundary': {
        'a_gate_event_recorded_before_the_upgrade_is_not_withdrawn': ('boundary:withdrawal:gate',),
        'a_lifecycle_event_recorded_before_the_upgrade_is_not_withdrawn': ('boundary:withdrawal:lifecycle',),
        'a_mission_round_opened_before_the_upgrade_is_written_back_by_the_0_3_confirmation': ('boundary:round:Mission',),
        'a_mission_round_opened_while_delivered_continues_on_the_mapped_state_and_is_written_back':
            ('boundary:round:Mission:opened_in:delivered',),
        'a_mission_round_opened_while_adjusting_continues_on_the_mapped_state_and_is_written_back':
            ('boundary:round:Mission:opened_in:adjusting',),
        'a_mission_round_in_progress_is_voided_when_its_mission_dri_confirms_completion':
            ('boundary:round:Mission:voided_by_completion',),
        'a_period_goal_round_opened_before_the_upgrade_is_written_back_by_the_0_3_confirmation':
            ('boundary:round:PeriodGoal',),
        'a_strategy_round_designated_before_the_upgrade_completes_with_a_0_3_agreement': ('boundary:round:Strategy',),
        'a_strategy_round_opened_on_an_effective_strategy_is_written_back_after_the_upgrade':
            ('boundary:round:Strategy',),
        'a_mission_committed_with_a_candidate_before_the_upgrade_writes_it_back_on_the_0_3_acceptance':
            ('boundary:formation_candidate:Mission',),
        'a_period_goal_committed_with_a_candidate_before_the_upgrade_writes_it_back_on_the_0_3_acceptance':
            ('boundary:formation_candidate:PeriodGoal',),
        'a_carried_candidate_returned_after_the_upgrade_is_void': ('boundary:formation_candidate:returned_void',),
        'an_assigned_task_from_0_2_starts_only_after_its_plan_is_confirmed':
            ('boundary:task_plan:not_started',) + G('task_plan_confirmed', 'holds', 'refuses'),
        'a_task_started_in_0_2_confirms_completion_without_a_plan_confirmation': ('boundary:task_plan:started',),
        'a_0_2_gate_delegation_still_records_on_behalf_after_the_upgrade': ('boundary:delegation:gate',),
        'a_0_2_assign_delegation_still_records_on_behalf_after_the_upgrade': ('boundary:delegation:assign',),
        'a_0_2_lifecycle_delegation_still_records_on_behalf_after_the_upgrade': ('boundary:delegation:lifecycle',),
        'a_0_2_issue_delegation_still_records_on_behalf_after_the_upgrade': ('boundary:delegation:issue',),
        'a_0_2_delegation_does_not_cover_the_new_families': ('boundary:delegation:new_families',),
        'a_0_2_revision_reads_back_unchanged_and_a_0_3_revision_merges_onto_it': ('boundary:content_superset',),
        'a_0_3_write_cites_a_pre_upgrade_version_and_a_0_2_event': ('boundary:cites_pre_upgrade',),
    },
    'cross_version': {
        'a_core_battle_marked_before_the_upgrade_is_not_marked_again': ('cross:core_battle_once',) + G('once', 'refuses'),
        'an_issue_raised_before_the_upgrade_is_routed_owned_and_disposed_after_it': ('cross:issue_continues',),
        'a_0_3_correction_supersedes_a_0_2_external_event': ('cross:correction',),
        'a_delegation_granted_before_the_upgrade_is_revoked_by_a_0_3_revocation': ('cross:delegation_revoked',),
        'a_company_review_confirmed_before_the_upgrade_anchors_a_period_goal_formed_after_it':
            ('cross:review_anchors',) + G('formation_anchors', 'holds', 'refuses'),
        'the_mapped_state_reappears_when_the_0_3_event_that_replaced_it_is_withdrawn':
            ('mapping:upgraded_from_cleared_and_restored',),
    },
    'records': {
        'world_create_object_passes_under_0_3_and_binds_the_new_object_to_0_3':
            P('world_create_object') + ('control:new_objects_bind_0_3',),
        'an_agent_creating_an_object_without_a_delegation_is_refused': R('world_create_object'),
        'world_revise_object_passes_for_the_responsible': P('world_revise_object'),
        'a_revision_by_someone_not_responsible_is_refused': R('world_revise_object'),
        'world_relate_passes_for_the_responsible': P('world_relate'),
        'a_relation_by_an_agent_is_refused': R('world_relate'),
        'world_refresh_state_passes_with_its_source_event': P('world_refresh_state'),
        'a_snapshot_by_an_agent_without_a_declaration_is_refused': R('world_refresh_state'),
        'world_record_event_passes_in_the_scope': P('world_record_event'),
        'an_external_event_in_the_future_is_refused': R('world_record_event'),
    },
    'guards': {
        'a_mission_is_committed_only_under_a_confirmed_period_goal': G('parent_goal_confirmed', 'holds', 'refuses'),
        'a_mission_is_committed_only_with_a_task_panorama': G('task_panorama_present', 'holds', 'refuses'),
        'completion_is_confirmed_only_with_evidence': G('evidence_cited', 'holds', 'refuses'),
        'a_reopening_cites_evidence_or_an_issue': G('evidence_or_issue_cited', 'holds', 'refuses'),
        'a_changed_outcome_after_the_plan_is_confirmed_holds_completion': G('task_change_confirmed', 'refuses'),
        'an_unchanged_task_confirms_completion_after_its_plan_is_confirmed': G('task_change_confirmed', 'holds'),
        'a_review_is_confirmed_only_on_a_snapshot_of_its_period_goal': G('review_of_subject', 'refuses'),
    },
    'structured_fields': {
        'new_plan_item_attributes_are_written_and_read_back': _structured('plan_item'),
        'a_governance_point_names_a_judge_of_the_scope_and_where_each_outcome_goes': _structured('governance_point'),
        'milestones_and_resource_commitments_are_written_and_read_back':
            _structured('milestone', 'constraint_dependency'),
        'an_activity_states_its_business_inputs_and_autonomy_boundary':
            _structured('business_input', 'autonomy_boundary'),
        'a_milestone_status_is_recorded_with_evidence_in_the_mission_state':
            _structured('milestone_status', '__payload__'),
        'malformed_structured_values_are_refused': ('structured:refusals',),
        'the_context_renders_the_new_fields_as_text': ('structured:context_text',),
    },
    'delegation': {
        'a_0_3_grant_of_every_family_is_recorded_by_the_grantor': ('delegation:grant',) + P('world_grant_delegation'),
        'an_agent_cannot_grant_a_delegation': R('world_grant_delegation'),
        'the_agent_creates_on_behalf_of_the_person_under_the_create_family':
            ('delegation:passes:create', 'delegation:recorded_fields'),
        'the_agent_revises_on_behalf_of_the_person_under_the_revise_family': ('delegation:passes:revise',),
        'the_agent_confirms_a_task_plan_on_behalf_under_the_gate_family': ('delegation:passes:gate',),
        'the_agent_assigns_on_behalf_under_the_assign_family': ('delegation:passes:assign',),
        'the_agent_confirms_completion_on_behalf_under_the_lifecycle_family': ('delegation:passes:lifecycle',),
        'the_agent_owns_an_issue_on_behalf_under_the_issue_family': ('delegation:passes:issue',),
        'an_agent_does_not_create_for_itself': ('delegation:refused:agent_creates_itself',),
        'creating_on_behalf_needs_a_delegation_covering_the_new_objects_domain':
            ('delegation:refused:no_delegation', 'delegation:refused:domain_out_of_scope'),
        'creating_on_behalf_needs_the_persons_own_authority': ('delegation:refused:person_may_not_record',),
        'a_write_on_behalf_carrying_a_declaration_is_refused': ('delegation:refused:request_shape',),
        'the_grantor_revokes_and_the_next_record_on_behalf_is_refused':
            ('delegation:revoke', 'delegation:refused:revoked') + P('world_revoke_delegation'),
        'revoking_someone_elses_delegation_is_refused': R('world_revoke_delegation'),
    },
    'plan_rules': {
        'once_established_the_mission_plan_is_revised_directly_only_by_its_mission_dri': ('plan:dri_maintained_block',),
        'a_mission_round_carries_its_plan_and_task_panorama_and_writes_both_back':
            ('plan:round_carries_plan_and_panorama',),
        'the_baseline_is_the_latest_establishing_confirmation_and_lists_the_changes_since': ('plan:baseline',),
        'a_mission_established_under_0_2_takes_its_0_2_confirmation_as_its_baseline': ('boundary:baseline',),
        'who_confirms_a_checkpoint_change_follows_the_judge_of_the_checkpoint':
            G('checkpoint_authority', 'holds', 'refuses'),
        'a_checkpoint_is_removed_or_its_judge_changed_only_after_one_confirmation_per_change':
            G('checkpoint_change_confirmed', 'holds', 'refuses'),
        'the_task_plan_confirmation_reads_back_its_status_versions_and_changes': ('plan:plan_confirmation_read',),
        'a_changed_outcome_is_a_pending_change_until_the_mission_dri_confirms_it':
            ('plan:pending_change_read',) + G('task_change_pending', 'holds', 'refuses'),
        'after_the_mission_dri_confirms_the_change_the_task_confirms_completion':
            ('plan:task_change_confirmed_then_completion',) + G('task_change_confirmed', 'holds'),
    },
    'agent_face': {
        'the_mcp_tools_are_the_0_3_agent_face_of_the_registry': ('agent_face:tools',),
        'an_auto_client_declared_0_2_before_the_upgrade_and_0_3_after_it': ('agent_face:auto_follows_the_scope',),
        'the_mcp_reads_an_upgraded_object_with_its_pre_upgrade_state': ('agent_face:read',),
        'the_mcp_writes_under_0_3_and_a_delivered_activity_closes': ('agent_face:write',),
        'the_cli_with_auto_reads_and_writes_under_0_3': ('agent_face:cli',),
        'a_client_pinned_to_0_2_is_refused_after_the_upgrade_and_writes_nothing': ('agent_face:pinned_0_2_refused',),
    },
    'state_cells': {
        # 进入一格证明这个动作能通过、这一行的守卫成立时放行；拒绝一格（记录者不符）证明这个动作会被拒。
        **{cell_check(object_type, row, kind): (f'lifecycle:{row_key(object_type, row)}:{kind}',)
           + {'enter': P(row['action']) + tuple(cell for guard in row['guards'] for cell in G(guard, 'holds')),
              'refused': R(row['action']), 'idempotent': ()}[kind]
           for object_type, row in rows() for kind in ROW_KINDS},
        **stale_checks(),
    },
    'replay': {
        'a_0_3_command_replayed_with_its_key_returns_the_original_receipt': ('replay:0_3:original',),
        'the_same_key_with_another_request_is_refused': ('replay:0_3:conflict',),
        'a_replay_after_the_recorder_lost_its_assignment_is_refused': ('replay:0_3:permission_lost',),
        'a_0_2_command_sent_before_the_upgrade_replays_with_its_original_receipt': ('replay:0_2:kept',),
        'a_0_2_acceptance_sent_before_the_upgrade_replays_with_its_original_receipt':
            ('replay:0_2:removed:world_accept',),
        'a_0_2_rejection_sent_before_the_upgrade_replays_with_its_original_receipt':
            ('replay:0_2:removed:world_reject',),
        'a_0_2_command_recorded_on_behalf_replays_until_its_delegation_is_revoked_after_the_upgrade':
            ('replay:0_2:delegation_revoked',),
    },
    'regression': {
        'the_un_upgraded_0_2_scope_still_accepts_0_2_writes_including_accept_and_reject': ('regression:0_2_writes',),
        'the_un_upgraded_0_2_scope_reads_as_world_0_2': ('regression:0_2_reads',),
        'the_un_upgraded_0_2_scope_refuses_0_3_requests': ('regression:0_2_refuses_0_3',),
        'installing_the_world_0_1_profile_is_refused_pointing_to_0_3_and_writes_nothing': ('regression:0_1_install_refused',),
        'a_write_declaring_0_1_gets_409_at_prepare_and_commit_pointing_to_0_3_and_writes_nothing':
            ('regression:0_1_writes_refused',),
        'a_0_1_write_without_a_valid_credential_is_still_401': ('regression:0_1_writes_refused',),
        'a_0_1_scope_left_by_earlier_runs_refuses_0_1_and_0_3_writes_and_writes_nothing':
            ('regression:0_1_scope_writes_refused',),
        'upgrade_world_still_refuses_a_0_1_scope_left_by_earlier_runs_and_writes_nothing':
            ('regression:0_1_scope_not_upgraded',),
        'a_0_1_scope_left_by_earlier_runs_reads_back_as_the_locked_copy_read_it': ('regression:0_1_scope_reads',),
        'rows_left_by_earlier_runs_are_unchanged': (),
    },
}

TITLES = {
    'migration': '迁移 0041', 'seed': '按 world-02 形态播种 0.2 scope',
    'upgrade': '原地升级（控制面）', 'mapping': '升级前后读回：对照表与读侧',
    'database': '数据库探针（0041）', 'unswitched_clients': '没切的客户端',
    'boundary': '分界上的规则', 'cross_version': '跨版本查询', 'records': '0.3 的记录动作',
    'guards': '守卫', 'structured_fields': '结构化字段', 'delegation': '代记（0.3 的族）',
    'plan_rules': '计划改动的规则（DRI 维护块、基线、治理点与 Task 改动）', 'agent_face': 'MCP 与命令行的 0.3 面',
    'state_cells': '0.3 状态表逐格', 'replay': '回执重放', 'regression': '同库回归',
}

# 没有驱动、没有验证的路径与部署边界，报告里单列。
UNVERIFIED = [
    '部署：本验收只在隔离验收栈的新建库上跑；world-02 的试用 scope、Inception 的正式 scope 与任何主机都没有跑，'
    '合并或本地通过不等于已部署、不等于已升级。',
    (f"冻结：0.3 的契约、登记与迁移 0041 {'已锁版' if REGISTRY['status'] == 'frozen' else '还没锁版'}（登记 "
     f"{REGISTRY['revision']}，status {REGISTRY['status']}，ADR-0009）；world_v03_accepted 只在 passed 且用 --commit 钉定提交时"
     '为 true。'),
    '升级命令：一个事务由它写下的每一行同一个事务号（xmin）核对；中途失败全回滚没有故障注入（只有库测试 '
    'tests/test_world_v03_upgrade_db.py 注入过）；升级期间请求排队、等太久收到可重试的 503 没有驱动。',
    '并发写、API 进程重启恢复、事务中途故障注入：没有驱动。',
    '最终复核：判权与提交之间指派、委托自然失效的路径没有在 HTTP 上驱动。',
    '0.2 的主题格（重复与迟记、组件与引用、分组读投影、列对象与外部引用、Issue 流转的其余各格）不在本矩阵重新铺格：0.3 的这些'
    '模块逐字复制自 0.2，差别逐个列在 tests/test_world_v03_copies.py，由 0.2 矩阵锁版时验收。',
    '取上下文里待带入问题的跨版本失效判断、0.1 对象在 0.3 读侧的视图：没有在 HTTP 上驱动。',
    'Agent 面：命令行与 MCP 经安装后的命令入口在本机打真 API；同事机器上已装的客户端与 skill 的升级（tkos-world update）、'
    'Codex 桌面版的定时任务、Windows：没有驱动。',
]

# 补检查时发现的服务与契约不符之处（格、期望、实际、复现），由人分派；没有时为空。列在这里的格不配检查，算未覆盖，
# 服务改了以后删掉这一条、在场景里补上检查。
DEVIATIONS: list[dict] = []


# ------------------------------------------------------------------ 判定
def deviated():
    """服务与契约不符、不配检查的格。"""
    return {row['cell'] for row in DEVIATIONS}


def cell_checks(checks=CHECKS):
    """格 → 证明它的检查名（按 CHECKS 的顺序）。"""
    found = {cell: [] for cell in CELLS}
    for named in checks.values():
        for name, proved in named.items():
            for cell in proved:
                found[cell].append(name)
    return found


def evaluate(recorded, where, scenarios=None):
    """报告的矩阵字段。recorded：检查名 → 是否通过；where：检查名 → 记下它时所在的场景；scenarios：场景 → 状态。"""
    required = {name: scenario for scenario, named in CHECKS.items() for name in named}
    passed = {name for name, ok in recorded.items() if ok}
    proved = cell_checks()
    covered = {cell: [name for name in names if name in passed] for cell, names in proved.items()}
    uncovered = [cell for cell in CELLS if cell not in NOT_APPLICABLE and not covered[cell]]
    unlisted = [name for name in recorded if name not in required]
    misplaced = [name for name in recorded if name in required and where.get(name) != required[name]]
    missing = [name for name in required if name not in recorded]
    failed = [name for name, ok in recorded.items() if not ok]
    by_item = {}
    for item in ITEMS:
        ids = [cell for cell, row in CELLS.items() if row['item'] == item]
        by_item[item] = {'title': ITEMS[item], 'cells': len(ids),
                         'covered': sum(bool(covered[cell]) for cell in ids),
                         'not_applicable': sum(cell in NOT_APPLICABLE for cell in ids),
                         'uncovered': [cell for cell in ids if cell in uncovered]}
    groups = {scenario: {'title': TITLES[scenario], 'required': len(named),
                         'passed': sum(name in passed for name in named),
                         'status': (scenarios or {}).get(scenario, {}).get('status', 'not_started')}
              for scenario, named in CHECKS.items()}
    matrix_passed = not (uncovered or unlisted or misplaced or missing or failed)
    return {
        'matrix_passed': matrix_passed,
        'mandatory_groups': len(CHECKS), 'mandatory_checks': len(required),
        'required_checks': {scenario: list(named) for scenario, named in CHECKS.items()},
        'titles': TITLES, 'groups': groups,
        'matrix': {'cells': len(CELLS), 'covered': sum(bool(names) for names in covered.values()),
                   'not_applicable': len(NOT_APPLICABLE), 'uncovered': uncovered, 'by_item': by_item},
        'action_coverage': {action: {kind: covered.get(f'action:{action}:{kind}', []) for kind in ACTION_KINDS}
                            for action in (item['action'] for item in REGISTRY['actions'])},
        'lifecycle_coverage': {object_type: {row_key(object_type, row): {
            kind: covered.get(f'lifecycle:{row_key(object_type, row)}:{kind}', []) for kind in ROW_KINDS}
            for row in spec['transitions']} for object_type, spec in tables().items()},
        'topic_coverage': {item: {cell: covered.get(cell, []) for cell in named}
                           for item, named in topic_cells().items()},
        'not_applicable': NOT_APPLICABLE,
        'unlisted_checks': unlisted, 'misplaced_checks': misplaced, 'missing_checks': missing,
        'failed_checks': failed,
        'unverified': UNVERIFIED, 'deviations': DEVIATIONS, 'sources': SOURCES,
    }


def same_database_note(report):
    """同库回归的执行情况（报告「未验证」里动态写）：新建库上这一项为空真，不算验证过。"""
    seen = report.get('same_database') or {}
    if not seen:
        return []
    if not seen.get('pre_existing_scopes'):
        return ['同库回归：本次是新建库，开跑前库里没有 0.1、0.2 留下的 scope，「已有的行不变」是空真，之前留下的 0.1 scope 的三条'
                '（读回与锁版副本相同、写入被拒、upgrade-world 拒它）也是空真；0.1、0.2 验收留下的数据升级后读回不变、0.1 的读历史'
                '没有验证（做法见 README「同库回归」）。']
    if not seen.get('captured_reads'):
        return [f"同库回归：开跑前库里有 {seen['pre_existing_scopes']} 个 scope，只核对了它们的行没被改写，没给 --regress-reads，"
                '升级前后经 HTTP 读回不变没有核对，之前留下的 0.1 scope 的三条是空真。']
    return []


def render_markdown(report):
    """中文报告：已执行、跳过、未验证分开写。"""
    matrix, groups = report['matrix'], report['groups']
    lines = [
        '# tkos.world/0.3 独立验收矩阵报告', '',
        f"- 开始 {report.get('started_at')}，结束 {report.get('updated_at')}（UTC）；源码 `{report.get('source_root')}`，"
        f"钉定提交 `{report.get('source_commit') or '无（开发运行）'}`；范围：{report['scope']}。",
        f"- 结论：passed = `{str(report['passed']).lower()}`（矩阵 `{str(report['matrix_passed']).lower()}`，"
        f"场景全部跑完 `{str(report['all_scenarios_completed']).lower()}`，源码运行中不变 "
        f"`{str(report.get('source_unchanged')).lower()}`）；world_v03_accepted = "
        f"`{str(report['world_v03_accepted']).lower()}`（要求 passed 且钉定提交）。",
        f"- 组（场景）{report['mandatory_groups']} 个，必需检查 {report['mandatory_checks']} 项，通过 "
        f"{report['checks_passed']} 项、失败 {report['checks_failed']} 项。",
        f"- 矩阵共 {matrix['cells']} 格：覆盖 {matrix['covered']}，不适用 {matrix['not_applicable']}，"
        f"未覆盖 {len(matrix['uncovered'])}。", '',
        '## 已执行', '', '### 按场景（组）', '', '| 场景 | 说明 | 状态 | 必需检查 | 通过 |', '|-|-|-|-|-|',
        *[f"| `{name}` | {row['title']} | {row['status']} | {row['required']} | {row['passed']} |"
          for name, row in groups.items()],
        '', '### 按票面各项', '', '| 项 | 格 | 覆盖 | 不适用 | 未覆盖 |', '|-|-|-|-|-|',
        *[f"| {row['title']} | {row['cells']} | {row['covered']} | {row['not_applicable']} | {len(row['uncovered'])} |"
          for row in matrix['by_item'].values()],
        '', '### 不适用的格', '',
        *([f'- `{cell}`：{reason}' for cell, reason in report['not_applicable'].items()] or ['- 无']),
        '', '### 未覆盖的格', '',
        *([f"- `{cell}`：{CELLS[cell]['title']}" for cell in matrix['uncovered']] or ['- 无']),
        '', '### 失败的检查', '', *([f'- `{name}`' for name in report['failed_checks']] or ['- 无']),
        '', '### 没列进矩阵的检查（记下了、但 CHECKS 里没有，或不在它所属的场景里记）', '',
        *([f'- `{name}`' for name in report['unlisted_checks'] + report['misplaced_checks']] or ['- 无']),
        '', '## 跳过', '',
        f"- 没跑完的场景：{'、'.join(f'`{n}`' for n, row in groups.items() if row['status'] != 'completed') or '无'}。",
        f"- 必需但没有记下的检查：{len(report['missing_checks'])} 项"
        + ('' if not report['missing_checks'] else '（' + '、'.join(f'`{n}`' for n in report['missing_checks'][:20])
           + ('……' if len(report['missing_checks']) > 20 else '') + '）') + '。',
        '', '## 未验证', '', *[f'- {text}' for text in report['unverified'] + same_database_note(report)],
        '', '## 服务与契约不符', '',
        *([f"- `{row['cell']}`：期望 {row['expected']}；实际 {row['actual']}；复现 {row['reproduce']}"
           for row in report['deviations']] or ['- 无']), '',
    ]
    if report.get('run_error'):
        lines[5:5] = [f"- 运行错误：`{report['run_error'].get('exception_type')}`（见 report.json 的 run_error）。"]
    return '\n'.join(lines)
