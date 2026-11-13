"""tkos-world-mcp 的 tkos.world/0.3 Agent 面（票 #175，契约 0.3 第 9.3 节、登记 agent_face）。

TKOS_WORLD_CONTRACT_VERSION=tkos.world/0.3 时启用（auto 在已升级的 scope 里也选它）。0.3 的 Agent 面与 0.2 相同：
两版登记的 agent_face 与引用的四种业务形式逐字相等，所以五读八写的名字、参数 schema、读端点与运行日志识别引用的
形式都取 tools_v02，只是写入的 contract_version 为 0.3。确认完成、确认 Task 计划、确认治理点变更、确认 Task 改动、
再确认 Mission 与重开、取消都不在 Agent 面上（登记里 agent_face 为否），同门、指派、建对象一样在发请求之前就拒绝；
代记只走 HTTP，写工具的参数里没有 on_behalf_of。

改的只有说明，即契约 0.3 与 0.2 不同的地方：取对象的生命周期没有已交付、调整中，升级时被对照表改过状态的带
upgraded_from（第 1.3 节）；取上下文的「现在怎样」写出升级前的状态；取事件跨两个版本、各按记录时的种类给出（第 1.2
节）；列对象的生命周期同取对象；取对象另给基线、Task 计划确认与待确认的改动（第 15.1 节）；修订多了 DRI 维护块
（第 9.3、12 节），Task 计划确认之后删改治理点要先有人确认（第 10.5 节）；开始改用 Mission DRI 的叫法（第 1 节）；
交付即关闭，不再由人验收（第 9.3、10.6 节）。其余工具的说明与 0.2 相同。

另有锁版契约之外的读（ADR-0012），不在登记的 agent_face 里，只加在 0.3 的面上（auto 选 0.3 时也有，0.2 的面不加）；
都是读工具，只读凭证同样有：事件检索 world_find_events（GET /v1/world/events，#201）、等我记的门 world_pending_gates
（GET /v1/world/gates/pending，#204，ADR-0013）、连接状态 world_get_connection（GET /v1/whoami，#277）、
记录准备 world_prepare_record（POST /v1/actions/prepare，仅校验，#278）、回执读取 world_get_action_receipt（#278）与
名册 world_get_roster（GET /v1/world/roster，ADR-0021）。
"""
from __future__ import annotations

from typing import Any

from .server import _OBJECT_ID, _UUID, Face, _schema
from .tools_v02 import COMPONENT, READS as READS_V02, REF, TOOLS as TOOLS_V02

CONTRACT_VERSION = "tkos.world/0.3"

