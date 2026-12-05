"""结构核心（ADR-0022）：加人、改角色、建域、开通登录。

一次结构变更是在名册这个值（world_roster.Roster）上做的一次纯计算：步骤作用在改之前，得到改之后；照步骤写库；写完
重读，那一片的摘要必须等于算出来的改之后。准备与提交用的是同一份计算（expand、check、apply_steps、selection），摘要
用的是读面同一个 world_roster.digest。

在已交给结构核心的 scope（有结构策略）上，本模块的 commit 是 gov_principals、gov_role_assignments、gov_domains 唯一的
写入方（建域时另给新域装一份标准激活策略）；结构接口与控制面 structure-apply 都调它，留同一种变更记录
（gov_structure_changes），名册历史由迁移 0063 的触发器记。没交接的 scope 上它什么都不写，三个旧脚本照旧。结构变更不是
world 动作：不进 0.3 的登记，不写 gov_action_receipts。

开通登录（决定六）把新同事在「第一次使用」页留下的申请变成账号、连到人主体。名册里没有登录信息，所以这一步不改名册、
不改摘要；写库时由迁移 0072 的 gov_login_enrollment_link 在同一事务里办，它只认本事务记下、步骤里正好有这一步的变更。
申请对不对（配对码、邮箱、有效期）、这人有没有过凭证或账号、邮箱有没有账号，只有库知道，提交时才判，不成整个变更回滚。

谁能做什么是数据（结构策略，控制面装）；下面这些规矩写死在代码里（ADR-0022 决定三），check 逐条判：
- 只对经结构接口提交的人（Person）判：他是启用的人主体；每一步都被他持有的授权条目盖住；不改自己（唯一例外是在本次
  新建的域里给自己角色）；不动管家位（结构策略里列为授权依据的那几种指派）。给人开通登录按改他的角色判：他持有的每个
  没撤、没到期的角色（含本请求先授的）都要被盖住、都不是管家位。控制面（ControlPlane）不判这四条：库 owner 是最后的
  权限，换管家位就走它。
- 两个入口都判：Agent 只持 AGENT、人不持 AGENT；到期时间晚于此刻；新主体同一请求里拿到角色；同一主体在同一域的同一
  角色只有一条没撤、没到期的指派；撤与改到期点的是生效的指派、一个请求只动一次、改到期要真的改了；主体存在且启用、
  域存在；新 id 不在名册里、域名不重复；建域装的标准策略就是此刻的那一版；登录只给启用的人开，一个请求对一个人只开一次。
检查按步骤顺序走，每查完一步就套到工作中的名册上，后面的步骤看得见前面新建的主体与域。

建域取标准激活策略时引 world_v03_upgrade：认契约版本只此一处。
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from types import SimpleNamespace
from typing import Any, NamedTuple
from uuid import uuid4

from psycopg.types.json import Jsonb

from . import canon, world_roster, world_v03_upgrade
from .errors import GovernedError
from .world_common import utc_text
from .world_roster import Activation, Assignment, Domain, Principal, Roster, Selection
from .world_structure_models import (
    INTERFACE_VERSION, WORLD_CONTRACT, WORLD_ROLES, AddPrincipal, ChangeRoles, Grant, Holder, Intent, LoginOpening,
    OpenLogin, PolicyContent, RoleTerm, SelectionRef, Step, StepAddPrincipal, StepCreateDomain, StepGrantRole,
    StepOpenLogin, StepRevokeRole, StepSetRoleExpiry, StructureRequest, pairing_digest, role_fits,
)


@dataclass(frozen=True)
class Person:
    """经结构接口：提交的那个人与他在对话里的确认原话（适配层已校验过的 JSON）。"""
    principal_id: str
    confirmation: dict[str, Any]


@dataclass(frozen=True)
class ControlPlane:
    """经控制面：主机上的人自报的名字。"""
    label: str


Actor = Person | ControlPlane


@dataclass(frozen=True)
class Policy:
    """本 scope policy_seq 最大的那一条结构策略。"""
    policy_seq: int
    content: PolicyContent


class Outcome(NamedTuple):
    change: dict[str, Any]  # gov_structure_changes 那一行读回的样子；重放与首次完全相同
    replayed: bool


def _new_id() -> str:
    return str(uuid4())


def activation_sha256() -> str:
    """建域装的标准激活策略的摘要，同控制事件 install_activation_policy 记的算法。"""
    return canon.digest(world_v03_upgrade.activation_policy())


def _grant(assignment_id: str, principal_id: str, domain_id: str, term: RoleTerm) -> StepGrantRole:
    return StepGrantRole(step="grant_role", assignment_id=assignment_id, principal_id=principal_id,
                         domain_id=domain_id, role=term.role, valid_to=term.valid_to)


def _open_login(principal_id: str, login: LoginOpening) -> StepOpenLogin:
    return StepOpenLogin(step="open_login", principal_id=principal_id, email=login.email,
                         access_level="read" if login.read_only else "full",
                         pairing_code_sha256=pairing_digest(login.pairing_code))


def expand(change: Intent, *, new_id: Callable[[], str] = _new_id) -> list[Step]:
    """意图展开成步骤，新 id 按下面的顺序向 new_id 取：加人先主体、再各条指派，带登录的最后开通登录（不取 id）；建域先
    域、策略、策略修订，再各条指派；改角色只有新授的指派取 id；开通登录不取 id。改角色先撤、再改到期、后授：换人时不
    出现两个并存。"""
    if isinstance(change, AddPrincipal):
        principal_id = new_id()
        return [StepAddPrincipal(step="add_principal", principal_id=principal_id,
                                 principal_type=change.principal_type, display_name=change.display_name),
                *(_grant(new_id(), principal_id, item.domain_id, item) for item in change.roles),
                *([_open_login(principal_id, change.login)] if change.login is not None else [])]
    if isinstance(change, OpenLogin):
        return [_open_login(change.principal_id, change)]
    if isinstance(change, ChangeRoles):
        return [*(StepRevokeRole(step="revoke_role", assignment_id=item) for item in change.revoke),
                *(StepSetRoleExpiry(step="set_role_expiry", assignment_id=item.assignment_id, valid_to=item.valid_to)
                  for item in change.set_expiry),
                *(_grant(new_id(), item.principal_id, item.domain_id, item) for item in change.grant)]
    domain_id, policy_id, revision_id = new_id(), new_id(), new_id()
    return [StepCreateDomain(step="create_domain", domain_id=domain_id, name=change.name, policy_id=policy_id,
                             policy_revision_id=revision_id, activation_sha256=activation_sha256(),
                             contract_version=WORLD_CONTRACT),
            *(_grant(new_id(), item.principal_id, domain_id, item) for item in change.roles)]


# --------------------------------------------------------------------------- 检查
_HELD = ("in_force", "scheduled", "suspended")  # 没撤、没到期的指派：同一角色不叠第二条；开通登录按这些角色判


def _assignment(roster: Roster, assignment_id: str) -> Assignment | None:
    return next((item for item in roster.assignments if item.assignment_id == assignment_id), None)


def _seated(roster: Roster, principal_id: str, holder: Holder) -> bool:
    return any(item.principal_id == principal_id and item.domain_id == holder.domain_id and item.role == holder.role
               and roster.status(item) == "in_force" for item in roster.assignments)


def _covers(grant: Grant, operation: str, domain_id: str | None, role: str | None, new_domain: bool) -> bool:
    if operation not in grant.operations:
        return False
    if new_domain:
        if grant.target_domains != "any":
            return False
    elif domain_id is not None and grant.target_domains == "holder_domain" and domain_id != grant.holder.domain_id:
        return False
    return role is None or role in (WORLD_ROLES if grant.roles is None else grant.roles)


def _authorize(person: Person, held: list[Grant], seats: set[tuple[str, str]], where: str, operation: str, *,
               domain_id: str | None = None, role: str | None = None, principal_id: str | None = None,
               new_domain: bool = False) -> None:
    if not any(_covers(grant, operation, domain_id, role, new_domain) for grant in held):
        raise GovernedError("FORBIDDEN", f"{where}: no grant of the structure policy you hold covers this step.")
    if principal_id == person.principal_id and not (operation == "grant_role" and new_domain):
        raise GovernedError("FORBIDDEN", f"{where}: you cannot change your own roles or login; another authorized "
                                         "person can.")
    if domain_id is not None and (domain_id, role) in seats:
        raise GovernedError("FORBIDDEN", f"{where}: this role is a seat the structure policy grants from; "
                                         "it changes through the control plane.")


def _future(valid_to: datetime | None, roster: Roster, where: str) -> None:
    if valid_to is not None and valid_to <= roster.as_of:
        raise GovernedError("INVALID_REQUEST", f"{where}: valid_to must be later than now.")


def check(policy: Policy, roster: Roster, actor: Actor, steps: list[Step]) -> None:
    """这组步骤现在能不能由这个人做；不能就抛 GovernedError（规矩见模块说明）。纯函数，准备与提交各调一次。"""
    person = actor if isinstance(actor, Person) else None
    held: list[Grant] = []
    if person is not None:
        me = roster.principal(person.principal_id)
        if me is None or me.principal_type != "human" or not me.active:
            raise GovernedError("FORBIDDEN", "Only an active person of this scope changes its structure.")
        held = [grant for grant in policy.content.grants if _seated(roster, person.principal_id, grant.holder)]
    seats = {(grant.holder.domain_id, grant.holder.role) for grant in policy.content.grants}
    standard = activation_sha256()
    working, created, touched, added, granted, opened = roster, set(), set(), [], set(), set()

    def authorize(where: str, operation: str, **facts) -> None:
        if person is not None:
            _authorize(person, held, seats, where, operation, **facts)

    for number, step in enumerate(steps, start=1):
        where = f"step {number} ({step.step})"
        if isinstance(step, StepAddPrincipal):
            authorize(where, step.step)
            if working.principal(step.principal_id) is not None:
                raise GovernedError("INVALID_STATE", f"{where}: the principal id is already in the roster.")
            added.append(step.principal_id)
        elif isinstance(step, StepGrantRole):
            principal = working.principal(step.principal_id)
            if principal is None or working.domain(step.domain_id) is None:
                raise GovernedError("NOT_FOUND", f"{where}: the principal or the domain is not in this scope.")
            if not principal.active:
                raise GovernedError("INVALID_STATE", f"{where}: the principal is deactivated.")
            authorize(where, step.step, domain_id=step.domain_id, role=step.role, principal_id=step.principal_id,
                      new_domain=step.domain_id in created)
            if not role_fits(principal.principal_type, step.role):
                raise GovernedError("INVALID_REQUEST", f"{where}: an Agent holds only AGENT; a person never holds AGENT.")
            _future(step.valid_to, roster, where)
            if _assignment(working, step.assignment_id) is not None:
                raise GovernedError("INVALID_STATE", f"{where}: the assignment id is already in the roster.")
            if any((item.principal_id, item.domain_id, item.role) == (step.principal_id, step.domain_id, step.role)
                   and working.status(item) in _HELD for item in working.assignments):
                raise GovernedError("INVALID_STATE", f"{where}: the principal already holds this role in this domain; "
                                                     "change that assignment's expiry instead.")
            touched.add(step.assignment_id)
            granted.add(step.principal_id)
        elif isinstance(step, (StepRevokeRole, StepSetRoleExpiry)):
            target = _assignment(working, step.assignment_id)
            if target is None:
                raise GovernedError("NOT_FOUND", f"{where}: the assignment is not in this scope.")
            if step.assignment_id in touched:
                raise GovernedError("INVALID_REQUEST", f"{where}: one assignment is changed once per request.")
            authorize(where, step.step, domain_id=target.domain_id, role=target.role,
                      principal_id=target.principal_id, new_domain=target.domain_id in created)
            if working.status(target) != "in_force":
                raise GovernedError("INVALID_STATE", f"{where}: the assignment is {working.status(target)}, not in force.")
            if isinstance(step, StepSetRoleExpiry):
                _future(step.valid_to, roster, where)
                if step.valid_to == target.valid_to:
                    raise GovernedError("INVALID_REQUEST", f"{where}: the assignment already expires then.")
            touched.add(step.assignment_id)
        elif isinstance(step, StepOpenLogin):
            principal = working.principal(step.principal_id)
            if principal is None:
                raise GovernedError("NOT_FOUND", f"{where}: the principal is not in this scope.")
            if not principal.active:
                raise GovernedError("INVALID_STATE", f"{where}: the principal is deactivated.")
            # 给人开通登录按改他的角色判：管家位上的人不行，条目的域与角色收窄落在他持有的每个角色上（含本请求先授的）
            authorize(where, step.step, principal_id=step.principal_id)
            for item in working.assignments:
                if item.principal_id == step.principal_id and working.status(item) in _HELD:
                    authorize(where, step.step, domain_id=item.domain_id, role=item.role,
                              principal_id=step.principal_id, new_domain=item.domain_id in created)
            if principal.principal_type != "human":
                raise GovernedError("INVALID_REQUEST", f"{where}: only a person gets a login; an Agent's credentials "
                                                       "go through the control plane.")
            if step.principal_id in opened:
                raise GovernedError("INVALID_REQUEST", f"{where}: one login per principal per request.")
            opened.add(step.principal_id)
        else:
            authorize(where, step.step, domain_id=step.domain_id, new_domain=True)
            if step.activation_sha256 != standard:
                raise GovernedError("VERSION_CONFLICT", f"{where}: the standard activation policy has changed; "
                                                        "prepare the change again.")
            if working.domain(step.domain_id) is not None or any(item.name == step.name for item in working.domains):
                raise GovernedError("INVALID_STATE", f"{where}: the domain id or name is already in this scope.")
            created.add(step.domain_id)
        working = _apply(working, step)
    if any(principal_id not in granted for principal_id in added):
        raise GovernedError("INVALID_REQUEST", "A new principal gets at least one role in the same request.")


# --------------------------------------------------------------------------- 套用
def _amend(roster: Roster, assignment_id: str, **changes: Any) -> Roster:
    return replace(roster, assignments=tuple(replace(item, **changes) if item.assignment_id == assignment_id else item
                                             for item in roster.assignments))


def _apply(roster: Roster, step: Step) -> Roster:
    if isinstance(step, StepAddPrincipal):
        added = Principal(step.principal_id, step.principal_type, step.display_name, True, None)
        return replace(roster, principals=(*roster.principals, added))
    if isinstance(step, StepGrantRole):
        added = Assignment(step.assignment_id, step.principal_id, step.domain_id, step.role, True, None, step.valid_to)
        return replace(roster, assignments=(*roster.assignments, added))
    if isinstance(step, StepRevokeRole):
        return _amend(roster, step.assignment_id, active=False)
    if isinstance(step, StepSetRoleExpiry):
        return _amend(roster, step.assignment_id, valid_to=step.valid_to)
    if isinstance(step, StepOpenLogin):
        return roster  # 名册里没有登录信息
    activation = Activation(1, step.contract_version, None, step.activation_sha256,
                            len(world_v03_upgrade.activation_policy()["action_roles"]))
    return replace(roster, domains=(*roster.domains, Domain(step.domain_id, step.name, None, activation)))


def apply_steps(roster: Roster, steps: list[Step]) -> Roster:
    """步骤作用在名册上，得到改之后的名册。纯函数，不看时钟、不改入参：新主体、新指派、新域的时刻为 None，撤是
    active=False，改到期只换 valid_to，as_of 不变。写完重读的那一片摘要必须等于它算出来的。"""
    for step in steps:
        roster = _apply(roster, step)
    return roster


def selection(roster: Roster, steps: list[Step]) -> Selection:
    """这组步骤涉及的那一片：步骤点到的主体与域（含新建的；撤与改到期按名册里那条指派），status 恒为 current。

    这一片的摘要就是请求的基线。主体处境按整份名册算（ADR-0021 决定二），所以片里的人在别的域的指派变了，这一片的
    摘要也会变，提交时就是 VERSION_CONFLICT、要重新准备。偏保守，是有意的：审过的人看到的处境已经不是现在的。"""
    domain_ids: set[str] = set()
    principal_ids: set[str] = set()
    for step in steps:
        if isinstance(step, (StepAddPrincipal, StepOpenLogin)):
            principal_ids.add(step.principal_id)
        elif isinstance(step, StepGrantRole):
            principal_ids.add(step.principal_id)
            domain_ids.add(step.domain_id)
        elif isinstance(step, StepCreateDomain):
            domain_ids.add(step.domain_id)
        elif (target := _assignment(roster, step.assignment_id)) is not None:
            principal_ids.add(target.principal_id)
            domain_ids.add(target.domain_id)
    return Selection(frozenset(domain_ids), frozenset(principal_ids), "current")


def selection_of(ref: SelectionRef) -> Selection:
    return Selection(frozenset(ref.domain_ids), frozenset(ref.principal_ids), "current")


def prepare(policy: Policy, roster: Roster, actor: Actor, change: Intent, reason: str, *, change_id: str,
            new_id: Callable[[], str] = _new_id) -> StructureRequest:
    """准备：展开、检查、套用，算出那一片改之前与改之后的摘要，得到原样交回的请求。纯函数，不写任何东西。"""
    steps = expand(change, new_id=new_id)
    check(policy, roster, actor, steps)
    sliced = selection(roster, steps)
    body = {"interface_version": INTERFACE_VERSION, "scope_id": roster.scope_id,
            "actor_principal_id": actor.principal_id if isinstance(actor, Person) else None,
            "change_id": change_id, "steps": [step.model_dump(mode="json") for step in steps], "reason": reason,
            "baseline": {"selection": {"domain_ids": sorted(sliced.domain_ids),
                                       "principal_ids": sorted(sliced.principal_ids)},
                         "before_digest": world_roster.digest(roster, sliced),
                         "after_digest": world_roster.digest(apply_steps(roster, steps), sliced)}}
    return StructureRequest.model_validate({**body, "digest": canon.digest(body)})


# --------------------------------------------------------------------------- 写库
_CHANGE_COLUMNS = ("change_id, scope_id, channel, actor_principal_id, actor_label, request_digest, confirmation,"
                   " reason, steps, baseline, auth_epoch, recorded_at")


def current_policy(conn: Any, scope_id: str) -> Policy | None:
    """本 scope 生效的结构策略；None 是这个 scope 还没交给结构核心。"""
    row = conn.execute("SELECT policy_seq, content FROM gov_structure_policies WHERE scope_id=%s"
                       " ORDER BY policy_seq DESC LIMIT 1", (scope_id,)).fetchone()
    return None if row is None else Policy(row["policy_seq"], PolicyContent.model_validate(row["content"]))


def _lock_scope(conn: Any, scope_id: str) -> SimpleNamespace:
    row = conn.execute("SELECT scope_id, tenant_id, company_id FROM gov_scopes WHERE scope_id=%s FOR UPDATE",
                       (scope_id,)).fetchone()
    if row is None:
        raise GovernedError("NOT_FOUND", "The scope does not exist.")
    return SimpleNamespace(scope_id=str(row["scope_id"]), tenant_id=row["tenant_id"], company_id=row["company_id"])


def _actor_view(actor: Actor) -> dict[str, str]:
    return {"principal_id": actor.principal_id} if isinstance(actor, Person) else {"control_plane": actor.label}


def _change_view(row: dict[str, Any]) -> dict[str, Any]:
    actor = ({"principal_id": str(row["actor_principal_id"])} if row["channel"] == "structure_interface"
             else {"control_plane": row["actor_label"]})
    return {"change_id": str(row["change_id"]), "scope_id": str(row["scope_id"]), "channel": row["channel"],
            "actor": actor, "recorded_at": utc_text(row["recorded_at"].isoformat()),
            "request_digest": row["request_digest"], "reason": row["reason"], "confirmation": row["confirmation"],
            "steps": row["steps"], "baseline": row["baseline"], "auth_epoch": row["auth_epoch"]}


def _require_world_scope(conn: Any, scope_id: str, steps: list[Step]) -> None:
    """建域装的是 0.3 的标准激活策略，所以只在默认契约是 0.3 的 scope 上建：看 scope 级创建策略最新一条（取法同
    protocol.creation_policy 的 scope 级那一支）。准备与提交都判，预演通过的不会到提交才因此被拒。"""
    if not any(isinstance(step, StepCreateDomain) for step in steps):
        return
    row = conn.execute("SELECT content->>'default_contract_version' AS version FROM gov_protocol_policies"
                       " WHERE scope_id=%s AND domain_id IS NULL"
                       " ORDER BY policy_seq DESC, recorded_at DESC, policy_row_id DESC LIMIT 1", (scope_id,)).fetchone()
    if row is None or row["version"] != WORLD_CONTRACT:
        raise GovernedError("PROTOCOL_NOT_SUPPORTED", f"New domains are created only in a scope whose default "
                                                      f"contract is {WORLD_CONTRACT}.")


def _update_one(conn: Any, sql: str, params: tuple) -> None:
    if conn.execute(sql, params).rowcount != 1:
        raise GovernedError("STRUCTURE_WRITE_MISMATCH", "A structure step changed no row or several; nothing was "
                                                        "committed.", status=500)


# gov_login_enrollment_link 拒绝的原因。前三种是提交时才知道的状态，整个变更回滚、重新准备；STRUCTURE_CHANGE_REQUIRED
# 说明 commit 没在本事务记下这一步就调了它，是实现缺陷。
_LOGIN_REFUSED = {
    "PRINCIPAL_NOT_ELIGIBLE": "this principal is not an active person of this scope, or has had a credential or a "
                              "login link in this scope; reset or link it through the control plane.",
    "ENROLLMENT_UNAVAILABLE": "no unused, unexpired first-use enrollment matches this email and pairing code; the "
                              "person enrolls again at /oauth/enroll and passes on the new code.",
    "EMAIL_HAS_ACCOUNT": "this email already has a world login account, which is never overwritten here; link it with "
                         "the control plane's issue-invite.",
    "EXTERNAL_IDENTITY_LINKED": "the Google or Microsoft account in this enrollment is already linked to a world login "
                                "account; the person logs in with it, or enrolls again with another sign-in.",
}


def _link_login(conn: Any, scope_id: str, step: StepOpenLogin) -> None:
    result = conn.execute("SELECT public.gov_login_enrollment_link(%s,%s,%s,%s,%s) AS result",
                          (scope_id, step.principal_id, step.email, step.access_level,
                           step.pairing_code_sha256)).fetchone()["result"]
    refused = result.get("error")
    if refused in _LOGIN_REFUSED:
        raise GovernedError("INVALID_STATE", f"open_login: {_LOGIN_REFUSED[refused]} Nothing was committed.")
    if refused is not None:
        raise GovernedError("STRUCTURE_CHANGE_REQUIRED", f"open_login was refused ({refused}); nothing was committed.",
                            status=500)


def _write(conn: Any, scope_id: str, step: Step, recorded_by: str | None) -> None:
    if isinstance(step, StepAddPrincipal):
        conn.execute("INSERT INTO gov_principals (principal_id, scope_id, principal_type, display_name)"
                     " VALUES (%s,%s,%s,%s)", (step.principal_id, scope_id, step.principal_type, step.display_name))
    elif isinstance(step, StepGrantRole):
        conn.execute("INSERT INTO gov_role_assignments (assignment_id, scope_id, principal_id, domain_id, role, valid_to)"
                     " VALUES (%s,%s,%s,%s,%s,%s)",
                     (step.assignment_id, scope_id, step.principal_id, step.domain_id, step.role, step.valid_to))
    elif isinstance(step, StepRevokeRole):
        # 同 change_roles.py：行留着；不到期的记为此刻，已带到期时间的不往后挪。
        _update_one(conn, "UPDATE gov_role_assignments SET active=false, valid_to=LEAST(valid_to, clock_timestamp())"
                          " WHERE scope_id=%s AND assignment_id=%s AND active", (scope_id, step.assignment_id))
    elif isinstance(step, StepSetRoleExpiry):
        _update_one(conn, "UPDATE gov_role_assignments SET valid_to=%s WHERE scope_id=%s AND assignment_id=%s AND active",
                    (step.valid_to, scope_id, step.assignment_id))
    elif isinstance(step, StepOpenLogin):
        _link_login(conn, scope_id, step)
    else:
        conn.execute("INSERT INTO gov_domains (domain_id, scope_id, name) VALUES (%s,%s,%s)",
                     (step.domain_id, scope_id, step.name))
        conn.execute("INSERT INTO gov_activation_policies (policy_revision_id, scope_id, domain_id, policy_id, policy_seq,"
                     " content, recorded_by) VALUES (%s,%s,%s,%s,1,%s,%s)",
                     (step.policy_revision_id, scope_id, step.domain_id, step.policy_id,
                      Jsonb(world_v03_upgrade.activation_policy()), recorded_by))


def commit(conn: Any, scope_id: str, request: StructureRequest, actor: Actor) -> Outcome:
    """提交一份准备好的请求：锁 scope、认幂等、核对、推进 auth_epoch、记变更、照步骤写库、写完重读自检。

    调用者持有事务（HTTP 的治理事务，或控制面事务），本函数全程不提交、不换连接；抛错时调用者整个回滚。同一个
    change_id 再来：同一 scope、同一请求摘要、同一入口与提交人就返回原来那一行（replayed），什么都不写；否则
    IDEMPOTENCY_CONFLICT。没交给结构核心的 scope 答 STRUCTURE_NOT_MANAGED：那里三个旧脚本是写入方，结构核心不写。
    请求带的那一片必须正好是它的步骤涉及的那一片（请求由调用方持有，摘要谁都算得出，那一片不能由它说了算），否则
    INVALID_REQUEST。名册那一片在准备之后变了是 VERSION_CONFLICT，要重新准备、重新确认。写完重读不等于答应的改之后
    是实现缺陷，STRUCTURE_WRITE_MISMATCH（500）。"""
    scope = _lock_scope(conn, scope_id)
    scope_id = scope.scope_id  # 库里的规范写法：调用方给的可能是大写
    channel = "structure_interface" if isinstance(actor, Person) else "control_plane"
    principal_id = actor.principal_id if isinstance(actor, Person) else None
    existing = conn.execute(f"SELECT {_CHANGE_COLUMNS} FROM gov_structure_changes WHERE change_id=%s",
                            (request.change_id,)).fetchone()
    if existing is not None:
        replay = _change_view(existing)
        if (replay["scope_id"], replay["request_digest"], replay["channel"], replay["actor"]) == (
                scope_id, request.digest, channel, _actor_view(actor)):
            return Outcome(replay, True)
        raise GovernedError("IDEMPOTENCY_CONFLICT", "This change id was already used for a different request.")
    if request.scope_id != scope_id or request.actor_principal_id != principal_id:
        raise GovernedError("FORBIDDEN", "The request was not prepared for this scope by this submitter.")
    policy = current_policy(conn, scope_id)
    if policy is None:
        raise GovernedError("STRUCTURE_NOT_MANAGED")
    roster = world_roster.load(conn, scope)
    sliced = selection_of(request.baseline.selection)
    if sliced != selection(roster, request.steps):
        raise GovernedError("INVALID_REQUEST", "The request's baseline does not cover exactly what its steps touch; "
                                               "prepare it again.")
    if world_roster.digest(roster, sliced) != request.baseline.before_digest:
        raise GovernedError("VERSION_CONFLICT", "The roster changed since the request was prepared; prepare it again.")
    check(policy, roster, actor, request.steps)
    _require_world_scope(conn, scope_id, request.steps)
    if world_roster.digest(apply_steps(roster, request.steps), sliced) != request.baseline.after_digest:
        raise GovernedError("VERSION_CONFLICT", "The roster these steps would produce differs from the prepared one; "
                                                "prepare it again.")
    epoch = conn.execute("UPDATE gov_scopes SET auth_epoch=auth_epoch+1 WHERE scope_id=%s RETURNING auth_epoch",
                         (scope_id,)).fetchone()["auth_epoch"]
    body = request.model_dump(mode="json")
    row = conn.execute(
        f"""INSERT INTO gov_structure_changes (change_id, scope_id, channel, actor_principal_id, actor_label,
                                               request_digest, confirmation, reason, steps, baseline, auth_epoch)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING {_CHANGE_COLUMNS}""",
        (request.change_id, scope_id, channel, principal_id,
         actor.label if isinstance(actor, ControlPlane) else None, request.digest,
         Jsonb(actor.confirmation) if isinstance(actor, Person) else None, request.reason, Jsonb(body["steps"]),
         Jsonb(body["baseline"]), epoch)).fetchone()
    conn.execute("SELECT set_config('app.structure_change_id', %s, true)", (request.change_id,))
    for step in request.steps:
        _write(conn, scope_id, step, principal_id)
    conn.execute("SELECT set_config('app.structure_change_id', '', true)")
    if world_roster.digest(world_roster.load(conn, scope), sliced) != request.baseline.after_digest:
        raise GovernedError("STRUCTURE_WRITE_MISMATCH", "The roster read back after writing differs from the prepared "
                                                        "one; nothing was committed.", status=500)
    return Outcome(_change_view(row), False)


def apply_as_control_plane(conn: Any, scope_id: str, *, label: str, change: Intent | None = None,
                           reason: str | None = None, request: StructureRequest | None = None,
                           dry_run: bool = False) -> dict[str, Any]:
    """world-control structure-apply：主机上的人经控制面办一次结构变更，与结构接口同一套检查、同一个 commit、
    同一种记录（入口 control_plane，提交人是自报的 label）。调用者已在控制面事务里。

    change 加 reason：在这个事务里先锁 scope 行，现场准备并提交；dry_run 只准备，给出请求与那一片改之前、改之后的
    名册，不写库。request：原样提交一份先前 dry_run 得到的请求，同一份再提交是重放。"""
    if not 1 <= len(label.strip()) <= 200:
        raise GovernedError("INVALID_REQUEST", "The control-plane actor label is 1-200 characters.")
    if (change is None) == (request is None) or (change is not None and reason is None) or (
            request is not None and (reason is not None or dry_run)):
        raise GovernedError("INVALID_REQUEST", "Give a change with a reason (optionally a dry run), or a prepared "
                                               "request alone.")
    actor = ControlPlane(label)
    if change is not None:
        scope = _lock_scope(conn, scope_id)
        policy = current_policy(conn, scope_id)
        if policy is None:
            raise GovernedError("STRUCTURE_NOT_MANAGED")
        roster = world_roster.load(conn, scope)
        request = prepare(policy, roster, actor, change, reason, change_id=_new_id())
        _require_world_scope(conn, scope.scope_id, request.steps)
        if dry_run:
            sliced = selection_of(request.baseline.selection)
            return {"dry_run": True, "request": request.model_dump(mode="json"),
                    "before": world_roster.view(roster, sliced),
                    "after": world_roster.view(apply_steps(roster, request.steps), sliced)}
    outcome = commit(conn, scope_id, request, actor)
    return {"dry_run": False, "replayed": outcome.replayed, "change": outcome.change,
            "request": request.model_dump(mode="json")}
