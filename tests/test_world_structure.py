"""结构核心的纯函数（ADR-0022）：展开、检查、套用、准备。名册是手写的 Roster 值，不连库。

名册：公司、E&O、运营三个域；CEO 在公司域持 CEO（管家位），E&O 的 DRI 在 E&O 持 DOMAIN_DRI（管家位），一位 IC 在运营持
IC，一个 Agent，一位停用的人；另有已到期、还没生效、已撤的指派各一条。结构策略是 ADR-0022 本人定的默认：公司域的 CEO
全部操作，E&O 的 DOMAIN_DRI 除建域外全部操作。
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

from pydantic import TypeAdapter, ValidationError
import pytest

from memory_service_runtime.governed import canon, world_roster, world_v03_upgrade
from memory_service_runtime.governed import world_structure as structure
from memory_service_runtime.governed.errors import GovernedError
from memory_service_runtime.governed.world_roster import Activation, Assignment, Domain, Principal, Roster, Selection
from memory_service_runtime.governed.world_structure_models import (
    POLICY_SCHEMA, WORLD_ROLES, Email, Intent, PairingCode, PolicyContent, Step, StepAddPrincipal, StepCreateDomain,
    StepGrantRole, StepOpenLogin, StepRevokeRole, StepSetRoleExpiry, StructureRequest, role_fits,
)

ROOT = Path(__file__).resolve().parents[1]


def uid(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


NOW = datetime(2026, 11, 10, 4, 0, tzinfo=timezone.utc)
LATER = NOW + timedelta(days=30)
COMPANY, EO, OPS = uid(1), uid(2), uid(3)
CEO, DRI, IC, BOT, GONE = uid(11), uid(12), uid(13), uid(14), uid(15)
A_CEO, A_DRI, A_IC, A_BOT, A_GONE, A_OLD, A_SOON, A_LEFT, A_CEO_OPS = (uid(n) for n in range(21, 30))
STANDARD = canon.digest(world_v03_upgrade.activation_policy())
ACTIONS = len(world_v03_upgrade.activation_policy()["action_roles"])


def _activation() -> Activation:
    return Activation(1, "world/0.3", NOW - timedelta(days=9), STANDARD, ACTIONS)


ROSTER = Roster(
    "00000000-0000-4000-8000-000000000099", "tenant", "company", NOW,
    domains=(Domain(COMPANY, "公司", NOW, _activation()), Domain(EO, "E&O", NOW, _activation()),
             Domain(OPS, "运营", NOW, None)),
    principals=(Principal(CEO, "human", "Synthetic CEO", True, NOW), Principal(DRI, "human", "Synthetic DRI", True, NOW),
                Principal(IC, "human", "Synthetic IC", True, NOW), Principal(BOT, "agent", "Synthetic bot", True, NOW),
                Principal(GONE, "human", "Synthetic leaver", False, NOW)),
    assignments=(
        Assignment(A_CEO, CEO, COMPANY, "CEO", True, NOW, None),
        Assignment(A_DRI, DRI, EO, "DOMAIN_DRI", True, NOW, LATER),
        Assignment(A_IC, IC, OPS, "IC", True, NOW, None),
        Assignment(A_BOT, BOT, COMPANY, "AGENT", True, NOW, None),
        Assignment(A_GONE, GONE, OPS, "IC", True, NOW, None),
        Assignment(A_OLD, IC, EO, "IC", True, NOW - timedelta(days=2), NOW - timedelta(days=1)),
        Assignment(A_SOON, IC, COMPANY, "VERIFIER", True, NOW + timedelta(days=1), None),
        Assignment(A_LEFT, DRI, OPS, "IC", False, NOW, None),
        Assignment(A_CEO_OPS, CEO, OPS, "IC", True, NOW, None)))

EVERYTHING = ["add_principal", "grant_role", "revoke_role", "set_role_expiry", "create_domain"]


def policy(*grants: dict) -> structure.Policy:
    content = {"schema_version": POLICY_SCHEMA, "grants": list(grants or (
        {"holder": {"domain_id": COMPANY, "role": "CEO"}, "operations": EVERYTHING},
        {"holder": {"domain_id": EO, "role": "DOMAIN_DRI"}, "operations": EVERYTHING[:4]}))}
    return structure.Policy(1, PolicyContent.model_validate(content))


DEFAULT = policy()
OWNER = structure.ControlPlane("host operator")


def person(principal_id: str) -> structure.Person:
    return structure.Person(principal_id, {"mode": "current_dialogue", "text": "确认"})


def grant(principal_id: str, domain_id: str, role: str, *, valid_to: datetime | None = None,
          assignment_id: str = uid(90)) -> StepGrantRole:
    return StepGrantRole(step="grant_role", assignment_id=assignment_id, principal_id=principal_id,
                         domain_id=domain_id, role=role, valid_to=valid_to)


def revoke(assignment_id: str) -> StepRevokeRole:
    return StepRevokeRole(step="revoke_role", assignment_id=assignment_id)


def expiry(assignment_id: str, valid_to: datetime | None) -> StepSetRoleExpiry:
    return StepSetRoleExpiry(step="set_role_expiry", assignment_id=assignment_id, valid_to=valid_to)


def add(principal_id: str = uid(80), kind: str = "human", name: str = "Synthetic newcomer") -> StepAddPrincipal:
    return StepAddPrincipal(step="add_principal", principal_id=principal_id, principal_type=kind, display_name=name)


def domain(domain_id: str = uid(70), name: str = "新域", sha: str = STANDARD) -> StepCreateDomain:
    return StepCreateDomain(step="create_domain", domain_id=domain_id, name=name, policy_id=uid(71),
                            policy_revision_id=uid(72), activation_sha256=sha, contract_version="world/0.3")


def outcome(actor, steps, rules=DEFAULT) -> str | None:
    try:
        structure.check(rules, ROSTER, actor, steps)
    except GovernedError as exc:
        return exc.code
    return None


def intent(body: dict):
    return TypeAdapter(Intent).validate_python(body)


def ids(*values: str):
    return iter(values).__next__


# ------------------------------------------------------------------ 展开
def test_each_intent_expands_into_its_steps_taking_new_ids_in_order():
    added = intent({"intent": "add_principal", "principal_type": "human", "display_name": "Synthetic newcomer",
                    "roles": [{"domain_id": EO, "role": "IC"}, {"domain_id": OPS, "role": "VERIFIER", "valid_to": LATER}]})
    assert structure.expand(added, new_id=ids(uid(80), uid(81), uid(82))) == [
        add(uid(80)), grant(uid(80), EO, "IC", assignment_id=uid(81)),
        grant(uid(80), OPS, "VERIFIER", valid_to=LATER, assignment_id=uid(82))]

    changed = intent({"intent": "change_roles", "grant": [{"principal_id": IC, "domain_id": EO, "role": "IC"}],
                      "revoke": [A_IC], "set_expiry": [{"assignment_id": A_CEO_OPS, "valid_to": None}]})
    assert structure.expand(changed, new_id=ids(uid(83))) == [
        revoke(A_IC), expiry(A_CEO_OPS, None), grant(IC, EO, "IC", assignment_id=uid(83))]

    created = intent({"intent": "create_domain", "name": "新域", "roles": [{"principal_id": CEO, "role": "CEO"}]})
    assert structure.expand(created, new_id=ids(uid(70), uid(71), uid(72), uid(84))) == [
        domain(uid(70)), grant(CEO, uid(70), "CEO", assignment_id=uid(84))]

    for change in (added, changed, created):
        assert (structure.expand(change, new_id=ids(*(uid(n) for n in range(70, 90))))
                == structure.expand(change, new_id=ids(*(uid(n) for n in range(70, 90)))))


def test_intents_refuse_the_shapes_the_rules_forbid():
    for body in ({"intent": "change_roles"},
                 {"intent": "change_roles", "revoke": [A_IC], "set_expiry": [{"assignment_id": A_IC, "valid_to": None}]},
                 {"intent": "add_principal", "principal_type": "human", "display_name": " padded ", "roles": [
                     {"domain_id": EO, "role": "IC"}]},
                 {"intent": "add_principal", "principal_type": "human", "display_name": "x", "roles": []},
                 {"intent": "create_domain", "name": "新域", "roles": [{"principal_id": CEO, "role": "BOSS"}]},
                 *({"intent": "change_roles", "grant": [{"principal_id": IC, "domain_id": EO, "role": "IC",
                                                         "valid_to": moment}]}
                   for moment in ("2026-12-01T00:00:00", 1796083200, "1796083200"))):
        with pytest.raises(ValidationError):
            intent(body)


# ------------------------------------------------------------------ 检查：只对 Person 判的四条
def test_1_only_an_active_person_of_the_scope_submits():
    steps = [grant(IC, EO, "VERIFIER")]
    assert outcome(person(DRI), steps) is None
    for someone in (BOT, GONE, uid(99)):
        assert outcome(person(someone), steps) == "FORBIDDEN", someone
    assert outcome(person(CEO), steps, policy({"holder": {"domain_id": OPS, "role": "IC"}, "operations": EVERYTHING})) is None
    assert outcome(person(BOT), steps, policy({"holder": {"domain_id": COMPANY, "role": "AGENT"},
                                               "operations": EVERYTHING})) == "FORBIDDEN"  # Agent 坐在授权位置上也不行


def test_2_every_step_is_covered_by_a_grant_the_person_holds():
    steps = [grant(IC, EO, "VERIFIER")]
    assert outcome(person(DRI), steps) is None
    assert outcome(person(IC), steps) == "FORBIDDEN"
    expired = replace(ROSTER, as_of=LATER + timedelta(seconds=1))  # DRI 的指派到期，他就不再持有那条授权
    with pytest.raises(GovernedError, match="no grant"):
        structure.check(DEFAULT, expired, person(DRI), [grant(IC, EO, "VERIFIER", valid_to=LATER + timedelta(days=1))])


def test_the_eo_dri_cannot_create_a_domain_and_the_company_ceo_can():
    steps = [domain(), grant(IC, uid(70), "IC", assignment_id=uid(91))]
    assert outcome(person(CEO), steps) is None
    assert outcome(person(DRI), steps) == "FORBIDDEN"


def test_target_domains_and_roles_narrow_a_grant():
    own_domain = policy({"holder": {"domain_id": EO, "role": "DOMAIN_DRI"}, "operations": EVERYTHING,
                         "target_domains": "holder_domain"})
    assert outcome(person(DRI), [grant(IC, EO, "VERIFIER")], own_domain) is None
    assert outcome(person(DRI), [grant(IC, OPS, "VERIFIER")], own_domain) == "FORBIDDEN"
    assert outcome(person(DRI), [domain(), grant(IC, uid(70), "IC", assignment_id=uid(91))], own_domain) == "FORBIDDEN"
    some_roles = policy({"holder": {"domain_id": EO, "role": "DOMAIN_DRI"}, "operations": EVERYTHING[:4],
                         "roles": ["IC", "VERIFIER"]})
    assert outcome(person(DRI), [grant(IC, EO, "VERIFIER")], some_roles) is None
    assert outcome(person(DRI), [grant(IC, EO, "MISSION_DRI")], some_roles) == "FORBIDDEN"
    assert outcome(person(DRI), [revoke(A_IC)], some_roles) is None
    assert outcome(person(DRI), [revoke(A_CEO_OPS)], policy(
        {"holder": {"domain_id": EO, "role": "DOMAIN_DRI"}, "operations": ["revoke_role"], "roles": ["VERIFIER"]})
                   ) == "FORBIDDEN"


def test_different_steps_may_be_covered_by_different_grants():
    split = policy({"holder": {"domain_id": EO, "role": "DOMAIN_DRI"}, "operations": ["add_principal"]},
                   {"holder": {"domain_id": EO, "role": "DOMAIN_DRI"}, "operations": ["grant_role"], "roles": ["IC"]})
    assert outcome(person(DRI), [add(), grant(uid(80), OPS, "IC")], split) is None
    assert outcome(person(DRI), [add(), grant(uid(80), OPS, "VERIFIER")], split) == "FORBIDDEN"


def test_3_nobody_changes_their_own_roles_except_in_a_domain_they_create():
    assert outcome(person(CEO), [revoke(A_IC)]) is None
    assert outcome(person(CEO), [revoke(A_CEO_OPS)]) == "FORBIDDEN"
    assert outcome(person(CEO), [expiry(A_CEO_OPS, LATER)]) == "FORBIDDEN"
    assert outcome(person(CEO), [grant(IC, EO, "VERIFIER")]) is None
    assert outcome(person(CEO), [grant(CEO, EO, "VERIFIER")]) == "FORBIDDEN"
    assert outcome(person(CEO), [domain(), grant(CEO, uid(70), "CEO", assignment_id=uid(91))]) is None
    assert outcome(person(DRI), [revoke(A_CEO_OPS)]) is None


def test_4_steward_seats_refuse_a_person_and_admit_the_control_plane():
    for steps in ([grant(IC, COMPANY, "CEO")], [revoke(A_DRI)], [expiry(A_DRI, None)]):
        assert outcome(person(CEO), steps) == "FORBIDDEN", steps
        assert outcome(OWNER, steps) is None, steps
    assert outcome(person(DRI), [grant(IC, COMPANY, "MISSION_DRI")]) is None
    assert outcome(person(DRI), [grant(IC, COMPANY, "CEO")]) == "FORBIDDEN"


# ------------------------------------------------------------------ 检查：两个入口都判的
@pytest.mark.parametrize("actor", [person(CEO), OWNER], ids=["person", "control_plane"])
def test_5_an_agent_holds_only_agent_and_a_person_never_does(actor):
    assert outcome(actor, [grant(BOT, EO, "AGENT")]) is None
    assert outcome(actor, [grant(BOT, EO, "IC")]) == "INVALID_REQUEST"
    assert outcome(actor, [grant(IC, EO, "VERIFIER")]) is None
    assert outcome(actor, [grant(IC, EO, "AGENT")]) == "INVALID_REQUEST"


@pytest.mark.parametrize("actor", [person(CEO), OWNER], ids=["person", "control_plane"])
def test_6_an_expiry_lies_after_now(actor):
    assert outcome(actor, [grant(IC, EO, "VERIFIER", valid_to=NOW + timedelta(seconds=1))]) is None
    assert outcome(actor, [grant(IC, EO, "VERIFIER", valid_to=NOW)]) == "INVALID_REQUEST"
    assert outcome(actor, [expiry(A_IC, NOW + timedelta(seconds=1))]) is None
    assert outcome(actor, [expiry(A_IC, NOW - timedelta(seconds=1))]) == "INVALID_REQUEST"


def test_an_expiry_that_changes_nothing_is_refused():
    assert outcome(OWNER, [expiry(A_DRI, None)]) is None
    assert outcome(OWNER, [expiry(A_DRI, LATER + timedelta(seconds=1))]) is None
    assert outcome(OWNER, [expiry(A_DRI, LATER.astimezone(timezone(timedelta(hours=8))))]) == "INVALID_REQUEST"
    assert outcome(OWNER, [expiry(A_IC, None)]) == "INVALID_REQUEST"


@pytest.mark.parametrize("actor", [person(CEO), OWNER], ids=["person", "control_plane"])
def test_7_a_new_principal_gets_a_role_in_the_same_request(actor):
    assert outcome(actor, [add(), grant(uid(80), EO, "IC")]) is None
    assert outcome(actor, [add()]) == "INVALID_REQUEST"
    assert outcome(actor, [add(), grant(IC, EO, "VERIFIER")]) == "INVALID_REQUEST"


@pytest.mark.parametrize("actor", [person(CEO), OWNER], ids=["person", "control_plane"])
def test_8_one_open_assignment_per_principal_domain_and_role(actor):
    assert outcome(actor, [grant(IC, OPS, "VERIFIER")]) is None
    assert outcome(actor, [grant(IC, OPS, "IC")]) == "INVALID_STATE"  # 生效中
    assert outcome(actor, [grant(IC, COMPANY, "VERIFIER")]) == "INVALID_STATE"  # 还没生效
    assert outcome(actor, [grant(IC, EO, "IC")]) is None  # 已到期的不算
    assert outcome(actor, [grant(DRI, OPS, "IC")]) is None  # 已撤的不算
    assert outcome(actor, [revoke(A_IC), grant(IC, OPS, "IC")]) is None
    assert outcome(actor, [grant(IC, EO, "VERIFIER"), grant(IC, EO, "VERIFIER", assignment_id=uid(91))]
                   ) == "INVALID_STATE"


@pytest.mark.parametrize("actor", [person(CEO), OWNER], ids=["person", "control_plane"])
def test_9_revoke_and_expiry_point_at_an_assignment_in_force_once(actor):
    assert outcome(actor, [revoke(A_IC)]) is None
    assert outcome(actor, [revoke(uid(98))]) == "NOT_FOUND"
    assert outcome(actor, [expiry(uid(98), None)]) == "NOT_FOUND"
    for assignment_id in (A_OLD, A_SOON, A_LEFT, A_GONE):
        assert outcome(actor, [revoke(assignment_id)]) == "INVALID_STATE", assignment_id
        assert outcome(actor, [expiry(assignment_id, LATER)]) == "INVALID_STATE", assignment_id
    assert outcome(actor, [revoke(A_IC), expiry(A_IC, LATER)]) == "INVALID_REQUEST"
    assert outcome(actor, [grant(IC, EO, "VERIFIER"), revoke(uid(90))]) == "INVALID_REQUEST"


@pytest.mark.parametrize("actor", [person(CEO), OWNER], ids=["person", "control_plane"])
def test_10_a_grant_names_an_active_principal_and_an_existing_domain(actor):
    assert outcome(actor, [grant(IC, EO, "VERIFIER")]) is None
    assert outcome(actor, [grant(uid(97), EO, "VERIFIER")]) == "NOT_FOUND"
    assert outcome(actor, [grant(IC, uid(96), "VERIFIER")]) == "NOT_FOUND"
    assert outcome(actor, [grant(GONE, EO, "VERIFIER")]) == "INVALID_STATE"


@pytest.mark.parametrize("actor", [person(CEO), OWNER], ids=["person", "control_plane"])
def test_11_new_ids_are_new_and_domain_names_unique(actor):
    assert outcome(actor, [add(), grant(uid(80), EO, "IC")]) is None
    assert outcome(actor, [add(IC), grant(IC, EO, "VERIFIER")]) == "INVALID_STATE"
    assert outcome(actor, [grant(IC, EO, "VERIFIER", assignment_id=A_CEO)]) == "INVALID_STATE"
    assert outcome(actor, [domain(), grant(IC, uid(70), "IC", assignment_id=uid(91))]) is None
    assert outcome(actor, [domain(EO), grant(IC, EO, "VERIFIER", assignment_id=uid(91))]) == "INVALID_STATE"
    assert outcome(actor, [domain(name="E&O"), grant(IC, uid(70), "IC", assignment_id=uid(91))]) == "INVALID_STATE"


@pytest.mark.parametrize("actor", [person(CEO), OWNER], ids=["person", "control_plane"])
def test_12_a_new_domain_installs_the_current_standard_policy(actor):
    assert outcome(actor, [domain(), grant(IC, uid(70), "IC", assignment_id=uid(91))]) is None
    assert outcome(actor, [domain(sha="0" * 64), grant(IC, uid(70), "IC", assignment_id=uid(91))]) == "VERSION_CONFLICT"


def test_later_steps_see_what_earlier_steps_created():
    assert outcome(OWNER, [grant(uid(80), uid(70), "IC")]) == "NOT_FOUND"
    assert outcome(OWNER, [domain(), add(), grant(uid(80), uid(70), "IC")]) is None


# ------------------------------------------------------------------ 套用
def test_each_step_changes_the_roster_and_its_digest():
    def effect(steps: list[Step], **named):
        named = {key: frozenset(value) for key, value in named.items()}
        after = structure.apply_steps(ROSTER, steps)
        assert world_roster.digest(after, Selection(**named)) != world_roster.digest(ROSTER, Selection(**named))
        assert after.as_of == ROSTER.as_of
        return world_roster.view(after, Selection(status="all", **named))

    view = effect([add(), grant(uid(80), EO, "IC")], principal_ids={uid(80)})
    assert [(p["principal_id"], p["active"], p["standing"], p["created_at"]) for p in view["principals"]] == [
        (uid(80), True, "effective", None)]
    assert [(a["assignment_id"], a["status"], a["valid_from"]) for a in view["assignments"]] == [(uid(90), "in_force", None)]
    view = effect([add()], principal_ids={uid(80)})
    assert [p["standing"] for p in view["principals"]] == ["no_role"]
    view = effect([revoke(A_IC)], principal_ids={IC}, domain_ids={OPS})
    assert [(a["assignment_id"], a["status"]) for a in view["assignments"]] == [(A_IC, "revoked")]
    view = effect([expiry(A_IC, LATER)], principal_ids={IC}, domain_ids={OPS})
    assert [(a["assignment_id"], a["valid_to"]) for a in view["assignments"]] == [(A_IC, "2026-12-10T04:00:00Z")]
    view = effect([domain()], domain_ids={uid(70)})
    assert view["domains"] == [{"domain_id": uid(70), "name": "新域", "created_at": None, "activation": {
        "status": "installed", "policy_seq": 1, "contract_version": "world/0.3", "installed_at": None,
        "content_sha256": STANDARD, "actions": ACTIONS}}]


def test_applying_steps_leaves_its_input_unchanged():
    before = replace(ROSTER)
    structure.apply_steps(ROSTER, [revoke(A_IC), expiry(A_CEO_OPS, LATER), add(), grant(uid(80), EO, "IC"), domain()])
    assert ROSTER == before and ROSTER.assignments == before.assignments


def test_the_selection_names_every_principal_and_domain_the_steps_touch():
    assert structure.selection(ROSTER, [revoke(A_IC), domain(), add(), grant(uid(80), uid(70), "IC")]) == Selection(
        frozenset({OPS, uid(70)}), frozenset({IC, uid(80)}), "current")


# ------------------------------------------------------------------ 准备
def test_prepare_carries_both_digests_of_the_slice_and_its_own_digest():
    change = intent({"intent": "change_roles", "revoke": [A_IC], "grant": [{"principal_id": IC, "domain_id": EO,
                                                                            "role": "VERIFIER", "valid_to": LATER}]})
    request = structure.prepare(DEFAULT, ROSTER, person(DRI), change, "IC 从运营调到 E&O 做验收",
                                change_id=uid(60), new_id=ids(uid(61)))
    steps = [revoke(A_IC), grant(IC, EO, "VERIFIER", valid_to=LATER, assignment_id=uid(61))]
    sliced = Selection(frozenset({OPS, EO}), frozenset({IC}), "current")
    assert request.steps == steps and request.actor_principal_id == DRI and request.change_id == uid(60)
    assert request.baseline.selection.model_dump() == {"domain_ids": sorted({OPS, EO}), "principal_ids": [IC]}
    assert request.baseline.before_digest == world_roster.digest(ROSTER, sliced)
    assert request.baseline.after_digest == world_roster.digest(structure.apply_steps(ROSTER, steps), sliced)
    assert structure.prepare(DEFAULT, ROSTER, OWNER, change, "主机上救急：同一件事",
                             change_id=uid(60), new_id=ids(uid(61))).actor_principal_id is None

    body = request.model_dump(mode="json")
    assert StructureRequest.model_validate(body) == request
    for field, value in (("reason", "IC 从运营调到 E&O 做验收，改过"), ("change_id", uid(62)),
                         ("steps", body["steps"][:1])):
        with pytest.raises(ValidationError, match="digest does not match"):
            StructureRequest.model_validate({**body, field: value})


def test_the_baseline_moves_when_a_listed_person_s_standing_changes_outside_the_slice():
    change = intent({"intent": "change_roles", "grant": [{"principal_id": BOT, "domain_id": EO, "role": "AGENT"}]})
    request = structure.prepare(DEFAULT, ROSTER, OWNER, change, "Agent 也进 E&O", change_id=uid(60), new_id=ids(uid(61)))
    sliced = structure.selection_of(request.baseline.selection)
    assert A_BOT not in {item["assignment_id"] for item in world_roster.view(ROSTER, sliced)["assignments"]}
    elsewhere = structure.apply_steps(ROSTER, [revoke(A_BOT)])  # 片外：Agent 在公司域唯一的生效指派被撤，他变成 no_role
    assert world_roster.digest(elsewhere, sliced) != request.baseline.before_digest
    unrelated = structure.apply_steps(ROSTER, [revoke(A_IC)])  # 片外，也不涉及片里的人：基线不动
    assert world_roster.digest(unrelated, sliced) == request.baseline.before_digest


def test_prepare_refuses_what_check_refuses_and_a_reason_too_short():
    change = intent({"intent": "change_roles", "revoke": [A_DRI]})
    with pytest.raises(GovernedError) as refused:
        structure.prepare(DEFAULT, ROSTER, person(CEO), change, "换掉 E&O 的 DRI", change_id=uid(60))
    assert refused.value.code == "FORBIDDEN"
    with pytest.raises(ValidationError):
        structure.prepare(DEFAULT, ROSTER, OWNER, change, "  短  ", change_id=uid(60))


def test_provision_takes_the_role_rules_from_the_structure_core():
    spec = importlib.util.spec_from_file_location("world_02_provision", ROOT / "deploy" / "world-02" / "provision.py")
    provision = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(provision)
    assert provision.WORLD_ROLES is WORLD_ROLES and provision.role_fits is role_fits


# ------------------------------------------------------------------ 开通登录（ADR-0022 决定六）
CODE = "7K3M9QXR2D4F"  # 「第一次使用」页给的配对码，规范形式
CODE_SHA = hashlib.sha256(CODE.encode()).hexdigest()
OPENER = policy({"holder": {"domain_id": COMPANY, "role": "CEO"}, "operations": [*EVERYTHING, "open_login"]},
                {"holder": {"domain_id": EO, "role": "DOMAIN_DRI"}, "operations": [*EVERYTHING[:4], "open_login"]})


def opening(principal_id: str = IC, email: str = "ic@example.test", level: str = "full") -> StepOpenLogin:
    return StepOpenLogin(step="open_login", principal_id=principal_id, email=email, access_level=level,
                         pairing_code_sha256=CODE_SHA)


@pytest.mark.parametrize(("typed", "code"), [
    ("7K3M-9QXR-2D4F", CODE), ("7k3m9qxr2d4f", CODE), (" 7K3M 9QXR\t2D4F ", CODE),
    ("IQOZ-abcd-efgh", "1Q0ZABCDEFGH"), ("lqoz abcd efgh", "1Q0ZABCDEFGH")])
def test_a_pairing_code_is_read_leniently_into_twelve_crockford_characters(typed, code):
    assert TypeAdapter(PairingCode).validate_python(typed) == code


@pytest.mark.parametrize("typed", ["7K3M-9QXR-2D4", "7K3M-9QXR-2D4F-0", "7K3M-9QXR-2D4U", "7K3M-9QXR-2D4*", "", 123456789012])
def test_a_pairing_code_of_the_wrong_length_or_letters_is_refused(typed):
    with pytest.raises(ValidationError):
        TypeAdapter(PairingCode).validate_python(typed)


def test_an_email_is_trimmed_and_lowercased_and_must_look_like_one():
    assert TypeAdapter(Email).validate_python("  Newcomer@Example.TEST ") == "newcomer@example.test"
    for typed in ("newcomer.example.test", "new comer@example.test", "newcomer@", "@example.test", "a@",
                  "a@" + "b" * 253):
        with pytest.raises(ValidationError):
            TypeAdapter(Email).validate_python(typed)


def test_a_login_expands_into_one_step_that_carries_only_the_code_digest():
    added = intent({"intent": "add_principal", "principal_type": "human", "display_name": "Synthetic newcomer",
                    "roles": [{"domain_id": EO, "role": "IC"}],
                    "login": {"email": " Newcomer@Example.TEST", "pairing_code": "7k3m-9qxr-2d4f"}})
    steps = structure.expand(added, new_id=ids(uid(80), uid(81)))
    assert steps == [add(uid(80)), grant(uid(80), EO, "IC", assignment_id=uid(81)),
                     opening(uid(80), email="newcomer@example.test")]
    read_only = intent({"intent": "open_login", "principal_id": IC, "email": "IC@example.test",
                        "pairing_code": "7K3M 9QXR 2D4F", "read_only": True})
    assert structure.expand(read_only, new_id=ids()) == [opening(IC, level="read")]
    dumped = json.dumps([step.model_dump(mode="json") for step in [*steps, *structure.expand(read_only, new_id=ids())]])
    assert CODE not in dumped and "7k3m" not in dumped


def test_login_intents_refuse_an_agent_and_malformed_fields():
    agent = {"intent": "add_principal", "principal_type": "agent", "display_name": "Synthetic bot",
             "roles": [{"domain_id": EO, "role": "AGENT"}]}
    assert intent(agent).login is None
    for body in ({**agent, "login": {"email": "bot@example.test", "pairing_code": CODE}},
                 {"intent": "open_login", "email": "ic@example.test", "pairing_code": CODE},
                 {"intent": "open_login", "principal_id": IC, "email": "ic@example.test", "pairing_code": "SHORT"},
                 {"intent": "open_login", "principal_id": IC, "email": "not an email", "pairing_code": CODE},
                 {"intent": "open_login", "principal_id": IC, "email": "ic@example.test", "pairing_code": CODE,
                  "access_level": "full"}):
        with pytest.raises(ValidationError):
            intent(body)


@pytest.mark.parametrize("actor", [person(DRI), OWNER], ids=["person", "control_plane"])
def test_a_login_is_opened_only_for_an_active_person_and_once_per_request(actor):
    assert outcome(actor, [opening(IC)], OPENER) is None
    assert outcome(actor, [add(), grant(uid(80), EO, "IC"), opening(uid(80))], OPENER) is None  # 本请求新建的人
    assert outcome(actor, [opening(BOT)], OPENER) == "INVALID_REQUEST"
    assert outcome(actor, [opening(GONE)], OPENER) == "INVALID_STATE"
    assert outcome(actor, [opening(uid(97))], OPENER) == "NOT_FOUND"
    assert outcome(actor, [opening(IC), opening(IC, email="other@example.test")], OPENER) == "INVALID_REQUEST"


def test_a_person_opens_a_login_only_with_the_operation_and_never_their_own():
    assert outcome(person(DRI), [opening(IC)]) == "FORBIDDEN"  # 已装的默认策略不含 open_login
    assert outcome(person(DRI), [add(), grant(uid(80), EO, "IC"), opening(uid(80))]) == "FORBIDDEN"
    assert outcome(OWNER, [opening(IC)]) is None  # 控制面不看结构策略
    assert outcome(person(DRI), [opening(DRI)], OPENER) == "FORBIDDEN"
    assert outcome(person(CEO), [opening(IC)], OPENER) is None
    assert outcome(person(IC), [opening(CEO)], OPENER) == "FORBIDDEN"  # 没坐在授权位置上


def test_opening_a_login_is_judged_like_changing_each_role_the_person_holds():
    # 管家位上的人：开通登录同改他的角色，经结构接口不行，走控制面
    assert outcome(person(CEO), [opening(DRI)], OPENER) == "FORBIDDEN"
    assert outcome(person(DRI), [opening(CEO)], OPENER) == "FORBIDDEN"
    assert outcome(OWNER, [opening(DRI)], OPENER) is None
    # 只管本域的条目：IC 的角色在运营和公司，不在 E&O
    narrow = policy({"holder": {"domain_id": EO, "role": "DOMAIN_DRI"}, "operations": ["open_login"],
                     "target_domains": "holder_domain", "roles": ["IC"]})
    assert outcome(person(DRI), [opening(CEO)], narrow) == "FORBIDDEN"
    assert outcome(person(DRI), [opening(IC)], narrow) == "FORBIDDEN"
    in_eo = policy({"holder": {"domain_id": EO, "role": "DOMAIN_DRI"}, "operations": ["add_principal", "grant_role"]},
                   {"holder": {"domain_id": EO, "role": "DOMAIN_DRI"}, "operations": ["open_login"],
                    "target_domains": "holder_domain"})
    newcomer = [add(), grant(uid(80), EO, "IC")]
    assert outcome(person(DRI), [*newcomer, opening(uid(80))], in_eo) is None
    # 同一请求里先授的角色也算
    assert outcome(person(DRI), [*newcomer, grant(uid(80), OPS, "IC", assignment_id=uid(91)), opening(uid(80))],
                   in_eo) == "FORBIDDEN"
    # 只能动某几种角色的条目：IC 在公司还有一条没生效的 VERIFIER
    only_ic = policy({"holder": {"domain_id": EO, "role": "DOMAIN_DRI"}, "operations": ["open_login"],
                      "roles": ["IC"]})
    assert outcome(person(DRI), [opening(IC)], only_ic) == "FORBIDDEN"
    both = policy({"holder": {"domain_id": EO, "role": "DOMAIN_DRI"}, "operations": ["open_login"],
                   "roles": ["IC", "VERIFIER"]})
    assert outcome(person(DRI), [opening(IC)], both) is None


def test_opening_a_login_leaves_the_roster_as_is_and_puts_the_person_in_the_slice():
    assert structure.apply_steps(ROSTER, [opening(IC)]) == ROSTER
    assert structure.selection(ROSTER, [opening(IC)]) == Selection(frozenset(), frozenset({IC}), "current")


def test_the_request_digest_covers_the_code_digest_of_a_login():
    change = intent({"intent": "open_login", "principal_id": IC, "email": "ic@example.test", "pairing_code": CODE})
    request = structure.prepare(OPENER, ROSTER, person(DRI), change, "给 IC 开通登录", change_id=uid(60))
    assert request.steps == [opening(IC)]
    assert request.baseline.before_digest == request.baseline.after_digest
    body = request.model_dump(mode="json")
    assert CODE not in json.dumps(body)
    with pytest.raises(ValidationError, match="digest does not match"):
        StructureRequest.model_validate({**body, "steps": [{**body["steps"][0], "pairing_code_sha256": "0" * 64}]})


@pytest.mark.parametrize(("answer", "code", "status"), [
    ({"error": "PRINCIPAL_NOT_ELIGIBLE"}, "INVALID_STATE", 409),
    ({"error": "ENROLLMENT_UNAVAILABLE"}, "INVALID_STATE", 409),
    ({"error": "EMAIL_HAS_ACCOUNT"}, "INVALID_STATE", 409),
    ({"error": "STRUCTURE_CHANGE_REQUIRED"}, "STRUCTURE_CHANGE_REQUIRED", 500)])
def test_a_refused_login_step_fails_the_whole_change(answer, code, status):
    sent = []

    class Conn:
        def execute(self, sql, params):
            sent.append(params)
            return SimpleNamespace(fetchone=lambda: {"result": answer})

    with pytest.raises(GovernedError) as refused:
        structure._write(Conn(), ROSTER.scope_id, opening(IC), None)
    assert (refused.value.code, refused.value.status) == (code, status)
    assert sent == [(ROSTER.scope_id, IC, "ic@example.test", "full", CODE_SHA)]
    if answer["error"] == "EMAIL_HAS_ACCOUNT":
        assert "issue-invite" in refused.value.message