# 0.3 改了说明的工具；没列的说明与 0.2 相同。
DESCRIPTIONS = {
    "world_get_object":
        "取对象（GET /v1/world/objects/{object_id}）：0.3 对象分三组——business（类型、版本与修订 id、object_version、"
        "属性、关系、块与组件、组件台账、正式内容指针、进行中的一轮；0.3 另有三项，不适用的类型为 null：Mission 的 "
        "baseline 是基线——最近一次立项确认、再确认或一轮写回钉住的版本，与 Mission 计划、Task 全景相对它改了的组件；Task 的 "
        "plan_confirmation 是 Task 计划草稿还是已确认，与相对确认版改了的组件；Task 的 pending_change 是工作结果、验收标准"
        "待 Mission DRI 确认的改动，不为 null 时 Task 还不能确认完成）、identity（责任人、当前有效的委托）、records"
        "（生命周期与推出它的事件、最新状态快照、open_issues 即主受影响对象是它且还没处置的问题，各带 issue_ref 与"
        "状态）；protocol.contract_version 是对象绑定的契约版本。0.3 的生命周期没有已交付、调整中：Task、Mission 由"
        "对象 DRI 确认完成进入已关闭，Activity 交付即关闭。scope 升级到 0.3 时处在已交付、调整中、此后还没有新状态的"
        "对象，生命周期另带 upgraded_from（升级前的契约版本、0.2 状态与中文名、推出它的事件），否则为 null。状态快照"
        "读回快照视图。version 取指定修订。写入的 target 取 business 组里的 object_id、revision_id 与 object_version"
        "（作 expected_version）。",
    "world_get_context":
        "取上下文（POST /v1/world/objects/{object_id}/context）：从该对象沿主干向上组装上下文，返回上下文包 id、"
        "Markdown（开头的六问指引按问题给出处；从有门对象出发时其后是「形成时带入」：待带入的问题，周期目标另有最近"
        "的已确认公司复盘与本单元有效的长期目标，不被预算裁剪；下文以六问为节：为什么（上层的定义类块，单元长期目标"
        "多取一跳到公司级长期目标，直到 Strategy 与 Company）、做什么、谁负责、现在怎样（生命周期与最新状态快照；"
        "升级时被对照表改过状态的写出升级前的状态）、发生了什么（近期事件，写出记录者、被代记的人与被指派者）、凭什么"
        "（约束）；引用细到组件 `对象@版本#块/组件`，事件写成 `event:<事件 id>`）、六问覆盖与预算裁剪摘要，每次调用落"
        "一行。question 只做记录，不改变返回的内容：同一问题取一次即可；budget.trimmed 为空说明没裁，调大预算也不会"
        "多出内容。回答「为什么」时按 Markdown「为什么」一节的层逐层作答，Mission 到公司每层一条、各引该层的定义类块或"
        "组件，不要只引最近几层。",
    "world_get_events":
        "取事件（GET /v1/world/objects/{object_id}/events）：subject_refs 含该对象或其组件、occurred_at 不早于 since "
        "的事件，按发生时刻升序，带迟记、被更正与被撤回关系、代记信息与产生它的动作。升级过的对象，事件跨两个版本："
        "升级前记的按 0.2 的种类给出（例如交付 deliver、验收通过 accept、退回 reject，那是历史），之后的按 0.3（例如"
        "确认完成 complete、Task 计划确认 plan.confirmed）。",
    "world_list_objects":
        "列对象（GET /v1/world/objects）：按 unit_id（责任单元的对象 id，即它所在的域）或 domain_id、type（对象类型，"
        "含 StateSnapshot）、period（YYYY-MM：周期目标按自己的，Mission 按其周期目标，Task、Activity 按其 Mission，"
        "快照按自己的）、external_system 与 external_id（外部引用；在 scope 内唯一，两者都给时至多一项）筛选，条件可以"
        "组合、都按最新修订。返回 items（对象头：object_id、object_type、category、title、version、revision_id、"
        "object_version、lifecycle（0.3 对象另带 upgraded_from，同取对象）、domain_id、external_refs、contract_version）"
        "与 next_cursor；limit 每页条数（默认 50，最多 100），next_cursor 不为空时原样作 cursor 取下一页。要块与组件时"
        "再取对象。",
    "world_revise_object":
        "修订对象（动作 world_revise_object）：合并补丁 payload（块按字段合并；components 按 id 合并，{id, removed: true} "
        "删除）；target 取自取对象的 business 组。谁能改按凭证的主体判，写入声明不给权限：须是这个对象或它主干上某一级"
        "的责任人，否则 403；有门对象（战略、长期目标、周期目标、Mission）只改活动块与活动属性时，下级责任人和在对象所在"
        "域持 AGENT 的 Agent 也能改。登记里只有 Activity 的责任人可以是 Agent，所以用 Agent 自己的凭证只能改两样：有门"
        "对象的活动块与活动属性，以及自己负责的 Activity；别的对象的正式块（草稿也不行）、DRI 维护块，公司、责任单元、"
        "Task 的任何内容，都改不了。用本人凭证（ADR-0016）时按本人判。有门对象的正式块与正式属性只在草稿直接改，过了"
        "草稿是 409：已承诺的先由确认人退回，有了正式内容的走门；终态不再修订。DRI 维护块（Mission 计划）在草稿时同正式"
        "块，成立后只有 Mission DRI 本人能改。Agent 凭证的修订触及正式块或正式属性时，声明必须要求人工验收并给出验收人，"
        "否则 422。Task 计划确认之后，删掉治理点或改它的判断人（judge）要先有 DRI 记过确认治理点变更，一条确认"
        "放行一次删改，否则 409；确认不在 Agent 面上，要请人记。改了 Task 的工作结果、验收标准，要 Mission DRI 确认改动之后 "
        "Task 才能确认完成。",
    "world_start":
        "开始（动作 world_start）：target 是已成立的 Mission（作为 Mission DRI 的 Agent，须在它所在的域持 AGENT）或已"
        "指派给自己的 Activity，取自取对象的 business 组；可选 content 写进事件。撤回自己记的开始带 outcome withdrawn "
        "与 supersedes_event_id。",
    "world_deliver":
        "交付（动作 world_deliver）：target 是自己负责、进行中的 Activity，取自取对象的 business 组；可选 content 写进"
        "事件（例如交付说明与文档链接）。0.3 里交付即完成：Activity 直接进入已关闭，不再由人验收；人工把关靠计划内的"
        "治理点，Task DRI 要纠正就提问题或重开。Task、Mission 的完成由对象 DRI 本人确认，不在 Agent 面上。撤回自己记的"
        "交付带 outcome withdrawn 与 supersedes_event_id，Activity 回到进行中。",
}
# 事件检索（#201，ADR-0012）：不在契约的 Agent 面上，查询参数与 HTTP 面同名。
FIND_EVENTS = (
    "事件检索（GET /v1/world/events；锁版契约之外的读接口）：跨对象查事件，每条与取事件同一个样子（迟记、被更正与被"
    "撤回关系、代记信息、产生它的动作）。筛选都可以不给、可以组合：category（meeting、review、delivery、acceptance、"
    "other、correction）、occurred_from 与 occurred_to（发生时刻的起止，带时区，两端都含）、subject（对象 id，含它的"
    "组件；给了时迟记按它算，与取事件逐条相同）、principal（记录者的 principal id）、on_behalf_of（被代记的人的 "
    "principal id）、cites（一条事件，写事件 id 或 event:<事件 id>：取它本身、content.refs 引用了它的事件、"
    "supersedes_event_id 指向它的事件——更正它的外部事件与撤回它的门事件、生命周期事件，只看一层；会后另记的补充、更正"
    "和原会议事件一次取全）、q（content.text 里的子串，原样匹配，区分大小写）。按发生时刻升序；返回 items 与 "
    "next_cursor，limit 每页条数（默认 50，最多 100），next_cursor 不为空时原样作 cursor 取下一页。")
