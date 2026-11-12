"""Server-side protocol attribution, support matrix and write fences (A1).

Protocol ownership is decided by the server from registered bindings, policies
and the support registry — never from client declarations. The optional request
field ``contract_version`` only declares which action format the client
understands; when absent it must not change the legacy request_hash
(model_dump(exclude_none=True)).

Gate ordering: the caller is authenticated and authorized (404/403 boundaries)
BEFORE any protocol error is revealed, so protocol details never leak the
existence of an invisible object. prepare and execute share this module, so a
request that will be fenced at execute is also fenced at prepare.

The database-level fences (migration 0018) complement these gates: every object
needs a binding at commit time, and governed writes require the per-transaction
write-capability GUC carried only by current runtime code. That stops stale
pre-A1 binaries from writing; it is not a security boundary against arbitrary
SQL from the application role.
"""
from __future__ import annotations

from typing import Any

from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr

from . import db, profile
from .errors import GovernedError


def _fail(code: str, message: str = "") -> None:
    raise GovernedError(code, message, status=409)


# 本进程编译支持的 (protocol_id, contract_version) 全集。登记内容（registry
# 行的 can_write/actions 等）不能扩大该集合：未在此集合中的组合一律
# PROTOCOL_NOT_SUPPORTED，即使控制面登记声称可写。新增支持必须改代码并发布。
SUPPORTED_PROTOCOL_CONTRACTS = frozenset(
    {
        (profile.LEGACY_PROTOCOL_ID, profile.LEGACY_CONTRACT_VERSION),
        ("tkos.world", "tkos.world/0.2"),
        ("tkos.world", "tkos.world/0.3"),
        (profile.CONTRACT_A_PROTOCOL_ID, profile.CONTRACT_A_CONTRACT_VERSION),
    }
)

# 已退役（#245）：编译期不再支持；拒绝时告诉调用方改用什么（X2）。
RETIRED_PROTOCOL_CONTRACTS: dict[tuple[str, str], str] = {
    ("tkos.world", "tkos.world/0.1"): ("tkos.world/0.1 is retired (#245) and no longer accepted by this server; "
                                       "write with contract_version tkos.world/0.3 through the world API."),
    **{("tkos.method", version): (f"{version} is retired (#245) and no longer accepted by this server; "
                                  "write with contract_version tkos.world/0.3 through the world API.")
       for version in ("tkos.method/0.1", "tkos.method/0.2", "tkos.method/0.3", "tkos.method/0.4", "tkos.method/0.5")},
}

# A3 执行交接沿用 legacy 的动作名，退的是 Contract-A 下的这几类对象，所以按 (protocol_id, object_type) 记；A3 在 A2 的
# CompanyReference 上另有成果评估这一个动作，按 (protocol_id, object_type, action_type) 记。A2 公司组合同样按它的七类
# 对象记；它自己的六个动作名不在请求模型里，到不了这里。
_A3_RETIRED = ("(A3 execution handover) is retired (#245) and no longer accepted by this server; "
               "write with contract_version tkos.world/0.3 through the world API.")
_A2_RETIRED = ("(A2 company composition) is retired (#245) and no longer accepted by this server; "
               "write with contract_version tkos.world/0.3 through the world API.")
RETIRED_OBJECT_TYPES: dict[tuple[str, str], str] = {
    **{(profile.CONTRACT_A_PROTOCOL_ID, object_type):
       f"{object_type} under {profile.CONTRACT_A_CONTRACT_VERSION} {_A3_RETIRED}"
       for object_type in ("ExecutionCommitment", "ExecutionPlan", "WorkItem", "Deliverable")},
    **{(profile.CONTRACT_A_PROTOCOL_ID, object_type):
       f"{object_type} under {profile.CONTRACT_A_CONTRACT_VERSION} {_A2_RETIRED}"
       for object_type in ("CompanyReference", "CapacityObservation", "FormationRound", "DomainSubmission",
                           "CompanyComposition", "Mission", "DomainCommitment")},
}
RETIRED_TARGET_ACTIONS: dict[tuple[str, str, str], str] = {
    (profile.CONTRACT_A_PROTOCOL_ID, "CompanyReference", "record_outcome_assessment"):
        f"record_outcome_assessment on CompanyReference under {profile.CONTRACT_A_CONTRACT_VERSION} {_A3_RETIRED}",
}