_EVENT_ID = {"type": "string", "pattern": f"^(?:event:)?(?i:{_UUID})$", "maxLength": 42,
             "description": "事件 id，或引用形式 event:<事件 id>"}
# 锁版契约之外的读（ADR-0012）：不在登记的 agent_face 里，只在 0.3 的面上；只读凭证也有。事件检索见上，等我记的门见
# #204、ADR-0013。
BEYOND: dict[str, tuple[str, dict[str, Any]]] = {
    "world_get_company_context": (
        "公司全局会议取材（POST /v1/world/company-context，锁版契约之外的只读辅助接口）："
        "按具体问题读取当前公司跨人、跨责任单元的目标、工作、状态、依赖与近期事件，返回带出处和时点的 Markdown。"
        "不限定为试点 Task；不读取未授权私人资料或外部知识库。按 retrieval.next_cursor 接着取页，保持原问题和参数。"
        "inventory_complete 仅说明对象清单是否完整；另核 page_materials_complete 和 gaps。预算遗漏用 world_get_context，"
        "历史事件缺口用 world_get_events 补读，不能把缺失说成没有工作。快照未经确认，事实与原因推断分开，"
        "不从读取能力推导写入授权。",
        _schema({"question": {"type": "string", "minLength": 1, "maxLength": 2000},
                 "max_chars": {"type": "integer", "minimum": 4000, "maximum": 200000},
                 "object_limit": {"type": "integer", "minimum": 1, "maximum": 100},
                 "recent_days": {"type": "integer", "minimum": 1, "maximum": 365},
                 "max_events_per_object": {"type": "integer", "minimum": 1, "maximum": 20},
                 "cursor": {"type": "string", "maxLength": 4096}}, ["question"])),
    "world_get_action_receipt": (
        "只读找回一张动作回执（GET /v1/action-receipts/{receipt_id}，锁版契约之外）：按当前凭证重新核验读取权限，返回 receipt 和 effects。"
        "回执证明原动作的提交结果；还应独立读回事件或对象并核对是否被更正，不能只凭同样文字认定是原请求。",
        _schema({"receipt_id": {**_OBJECT_ID, "description": "动作回执 id"}}, ["receipt_id"])),
    "world_prepare_record": (
        "准备一项外部事实记录（POST /v1/actions/prepare，锁版契约之外，只校验，不写业务记录）：参数同 world_record_event。"
        "仍要求当前凭证有写权限。返回待提交的准确命令和幂等键；prepared 不表示已记录或本人已批准。实际提交仍使用原 world_record_event，"
        "保持同一身份、公司、内容、事实时间与返回的幂等键。",
        TOOLS_V02["world_record_event"][1]),
    "world_get_connection": (
        "核对当前连接（GET /v1/whoami，锁版契约之外的只读工具）：返回本人的主体、公司范围、当前角色与凭证访问级别，"
        "world 服务的版本与内部构建号（service.version、service.build，取不到为 null），以及此连接的能力状态。"
        "连接成功不表示已接通工作来源或自动采集；本人操作未接通时不说已可办理。"
        "具体对象能否读取或写入仍由 HTTP 面按当前权限核验，不要求提供凭证或本机路径。",
        _schema({}, [])),
    "world_find_events": (FIND_EVENTS, _schema({
        "category": {"type": "string", "description": "外部事件的类别，例如 meeting"},
        "occurred_from": {"type": "string", "description": "发生时刻不早于它，带时区的时刻"},
        "occurred_to": {"type": "string", "description": "发生时刻不晚于它，带时区的时刻"},
        "subject": {**_OBJECT_ID, "description": "对象 id：事件挂在这个对象或它的组件上"},
        "principal": {**_OBJECT_ID, "description": "记录者的 principal id"},
        "on_behalf_of": {**_OBJECT_ID, "description": "被代记的人的 principal id"},
        "cites": _EVENT_ID,
        "q": {"type": "string", "description": "content.text 里的子串，原样匹配"},
        "limit": {"type": "integer", "minimum": 1, "maximum": 100},
        "cursor": {"type": "string", "description": "上一页返回的 next_cursor"}}, [])),
    "world_pending_gates": (
        "等我记的门（GET /v1/world/gates/pending，锁版契约之外的读）：principal 是要看的那个人的主体 id（人；Agent 的"
        "凭证必须给）。返回 gates——等他记的门，现在能记的与被守卫拦着的：outcomes 逐个结果给 recordable，被拦的 "
        "blocked_by 写明守卫、说明与它在等谁的哪道门（waiting_on）——与 optional（可记但不改状态：再确认、关注标记，"
        "只列能记的）。每项另有对象头、门动作与谁记、candidate_source（候选来源：门钉的修订 pins、确认接受时写回的"
        "候选所在事件、最新状态快照）与 waiting_since（对象进入当前状态或开这一轮的事件与时刻）。判定与他本人提交时的"
        "判权一致，只读；指定 Strategy 本轮与确认治理点变更不在清单里。门只由人记：Agent 只能提醒他、告诉他被谁拦着，"
        "不能替他记。",
        _schema({"principal": {**_OBJECT_ID, "description": "要看的那个人（人）的主体 id"}}, ["principal"])),
    "world_get_roster": (
        "名册（GET /v1/world/roster，锁版契约之外的读）：本公司现在有哪些域、哪些人和 Agent、谁在哪个域持什么角色，"
        "一次读全、不分页。返回 domains（domain_id、name、activation：installed 带策略版本与摘要；missing 表示这个域"
        "还没装激活策略，按域判权的动作在这个域里都做不了，例如建对象和修订；按 scope 判权的动作不受影响，"
        "例如记外部事件）、principals（principal_id、principal_type、display_name、standing：effective "
        "有生效角色，no_role 没有，inactive 已停用）、assignments（谁 principal、在哪个域 domain、什么角色 role、到期时间 "
        "valid_to，null 不到期，与 status）、判定时刻 as_of 与这一片的摘要 digest。筛选都可以不给：domain_id 只看一个域，"
        "principal_id 只看一个主体，点了名的主体不论处境都列出，都给时取交集，不是本公司的 id 答 404；status 默认 current，"
        "只给生效的指派与有生效角色的主体，all 另给已撤（revoked）、到期（expired）、未生效（scheduled）、主体停用"
        "（suspended）的指派与没有生效角色的主体。回答「某个域现在谁持什么角色」带 domain_id 查。名册只读，不表示调用者"
        "有权改它；不含邮箱、凭证与代记委托。",
        _schema({"domain_id": {**_OBJECT_ID, "description": "域 id：只看这个域的指派与持有人"},
                 "principal_id": {**_OBJECT_ID, "description": "主体 id：只看这个人或 Agent 的指派"},
                 "status": {"type": "string", "enum": ["current", "all"],
                            "description": "current（默认）只给生效的；all 全给"}}, [])),
}
# 工具名 -> (说明, 参数 schema)：契约 Agent 面上的名字与参数逐个同 0.2（契约 0.3 第 9.3 节），说明按 0.3；另加契约之外的读。
TOOLS: dict[str, tuple[str, dict[str, Any]]] = {
    **{name: (DESCRIPTIONS.get(name, description), schema) for name, (description, schema) in TOOLS_V02.items()},
    **BEYOND}