def _refuse_retired(registry: RegistryContent, protocol_id: str, object_type: str | None,
                    action_type: str | None) -> None:
    """只在登记装过这个动作或类型时才回退役信息：没开过 A2、A3 的 Contract-A 登记，答复与退役前一字不差。按动作记的
    条目比按类型记的具体，先查：装过 A3 的登记里，CompanyReference 上的成果评估仍说 A3 退役。"""
    message = (RETIRED_TARGET_ACTIONS.get((protocol_id, object_type, action_type))
               if action_type in registry.actions else None)
    if message is None and object_type in registry.object_types:
        message = RETIRED_OBJECT_TYPES.get((protocol_id, object_type))
    if message:
        _fail("PROTOCOL_NOT_SUPPORTED", message)


# 写入已退役、读历史仍按原契约解读的组合：0.3、0.2 的读侧还要读 0.1 的对象（ADR-0011）。
READ_ONLY_PROTOCOL_CONTRACTS = frozenset({("tkos.world", "tkos.world/0.1")})

# 已退役组合的 profile 结构版本：控制面装这类 profile 时直接回退役信息，不走逐字段校验。
RETIRED_PROFILE_SCHEMAS: dict[str, tuple[str, str]] = {
    "tkos.world-profile/0.1": ("tkos.world", "tkos.world/0.1"),
    "tkos.method-profile/0.1": ("tkos.method", "tkos.method/0.1"),
    "tkos.method-profile/0.2": ("tkos.method", "tkos.method/0.2"),
    "tkos.method-profile/0.3": ("tkos.method", "tkos.method/0.3"),
    "tkos.method-profile/0.4": ("tkos.method", "tkos.method/0.4"),
    "tkos.method-profile/0.5": ("tkos.method", "tkos.method/0.5"),
}


def refuse_retired(contract_version: str | None) -> None:
    """声明或登记的契约版本已退役就拒。契约版本串自带协议前缀，只按它查表。"""
    for (_, version), message in RETIRED_PROTOCOL_CONTRACTS.items():
        if version == contract_version:
            _fail("PROTOCOL_NOT_SUPPORTED", message)


# ---------------------------------------------------------------- row readers


def current_binding(conn: Any, scope_id: str, object_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        """SELECT * FROM gov_object_protocol_bindings
           WHERE scope_id=%s AND object_id=%s
           ORDER BY binding_version DESC, recorded_at DESC, binding_id DESC LIMIT 1""",
        (scope_id, object_id),
    ).fetchone()
    return db.jsonable(row) if row is not None else None


def installed_profile(conn: Any, scope_id: str, profile_id: str, revision: str) -> dict[str, Any] | None:
    row = conn.execute(
        """SELECT * FROM gov_method_profile_revisions
           WHERE scope_id=%s AND profile_id=%s AND revision=%s""",
        (scope_id, profile_id, revision),
    ).fetchone()
    return db.jsonable(row) if row is not None else None


def current_registry(conn: Any, scope_id: str, protocol_id: str, contract_version: str | None = None) -> dict[str, Any] | None:
    if protocol_id in ("tkos.method", "tkos.world") and contract_version is not None:
        row = conn.execute(
            """SELECT * FROM gov_protocol_support_registry
               WHERE scope_id=%s AND protocol_id=%s AND contract_version=%s
               ORDER BY registry_seq DESC, recorded_at DESC, registry_row_id DESC LIMIT 1""",
            (scope_id, protocol_id, contract_version),
        ).fetchone()
        return db.jsonable(row) if row is not None else None
    row = conn.execute(
        """SELECT * FROM gov_protocol_support_registry
           WHERE scope_id=%s AND protocol_id=%s
           ORDER BY registry_seq DESC, recorded_at DESC, registry_row_id DESC LIMIT 1""",
        (scope_id, protocol_id),
    ).fetchone()
    return db.jsonable(row) if row is not None else None


def creation_policy(conn: Any, scope_id: str, domain_id: str) -> dict[str, Any] | None:
    """Domain policy overrides the scope default; absence of both fails closed."""
    row = conn.execute(
        """SELECT * FROM gov_protocol_policies
           WHERE scope_id=%s AND domain_id=%s
           ORDER BY policy_seq DESC, recorded_at DESC, policy_row_id DESC LIMIT 1""",
        (scope_id, domain_id),
    ).fetchone()
    if row is not None:
        return db.jsonable(row)
    row = conn.execute(
        """SELECT * FROM gov_protocol_policies
           WHERE scope_id=%s AND domain_id IS NULL
           ORDER BY policy_seq DESC, recorded_at DESC, policy_row_id DESC LIMIT 1""",
        (scope_id,),
    ).fetchone()
    return db.jsonable(row) if row is not None else None


# ------------------------------------------------------- strict content models


class ProfileRefSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile_id: StrictStr
    revision: StrictStr


class PolicyContent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    default_protocol: StrictStr
    default_contract_version: StrictStr
    allow_legacy_create: StrictBool
    record_origin: StrictStr
    default_profile_ref: ProfileRefSpec
    experimental: StrictBool
    notes: StrictStr


class RegistryContent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    can_read: StrictBool
    can_create: StrictBool
    can_write: StrictBool
    evidence_upload: StrictBool
    actions: list[StrictStr]
    object_types: list[StrictStr]
    readonly_compat: list[StrictStr]
    notes: StrictStr


def _policy_content(row: dict[str, Any]) -> PolicyContent:
    try:
        return PolicyContent.model_validate(row["content"])
    except Exception as exc:
        _fail("PROTOCOL_NOT_SUPPORTED", "The registered protocol policy is not interpretable.")
        raise AssertionError from exc  # unreachable


def _registry_content(row: dict[str, Any]) -> RegistryContent:
    try:
        return RegistryContent.model_validate(row["content"])
    except Exception as exc:
        _fail("PROTOCOL_NOT_SUPPORTED", "The protocol support registry entry is not interpretable.")
        raise AssertionError from exc  # unreachable


def _check_binding_profile(conn: Any, scope_id: str, binding: dict[str, Any]) -> None:
    """The bound profile must be installed, hash-matched AND semantically belong
    to the binding's protocol — a correct hash of the wrong profile kind never
    makes a legacy binding out of a Contract-A core, or vice versa."""
    installed = installed_profile(conn, scope_id, binding["profile_id"], binding["profile_revision"])
    if installed is None or installed["canonical_hash"] != binding["profile_canonical_hash"]:
        _fail("METHOD_PROFILE_UNSUPPORTED")
    implied = profile.implied_protocol(installed["schema_version"], installed["content"])
    if implied != (binding["protocol_id"], binding["contract_version"]):
        _fail("METHOD_PROFILE_UNSUPPORTED")


def _check_registry(conn: Any, scope_id: str, protocol_id: str,
                    contract_version: str) -> RegistryContent:
    """Registry row must exist, match the exact contract_version, and name a
    (protocol_id, contract_version) pair compiled into this runtime."""
    refuse_retired(contract_version)
    if (protocol_id, contract_version) not in SUPPORTED_PROTOCOL_CONTRACTS:
        _fail("PROTOCOL_NOT_SUPPORTED")
    row = current_registry(conn, scope_id, protocol_id, contract_version)
    if row is None or row["contract_version"] != contract_version:
        _fail("PROTOCOL_NOT_SUPPORTED")
    return _registry_content(row)


def world_models(contract_version: str) -> Any:
    """world 各版本的请求模型模块：动作参数与目标表按版本取，各版本的同名动作互不借用。每个版本都写明，
    不认识的版本拒绝。"""
    if contract_version == "tkos.world/0.3":
        from . import world_v03_models
        return world_v03_models
    if contract_version == "tkos.world/0.2":
        from . import world_v02_models
        return world_v02_models
    _fail("PROTOCOL_NOT_SUPPORTED")