# 读工具 -> (方法, 路径, 查询参数)：0.2 的五读加契约之外的读（只读凭证收窄时按这里留工具）。
READS = {**READS_V02, "world_get_connection": ("GET", "/v1/whoami", ()),
         "world_get_company_context": ("POST", "/v1/world/company-context", ()),
         "world_get_action_receipt": ("GET", "/v1/action-receipts/{receipt_id}", ()),
         "world_prepare_record": ("POST", "/v1/actions/prepare", ()),
         "world_find_events": ("GET", "/v1/world/events", (
    "category", "occurred_from", "occurred_to", "subject", "principal", "on_behalf_of", "cites", "q", "limit", "cursor")),
         "world_pending_gates": ("GET", "/v1/world/gates/pending", ("principal",)),
         "world_get_roster": ("GET", "/v1/world/roster", ("domain_id", "principal_id", "status"))}

FACE = Face(CONTRACT_VERSION, TOOLS, READS, REF, COMPONENT,
            "tkos.world/0.3 业务世界：五读（取对象、取上下文、取事件、取状态、列对象）八写（记外部事件、写状态快照、修订、"
            "开始、交付、提出问题、路由问题、退回形成），写入须带三项声明；另有契约之外的读：连接状态（world_get_connection）、"
            "事件检索（world_find_events）、等我记的门（world_pending_gates）、记录准备（world_prepare_record，仅校验）"
            "与回执读取（world_get_action_receipt）、公司全局会议取材（world_get_company_context）、名册（world_get_roster）。准备不是提交或本人批准；实际记录仍走原 world_record_event。Activity 交付即关闭；确认完成与各道门"
            "只由人记，不在这里。回答「为什么」按主干逐层引到公司。")