def gate_world_action(conn: Any, scope_id: str, action_type: str, contract_version: str) -> str:
    """不落在某个对象上的 world 动作（外部事件）：该版本的支持登记列出该动作且可写。声明的契约已由请求信封
    限定为 world。"""
    registry = _check_registry(conn, scope_id, "tkos.world", contract_version)
    if action_type not in registry.actions:
        _fail("ACTION_NOT_SUPPORTED_FOR_PROTOCOL")
    if not registry.can_write:
        _fail("PROTOCOL_WRITE_DISABLED")
    return contract_version


def _declared_mismatch(code_for_known_legacy_or_absent: bool, declared: str | None,
                       binding_version: str) -> None:
    """Frozen rejection matrix for a declared contract_version ≠ the binding's."""
    if declared is None or declared == profile.LEGACY_CONTRACT_VERSION:
        if code_for_known_legacy_or_absent:
            _fail("PROTOCOL_UPGRADE_REQUIRED")
    _fail("PROTOCOL_NOT_SUPPORTED")


# ------------------------------------------------------------ write-time gates


def gate_target_action(conn: Any, scope_id: str, target_object_id: str,
                       action_type: str, declared: str | None) -> str:
    """Resolve and gate a targeted action; returns the binding contract_version.

    Contract-A has no targeted business action: every one fails with
    ACTION_NOT_SUPPORTED_FOR_PROTOCOL, or PROTOCOL_NOT_SUPPORTED for a retired
    type or action the registry installed.
    """
    binding = current_binding(conn, scope_id, target_object_id)
    if binding is None:
        _fail("PROTOCOL_BINDING_MISSING")
    registry = _check_registry(conn, scope_id, binding["protocol_id"], binding["contract_version"])
    _check_binding_profile(conn, scope_id, binding)
    if binding["protocol_id"] == "tkos.world":
        WORLD_ACTION_TARGETS = world_models(binding["contract_version"]).ACTION_TARGETS
        if declared != binding["contract_version"]:
            _fail("PROTOCOL_BINDING_CONFLICT")
        target = conn.execute("SELECT object_type FROM gov_objects WHERE scope_id=%s AND object_id=%s",
                              (scope_id, target_object_id)).fetchone()
        if (target is None or target["object_type"] not in WORLD_ACTION_TARGETS.get(action_type, frozenset())
                or action_type not in registry.actions or target["object_type"] not in registry.object_types):
            _fail("ACTION_NOT_SUPPORTED_FOR_PROTOCOL")
        if not registry.can_write:
            _fail("PROTOCOL_WRITE_DISABLED")
        return binding["contract_version"]
    if binding["protocol_id"] == profile.CONTRACT_A_PROTOCOL_ID:
        if declared != binding["contract_version"]:
            _declared_mismatch(True, declared, binding["contract_version"])
        # The target type is read only to name a retired type; when it cannot be
        # resolved the answer stays ACTION_NOT_SUPPORTED_FOR_PROTOCOL, never a
        # leaked NOT_FOUND.
        try:
            target_row = conn.execute(
                "SELECT object_type FROM gov_objects WHERE scope_id=%s AND object_id=%s",
                (scope_id, target_object_id),
            ).fetchone()
        except Exception:
            target_row = None
        target_object_type = str(target_row["object_type"]) if target_row is not None else None
        _refuse_retired(registry, binding["protocol_id"], target_object_type, action_type)
        _fail("ACTION_NOT_SUPPORTED_FOR_PROTOCOL")
    if declared is not None and declared != binding["contract_version"]:
        _declared_mismatch(False, declared, binding["contract_version"])
    if not registry.can_write:
        _fail("PROTOCOL_WRITE_DISABLED")
    if action_type not in registry.actions:
        _fail("ACTION_NOT_SUPPORTED_FOR_PROTOCOL")
    return binding["contract_version"]


def gate_dependency(conn: Any, scope_id: str, object_id: str, expected_contract: str) -> None:
    """Every non-target object pulled into a write must share the write's protocol."""
    binding = current_binding(conn, scope_id, object_id)
    if binding is None:
        _fail("PROTOCOL_BINDING_MISSING")
    _check_registry(conn, scope_id, binding["protocol_id"], binding["contract_version"])
    _check_binding_profile(conn, scope_id, binding)
    if binding["contract_version"] != expected_contract:
        _fail("PROTOCOL_BINDING_CONFLICT")


def resolve_creation(conn: Any, scope_id: str, domain_id: str, object_type: str,
                     declared: str | None, *, for_evidence: bool = False,
                     action_type: str | None = None) -> dict[str, Any]:
    """Resolve the server-side creation registration for a new object.

    Returns the binding fields to persist with the new object. Never trusts a
    client-selected protocol; unregistered scopes/domains fail closed.

    ``action_type`` names the action driving the creation; world checks it
    against its compiled and registered actions.  ``for_evidence`` is the
    legacy EvidenceAsset upload shortcut.
    """
    policy_row = creation_policy(conn, scope_id, domain_id)
    if policy_row is None:
        _fail("PROTOCOL_POLICY_MISSING")
    policy = _policy_content(policy_row)
    refuse_retired(policy.default_contract_version)
    if (policy.default_protocol, policy.default_contract_version) not in SUPPORTED_PROTOCOL_CONTRACTS:
        _fail("PROTOCOL_NOT_SUPPORTED")
    if policy.default_protocol == "tkos.world":
        world = world_models(policy.default_contract_version)
        if for_evidence:
            # world 不收证据上传：artifacts 只是 URL（0.1 契约第 13 节、0.2 契约第 20 节）。
            _fail("PROTOCOL_WRITE_DISABLED")
        if declared != policy.default_contract_version:
            _fail("PROTOCOL_BINDING_CONFLICT")
        registry = _check_registry(conn, scope_id, policy.default_protocol, policy.default_contract_version)
        if not registry.can_write or not registry.can_create:
            _fail("PROTOCOL_WRITE_DISABLED")
        # 0.2、0.3 按票逐类开放，可建类型是编译进来的集合，支持登记只能在这之内收窄。
        if object_type not in world.CREATABLE or object_type not in registry.object_types:
            _fail("ACTION_NOT_SUPPORTED_FOR_PROTOCOL")
        if action_type not in world.ACTION_PARAMS or action_type not in registry.actions:
            _fail("ACTION_NOT_SUPPORTED_FOR_PROTOCOL")
    elif policy.default_protocol == profile.CONTRACT_A_PROTOCOL_ID:
        if for_evidence:
            # EvidenceAsset pre-upload check stays strictly legacy-shaped:
            # metadata-level, accepted only when the Contract-A registry
            # reports evidence_upload=True.  Business creation is rejected.
            pass
        else:
            if declared != policy.default_contract_version:
                _declared_mismatch(True, declared, policy.default_contract_version)
        registry = _check_registry(conn, scope_id, policy.default_protocol,
                                   policy.default_contract_version)
        if for_evidence:
            if not registry.evidence_upload:
                _fail("PROTOCOL_WRITE_DISABLED")
        else:
            _refuse_retired(registry, policy.default_protocol, object_type, None)
            _fail("ACTION_NOT_SUPPORTED_FOR_PROTOCOL")
    else:
        if policy.default_protocol != profile.LEGACY_PROTOCOL_ID:
            _fail("PROTOCOL_NOT_SUPPORTED")
        if declared is not None and declared != policy.default_contract_version:
            _declared_mismatch(False, declared, policy.default_contract_version)
        if not policy.allow_legacy_create:
            _fail("PROTOCOL_WRITE_DISABLED")
        registry = _check_registry(conn, scope_id, policy.default_protocol,
                                   policy.default_contract_version)
        if for_evidence:
            if not registry.evidence_upload:
                _fail("PROTOCOL_WRITE_DISABLED")
        else:
            if not registry.can_create:
                _fail("PROTOCOL_WRITE_DISABLED")
            if object_type not in registry.object_types:
                _fail("ACTION_NOT_SUPPORTED_FOR_PROTOCOL")
    installed = installed_profile(conn, scope_id, policy.default_profile_ref.profile_id,
                                  policy.default_profile_ref.revision)
    if installed is None:
        _fail("METHOD_PROFILE_UNSUPPORTED")
    implied = profile.implied_protocol(installed["schema_version"], installed["content"])
    if implied != (policy.default_protocol, policy.default_contract_version):
        # The policy's default profile must semantically belong to its protocol;
        # a correct hash of the wrong profile kind is rejected here too.
        _fail("METHOD_PROFILE_UNSUPPORTED")
    return {
        "protocol_id": policy.default_protocol,
        "contract_version": policy.default_contract_version,
        "profile_id": installed["profile_id"],
        "profile_revision": installed["revision"],
        "profile_canonical_hash": installed["canonical_hash"],
        "record_origin": policy.record_origin,
    }


def insert_binding(conn: Any, scope_id: str, object_id: str, fields: dict[str, Any],
                   *, registered_by: str, receipt_id: str | None = None,
                   detail: dict[str, Any] | None = None, binding_version: int = 1) -> str:
    """Append a binding: version 1 for a newly created object; a later version only through the control
    plane, where the database gate admits the world 0.2 -> 0.3 rebinding alone (migration 0041)."""
    row = conn.execute(
        """INSERT INTO gov_object_protocol_bindings
           (scope_id, object_id, binding_version, protocol_id, contract_version,
            profile_id, profile_revision, profile_canonical_hash, record_origin,
            run_id, registered_by, receipt_id, detail)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,NULL,%s,%s,%s)
           RETURNING binding_id""",
        (scope_id, object_id, binding_version, fields["protocol_id"], fields["contract_version"],
         fields["profile_id"], fields["profile_revision"], fields["profile_canonical_hash"],
         fields["record_origin"], registered_by, receipt_id, Jsonb(detail or {})),
    ).fetchone()
    return str(row["binding_id"])


def gate_effect_dispatch(conn: Any, scope_id: str, object_id: str, action_type: str) -> None:
    """Re-check, for every object named by the immutable receipt, that the
    current binding is still the supported legacy protocol whose registry still
    lists the receipt's action — evaluated immediately before any external HTTP
    effect is sent.

    Queue payload declarations are never trusted here; a task claimed by a
    stale binary or enqueued with forged fields cannot turn into an effect.
    Withdrawing a single action from the registry stops already-queued
    dispatches of that action just as the global can_write switch does.
    """
    binding = current_binding(conn, scope_id, object_id)
    if binding is None:
        _fail("PROTOCOL_BINDING_MISSING")
    registry = _check_registry(conn, scope_id, binding["protocol_id"], binding["contract_version"])
    _check_binding_profile(conn, scope_id, binding)
    if binding["protocol_id"] != profile.LEGACY_PROTOCOL_ID:
        _fail("ACTION_NOT_SUPPORTED_FOR_PROTOCOL")
    if not registry.can_write:
        _fail("PROTOCOL_WRITE_DISABLED")
    if action_type not in registry.actions:
        _fail("ACTION_NOT_SUPPORTED_FOR_PROTOCOL")


def inherit_binding(conn: Any, scope_id: str, object_id: str, source_object_id: str,
                    *, registered_by: str, receipt_id: str | None = None) -> str:
    """Bind a server-created child object (e.g. Deliverable) to its parent's protocol."""
    source = current_binding(conn, scope_id, source_object_id)
    if source is None:
        _fail("PROTOCOL_BINDING_MISSING")
    return insert_binding(
        conn, scope_id, object_id,
        {key: source[key] for key in ("protocol_id", "contract_version", "profile_id",
                                      "profile_revision", "profile_canonical_hash",
                                      "record_origin")},
        registered_by=registered_by, receipt_id=receipt_id,
        detail={"inherited_from_object_id": source_object_id},
    )


# ------------------------------------------------------------------ read paths

def _binding_interpretation(installed: dict[str, Any] | None,
                            registry_row: dict[str, Any] | None,
                            binding: dict[str, Any]) -> tuple[str, str]:
    """(interpretation_status, note) for a binding under current registrations."""
    profile_ok = (
        installed is not None
        and installed["canonical_hash"] == binding["profile_canonical_hash"]
        and profile.implied_protocol(installed["schema_version"], installed["content"])
            == (binding["protocol_id"], binding["contract_version"])
    )
    read_supported = False
    registry = None
    if registry_row is not None and registry_row["contract_version"] == binding["contract_version"]:
        try:
            registry = _registry_content(registry_row)
        except GovernedError:
            registry = None
        if registry is not None:
            read_supported = (
                registry.can_read
                and binding["contract_version"] in registry.readonly_compat
                and (binding["protocol_id"], binding["contract_version"])
                in SUPPORTED_PROTOCOL_CONTRACTS | READ_ONLY_PROTOCOL_CONTRACTS
            )
    if not profile_ok:
        return "profile_unsupported", "The bound method profile is not installed; interpretation unsupported."
    if not read_supported:
        return "read_unsupported", ("The current support registry does not grant read interpretation "
                                    "for this protocol/contract version; no legacy meaning is attached.")
    if binding["protocol_id"] == "tkos.world" and binding["contract_version"] == "tkos.world/0.3":
        return "world_v0_3", ("World 0.3 draft; 0.2 read in three groups, events interpreted under the contract "
                              "version they were recorded with, lifecycle replayed across an in-place upgrade.")
    if binding["protocol_id"] == "tkos.world" and binding["contract_version"] == "tkos.world/0.2":
        return "world_v0_2", ("World 0.2 draft; objects read in three groups (business objects, identity "
                              "projection, time records) with an append-only event log.")
    if binding["protocol_id"] == "tkos.world" and binding["contract_version"] == "tkos.world/0.1":
        return "world_v0_1", ("World 0.1; business world objects with content blocks, pinned references, "
                              "an append-only event log and lifecycle derived from events.")
    if binding["protocol_id"] == profile.LEGACY_PROTOCOL_ID:
        return "legacy_v0_2", "Legacy v0.2 semantics; dri_assignment fields keep their original MISSION_DRI meaning."
    if binding["protocol_id"] == profile.CONTRACT_A_PROTOCOL_ID:
        return "contract_a_metadata_read_only", (
            "Contract-A registration. A1 exposes metadata/read support only; "
            "no composition, IC handover or delivery interpretation is attached "
            "and legacy DRI fields are not reinterpreted.")
    return "unsupported_protocol", "The registered protocol is not interpreted by this runtime."


def _metadata_dict(binding: dict[str, Any] | None, status: str | None, note: str | None) -> dict[str, Any]:
    if binding is None:
        return {
            "registration_status": "unregistered",
            "interpretation_status": "unsupported_unregistered",
            "protocol_id": None,
            "contract_version": None,
            "method_profile_ref": None,
            "binding_version": None,
            "record_origin": None,
            "note": "No server-side protocol registration exists for this object; "
                    "it is not interpreted as legacy by default.",
        }
    return {
        "registration_status": "registered",
        "interpretation_status": status,
        "protocol_id": binding["protocol_id"],
        "contract_version": binding["contract_version"],
        "method_profile_ref": {
            "profile_id": binding["profile_id"],
            "revision": binding["profile_revision"],
            "canonical_hash": binding["profile_canonical_hash"],
        },
        "binding_version": binding["binding_version"],
        "record_origin": binding["record_origin"],
        "note": note,
    }


def read_metadata(conn: Any, scope_id: str, object_id: str) -> dict[str, Any]:
    """Explicit protocol metadata for authorized reads; absence is marked, not guessed.

    Interpretation is only reported when the current support registry row exists,
    matches the binding's exact contract_version, and grants read support
    (can_read plus readonly_compat membership). Otherwise the metadata states
    the unsupported status explicitly instead of implying legacy meaning.
    """
    binding = current_binding(conn, scope_id, object_id)
    if binding is None:
        return _metadata_dict(None, None, None)
    installed = installed_profile(conn, scope_id, binding["profile_id"], binding["profile_revision"])
    registry_row = current_registry(conn, scope_id, binding["protocol_id"], binding["contract_version"])
    status, note = _binding_interpretation(installed, registry_row, binding)
    return _metadata_dict(binding, status, note)


def list_metadata(conn: Any, scope_id: str, object_ids: list[str]) -> dict[str, dict[str, Any]]:
    """Batched read metadata for list projections (one query per registration table)."""
    result: dict[str, dict[str, Any]] = {}
    ids = [str(oid) for oid in dict.fromkeys(object_ids)]
    if not ids:
        return result
    rows = conn.execute(
        """SELECT DISTINCT ON (object_id) * FROM gov_object_protocol_bindings
           WHERE scope_id=%s AND object_id=ANY(%s::uuid[])
           ORDER BY object_id, binding_version DESC, recorded_at DESC, binding_id DESC""",
        (scope_id, ids),
    ).fetchall()
    bindings = {str(row["object_id"]): db.jsonable(row) for row in rows}
    profiles: dict[tuple[str, str], dict[str, Any] | None] = {}
    registries: dict[str, dict[str, Any] | None] = {}
    for oid in ids:
        binding = bindings.get(oid)
        if binding is None:
            result[oid] = _metadata_dict(None, None, None)
            continue
        pkey = (binding["profile_id"], binding["profile_revision"])
        if pkey not in profiles:
            profiles[pkey] = installed_profile(conn, scope_id, *pkey)
        rkey = (binding["protocol_id"], binding["contract_version"])
        if rkey not in registries:
            registries[rkey] = current_registry(conn, scope_id, *rkey)
        status, note = _binding_interpretation(profiles[pkey], registries[rkey], binding)
        result[oid] = _metadata_dict(binding, status, note)
    return result


def require_read_support(conn: Any, scope_id: str, object_id: str) -> dict[str, Any]:
    """Hard read gate for paths with external side effects (object-store fetches)
    or legacy interpretation: returns metadata only when the binding exists and
    the current registry grants read support; otherwise PROTOCOL_NOT_SUPPORTED.
    """
    metadata = read_metadata(conn, scope_id, object_id)
    if metadata["registration_status"] != "registered" or metadata["interpretation_status"] not in (
            "legacy_v0_2", "contract_a_metadata_read_only"):
        _fail("PROTOCOL_NOT_SUPPORTED",
              "The object's protocol registration does not support read interpretation.")
    return metadata


def require_legacy_read_support(conn: Any, scope_id: str, object_id: str) -> dict[str, Any]:
    """Hard gate for LEGACY BUSINESS INTERPRETATION of derived reads (B10).

    Calls require_read_support first, so a missing binding or withdrawn read
    support keeps its original error; on top of that the current
    interpretation identity must still be exactly legacy_v0_2.  An object that
    became readable Contract-A metadata (e.g. a control-plane rebind after the
    fact) is rejected with PROTOCOL_NOT_SUPPORTED 409 instead of being served
    under legacy meaning.

    This gates only legacy interpretation consumers (delivery reviews, outcome
    assessments, stored snapshot selected items).  It must NOT be applied to
    raw object/revision metadata GETs, immutable receipts, general
    source_reference edges, or evidence originals read as Contract-A metadata.
    Callers keep their existing db.object_row/db.revision_row authorization
    before this helper.
    """
    metadata = require_read_support(conn, scope_id, object_id)
    if metadata["interpretation_status"] != "legacy_v0_2":
        _fail("PROTOCOL_NOT_SUPPORTED",
              "The object's current protocol registration no longer supports legacy interpretation.")
    return metadata


def evidence_protocol_fields(conn: Any, scope_id: str, domain_id: str) -> dict[str, Any]:
    """Pre-upload registration check; runs before any object-store write."""
    return resolve_creation(conn, scope_id, domain_id, "EvidenceAsset", None, for_evidence=True)
