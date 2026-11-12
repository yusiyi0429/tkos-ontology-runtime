"""Offline frozen error-matrix tests for the A1 protocol gates (no database).

A FakeConn replays canned registration rows; the real gate functions in
memory_service_runtime.governed.protocol make every decision, so the frozen
error matrix is exercised end to end without a PostgreSQL server.
"""
from __future__ import annotations

import copy
from pathlib import Path

import pytest
from pydantic import ValidationError

from memory_service_runtime.governed import artifacts, canon, profile, protocol
from memory_service_runtime.governed.errors import GovernedError

SCOPE = "00000000-0000-0000-0000-000000000001"
DOMAIN = "00000000-0000-0000-0000-000000000002"
OID = "00000000-0000-0000-0000-000000000003"

_A_CORE = canon.load_json_strict(artifacts.profile_core_bytes().decode("utf-8"))
A_PROFILE_ID = _A_CORE["profile_id"]
A_PROFILE_REVISION = _A_CORE["revision"]
A_PROFILE_HASH = _A_CORE["canonical_hash"]

LEGACY_PAIR = (profile.LEGACY_PROTOCOL_ID, profile.LEGACY_CONTRACT_VERSION)
A_PAIR = (profile.CONTRACT_A_PROTOCOL_ID, profile.CONTRACT_A_CONTRACT_VERSION)


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows


class FakeConn:
    """Routes the four registration queries of protocol.py to canned rows."""

    def __init__(self, *, bindings=None, profiles=None, registries=None,
                 domain_policies=None, scope_policy=None, object_types=None):
        self.bindings = bindings or {}
        self.object_types = object_types or {}
        self.profiles = profiles or {}
        self.registries = registries or {}
        self.domain_policies = domain_policies or {}
        self.scope_policy = scope_policy

    def execute(self, sql, params=()):
        if "gov_object_protocol_bindings" in sql:
            if "ANY(" in sql:
                return _Result([self.bindings[i] for i in map(str, params[1])
                                if i in self.bindings])
            row = self.bindings.get(str(params[1]))
            return _Result([row] if row else [])
        if "gov_method_profile_revisions" in sql:
            row = self.profiles.get((params[1], params[2]))
            return _Result([row] if row else [])
        if "gov_protocol_support_registry" in sql:
            row = self.registries.get(params[1])
            return _Result([row] if row else [])
        if "gov_protocol_policies" in sql:
            if "domain_id IS NULL" in sql:
                return _Result([self.scope_policy] if self.scope_policy else [])
            row = self.domain_policies.get(str(params[1]))
            return _Result([row] if row else [])
        if sql == "SELECT object_type FROM gov_objects WHERE scope_id=%s AND object_id=%s":
            object_type = self.object_types.get(str(params[1]))
            return _Result([{"object_type": object_type}] if object_type else [])
        raise AssertionError(f"unexpected SQL: {sql}")


def binding_row(protocol_id, contract_version, profile_id, profile_revision,
                profile_hash, record_origin="legacy"):
    return {
        "scope_id": SCOPE, "object_id": OID, "binding_version": 1,
        "protocol_id": protocol_id, "contract_version": contract_version,
        "profile_id": profile_id, "profile_revision": profile_revision,
        "profile_canonical_hash": profile_hash, "record_origin": record_origin,
    }


def legacy_binding():
    return binding_row(*LEGACY_PAIR, profile.LEGACY_PROFILE_ID,
                       profile.LEGACY_PROFILE_REVISION,
                       profile.LEGACY_PROFILE_CANONICAL_HASH)


def contract_a_binding():
    return binding_row(*A_PAIR, A_PROFILE_ID, A_PROFILE_REVISION, A_PROFILE_HASH,
                       record_origin="synthetic")


def profile_row(schema_version, content, canonical_hash, profile_id, revision):
    return {"schema_version": schema_version, "content": content,
            "canonical_hash": canonical_hash, "profile_id": profile_id,
            "revision": revision}


def legacy_profile_row():
    return profile_row(profile.LEGACY_PROFILE_SCHEMA_VERSION,
                       profile.LEGACY_PROFILE_CONTENT,
                       profile.LEGACY_PROFILE_CANONICAL_HASH,
                       profile.LEGACY_PROFILE_ID, profile.LEGACY_PROFILE_REVISION)


def contract_a_profile_row():
    return profile_row(profile.PROFILE_CORE_SCHEMA_VERSION, _A_CORE,
                       A_PROFILE_HASH, A_PROFILE_ID, A_PROFILE_REVISION)


def registry_row(contract_version, **overrides):
    content = copy.deepcopy(profile.LEGACY_REGISTRY_CONTENT)
    content.update(overrides)
    return {"contract_version": contract_version, "content": content}


def policy_row(**overrides):
    content = copy.deepcopy(profile.LEGACY_SCOPE_POLICY_CONTENT)
    content.update(overrides)
    return {"content": content}


def contract_a_policy_row():
    return {"content": profile.contract_a_policy_content(A_PROFILE_ID, A_PROFILE_REVISION)}


def legacy_env(**kwargs):
    """A fully registered legacy scope: binding + profile + registry."""
    env = {"bindings": {OID: legacy_binding()},
           "profiles": {(profile.LEGACY_PROFILE_ID, profile.LEGACY_PROFILE_REVISION):
                        legacy_profile_row()},
           "registries": {profile.LEGACY_PROTOCOL_ID:
                          registry_row(profile.LEGACY_CONTRACT_VERSION)}}
    env.update(kwargs)
    return FakeConn(**env)


def contract_a_env(**kwargs):
    env = {"bindings": {OID: contract_a_binding()},
           "profiles": {(A_PROFILE_ID, A_PROFILE_REVISION): contract_a_profile_row()},
           "registries": {profile.CONTRACT_A_PROTOCOL_ID:
                          {"contract_version": profile.CONTRACT_A_CONTRACT_VERSION,
                           "content": copy.deepcopy(profile.CONTRACT_A_REGISTRY_CONTENT)}}}
    env.update(kwargs)
    return FakeConn(**env)


def expect(code, fn, *args):
    with pytest.raises(GovernedError) as info:
        fn(*args)
    assert info.value.code == code
    assert info.value.status == 409
    return info.value


# ------------------------------------------------------------ frozen matrix


def test_all_protocol_error_codes_are_409():
    from memory_service_runtime.governed import errors
    for code in ("PROTOCOL_UPGRADE_REQUIRED", "PROTOCOL_NOT_SUPPORTED",
                 "METHOD_PROFILE_UNSUPPORTED", "ACTION_NOT_SUPPORTED_FOR_PROTOCOL",
                 "PROFILE_CONTENT_CONFLICT", "PROTOCOL_POLICY_MISSING",
                 "PROTOCOL_BINDING_MISSING", "PROTOCOL_BINDING_CONFLICT",
                 "PROTOCOL_WRITE_DISABLED"):
        assert errors._STATUS[code] == 409


def test_target_action_binding_missing():
    conn = FakeConn()
    expect("PROTOCOL_BINDING_MISSING",
           protocol.gate_target_action, conn, SCOPE, OID, "propose_revision", None)


def test_target_action_unknown_pair_rejected_even_if_registry_claims_writable():
    binding = binding_row("tkos.unknown", "tkos.unknown/9.9",
                          profile.LEGACY_PROFILE_ID, profile.LEGACY_PROFILE_REVISION,
                          profile.LEGACY_PROFILE_CANONICAL_HASH)
    conn = FakeConn(bindings={OID: binding},
                    profiles={(profile.LEGACY_PROFILE_ID, profile.LEGACY_PROFILE_REVISION):
                              legacy_profile_row()},
                    registries={"tkos.unknown": registry_row("tkos.unknown/9.9")})
    expect("PROTOCOL_NOT_SUPPORTED",
           protocol.gate_target_action, conn, SCOPE, OID, "propose_revision", None)


def test_target_action_registry_version_mismatch():
    conn = legacy_env(registries={profile.LEGACY_PROTOCOL_ID: registry_row("tkos.governed/v9.9")})
    expect("PROTOCOL_NOT_SUPPORTED",
           protocol.gate_target_action, conn, SCOPE, OID, "propose_revision", None)


def test_target_action_contract_a_declared_matrix():
    conn = contract_a_env()
    expect("PROTOCOL_UPGRADE_REQUIRED",
           protocol.gate_target_action, conn, SCOPE, OID, "propose_revision", None)
    expect("PROTOCOL_UPGRADE_REQUIRED",
           protocol.gate_target_action, conn, SCOPE, OID, "propose_revision",
           profile.LEGACY_CONTRACT_VERSION)
    expect("ACTION_NOT_SUPPORTED_FOR_PROTOCOL",
           protocol.gate_target_action, conn, SCOPE, OID, "propose_revision",
           profile.CONTRACT_A_CONTRACT_VERSION)
    expect("PROTOCOL_NOT_SUPPORTED",
           protocol.gate_target_action, conn, SCOPE, OID, "propose_revision", "tkos.other/9")


def test_target_action_legacy_declared_unknown_version():
    conn = legacy_env()
    expect("PROTOCOL_NOT_SUPPORTED",
           protocol.gate_target_action, conn, SCOPE, OID, "propose_revision", "tkos.other/9")


def test_target_action_legacy_write_disabled_and_action_withdrawn():
    conn = legacy_env(registries={profile.LEGACY_PROTOCOL_ID:
                                  registry_row(profile.LEGACY_CONTRACT_VERSION,
                                               can_write=False)})
    expect("PROTOCOL_WRITE_DISABLED",
           protocol.gate_target_action, conn, SCOPE, OID, "propose_revision", None)
    conn = legacy_env(registries={profile.LEGACY_PROTOCOL_ID:
                                  registry_row(profile.LEGACY_CONTRACT_VERSION,
                                               actions=["create_object"])})
    expect("ACTION_NOT_SUPPORTED_FOR_PROTOCOL",
           protocol.gate_target_action, conn, SCOPE, OID, "propose_revision", None)


def test_target_action_legacy_happy_path():
    conn = legacy_env()
    assert protocol.gate_target_action(conn, SCOPE, OID, "propose_revision", None) == (
        profile.LEGACY_CONTRACT_VERSION)
    assert protocol.gate_target_action(conn, SCOPE, OID, "propose_revision",
                                       profile.LEGACY_CONTRACT_VERSION) == (
        profile.LEGACY_CONTRACT_VERSION)


def test_target_action_profile_hash_mismatch_and_wrong_kind():
    conn = legacy_env(profiles={(profile.LEGACY_PROFILE_ID, profile.LEGACY_PROFILE_REVISION):
                                profile_row(profile.LEGACY_PROFILE_SCHEMA_VERSION,
                                            profile.LEGACY_PROFILE_CONTENT, "0" * 64,
                                            profile.LEGACY_PROFILE_ID,
                                            profile.LEGACY_PROFILE_REVISION)})
    expect("METHOD_PROFILE_UNSUPPORTED",
           protocol.gate_target_action, conn, SCOPE, OID, "propose_revision", None)
    # A correct hash of the WRONG profile kind: legacy binding naming the
    # Contract-A core must never validate as a legacy binding.
    wrong_kind = legacy_binding()
    wrong_kind["profile_id"] = A_PROFILE_ID
    wrong_kind["profile_revision"] = A_PROFILE_REVISION
    wrong_kind["profile_canonical_hash"] = A_PROFILE_HASH
    conn = FakeConn(bindings={OID: wrong_kind},
                    profiles={(A_PROFILE_ID, A_PROFILE_REVISION): contract_a_profile_row()},
                    registries={profile.LEGACY_PROTOCOL_ID:
                                registry_row(profile.LEGACY_CONTRACT_VERSION)})
    expect("METHOD_PROFILE_UNSUPPORTED",
           protocol.gate_target_action, conn, SCOPE, OID, "propose_revision", None)


def test_gate_dependency_matrix():
    expect("PROTOCOL_BINDING_MISSING",
           protocol.gate_dependency, FakeConn(), SCOPE, OID, profile.LEGACY_CONTRACT_VERSION)
    conn = legacy_env()
    expect("PROTOCOL_BINDING_CONFLICT",
           protocol.gate_dependency, conn, SCOPE, OID, profile.CONTRACT_A_CONTRACT_VERSION)
    protocol.gate_dependency(conn, SCOPE, OID, profile.LEGACY_CONTRACT_VERSION)
    # Cross-protocol dependency (target legacy, dependency contract-A) conflicts.
    expect("PROTOCOL_BINDING_CONFLICT",
           protocol.gate_dependency, contract_a_env(), SCOPE, OID,
           profile.LEGACY_CONTRACT_VERSION)


def test_resolve_creation_matrix():
    expect("PROTOCOL_POLICY_MISSING",
           protocol.resolve_creation, FakeConn(), SCOPE, DOMAIN, "WorkItem", None)

    bad_policy = policy_row(default_protocol="tkos.unknown",
                            default_contract_version="tkos.unknown/9.9")
    expect("PROTOCOL_NOT_SUPPORTED",
           protocol.resolve_creation, FakeConn(scope_policy=bad_policy),
           SCOPE, DOMAIN, "WorkItem", None)

    a_env = FakeConn(scope_policy=contract_a_policy_row(),
                     profiles={(A_PROFILE_ID, A_PROFILE_REVISION): contract_a_profile_row()},
                     registries={profile.CONTRACT_A_PROTOCOL_ID:
                                 {"contract_version": profile.CONTRACT_A_CONTRACT_VERSION,
                                  "content": copy.deepcopy(profile.CONTRACT_A_REGISTRY_CONTENT)}})
    expect("PROTOCOL_UPGRADE_REQUIRED",
           protocol.resolve_creation, a_env, SCOPE, DOMAIN, "WorkItem", None)
    expect("PROTOCOL_UPGRADE_REQUIRED",
           protocol.resolve_creation, a_env, SCOPE, DOMAIN, "WorkItem",
           profile.LEGACY_CONTRACT_VERSION)
    expect("ACTION_NOT_SUPPORTED_FOR_PROTOCOL",
           protocol.resolve_creation, a_env, SCOPE, DOMAIN, "WorkItem",
           profile.CONTRACT_A_CONTRACT_VERSION)

    legacy_base = dict(scope_policy=policy_row(),
                       profiles={(profile.LEGACY_PROFILE_ID, profile.LEGACY_PROFILE_REVISION):
                                 legacy_profile_row()},
                       registries={profile.LEGACY_PROTOCOL_ID:
                                   registry_row(profile.LEGACY_CONTRACT_VERSION)})
    expect("PROTOCOL_WRITE_DISABLED", protocol.resolve_creation,
           FakeConn(**{**legacy_base, "scope_policy": policy_row(allow_legacy_create=False)}),
           SCOPE, DOMAIN, "WorkItem", None)
    expect("PROTOCOL_WRITE_DISABLED", protocol.resolve_creation,
           FakeConn(**{**legacy_base, "registries": {profile.LEGACY_PROTOCOL_ID:
                       registry_row(profile.LEGACY_CONTRACT_VERSION, can_create=False)}}),
           SCOPE, DOMAIN, "WorkItem", None)
    expect("ACTION_NOT_SUPPORTED_FOR_PROTOCOL", protocol.resolve_creation,
           FakeConn(**legacy_base), SCOPE, DOMAIN, "CompanyComposer", None)
    expect("METHOD_PROFILE_UNSUPPORTED", protocol.resolve_creation,
           FakeConn(**{**legacy_base, "profiles": {}}), SCOPE, DOMAIN, "WorkItem", None)
    # Policy naming a profile that does not semantically belong to its protocol.
    mismatched = policy_row(default_profile_ref={"profile_id": A_PROFILE_ID,
                                                 "revision": A_PROFILE_REVISION})
    expect("METHOD_PROFILE_UNSUPPORTED", protocol.resolve_creation,
           FakeConn(**{**legacy_base, "scope_policy": mismatched,
                       "profiles": {(A_PROFILE_ID, A_PROFILE_REVISION):
                                    contract_a_profile_row()}}),
           SCOPE, DOMAIN, "WorkItem", None)

    fields = protocol.resolve_creation(FakeConn(**legacy_base), SCOPE, DOMAIN, "WorkItem", None)
    assert fields["protocol_id"] == profile.LEGACY_PROTOCOL_ID
    assert fields["contract_version"] == profile.LEGACY_CONTRACT_VERSION
    assert fields["profile_canonical_hash"] == profile.LEGACY_PROFILE_CANONICAL_HASH


def _writable_contract_a_registry():
    content = copy.deepcopy(profile.CONTRACT_A_REGISTRY_CONTENT)
    content.update(can_create=True, can_write=True,
                   actions=["create_object", "propose_revision", "accept_commitment", "activate_commitment",
                            "accept_work_item", "submit_deliverable", "review_deliverable"],
                   object_types=["ExecutionCommitment", "ExecutionPlan", "WorkItem", "Deliverable"])
    return {profile.CONTRACT_A_PROTOCOL_ID: {"contract_version": profile.CONTRACT_A_CONTRACT_VERSION,
                                             "content": content}}


def _says_retired_use_world(error, object_type):
    body = error.body()["error"]
    assert body["code"] == "PROTOCOL_NOT_SUPPORTED"
    assert object_type in body["message"] and "retired" in body["message"]
    assert "contract_version tkos.world/0.3" in body["message"]


@pytest.mark.parametrize("object_type", ["ExecutionCommitment", "WorkItem"])
def test_a3_create_on_contract_a_is_retired_where_the_registry_lists_it(object_type):
    conn = FakeConn(scope_policy=contract_a_policy_row(),
                    profiles={(A_PROFILE_ID, A_PROFILE_REVISION): contract_a_profile_row()},
                    registries=_writable_contract_a_registry())
    error = expect("PROTOCOL_NOT_SUPPORTED", protocol.resolve_creation, conn, SCOPE, DOMAIN, object_type,
                   profile.CONTRACT_A_CONTRACT_VERSION)
    _says_retired_use_world(error, object_type)


@pytest.mark.parametrize("object_type", ["ExecutionCommitment", "ExecutionPlan", "WorkItem", "Deliverable"])
@pytest.mark.parametrize("action_type", ["propose_revision", "accept_commitment", "activate_commitment",
                                         "accept_work_item", "submit_deliverable", "review_deliverable"])
def test_a3_actions_on_contract_a_targets_are_retired(object_type, action_type):
    conn = contract_a_env(registries=_writable_contract_a_registry(), object_types={OID: object_type})
    error = expect("PROTOCOL_NOT_SUPPORTED", protocol.gate_target_action, conn, SCOPE, OID, action_type,
                   profile.CONTRACT_A_CONTRACT_VERSION)
    _says_retired_use_world(error, object_type)


def test_a3_outcome_assessment_on_a2_reference_is_retired_where_the_registry_lists_it():
    registries = _writable_contract_a_registry()
    content = registries[profile.CONTRACT_A_PROTOCOL_ID]["content"]
    content["actions"].append("record_outcome_assessment")
    content["object_types"].append("CompanyReference")
    conn = contract_a_env(registries=registries, object_types={OID: "CompanyReference"})
    error = expect("PROTOCOL_NOT_SUPPORTED", protocol.gate_target_action, conn, SCOPE, OID,
                   "record_outcome_assessment", profile.CONTRACT_A_CONTRACT_VERSION)
    _says_retired_use_world(error, "CompanyReference")


@pytest.mark.parametrize(("object_type", "action_type"), [
    ("WorkItem", "accept_work_item"), ("ExecutionCommitment", "accept_commitment"),
    ("CompanyReference", "record_outcome_assessment")])
def test_contract_a_registries_that_never_had_a3_answer_as_before(object_type, action_type):
    conn = contract_a_env(object_types={OID: object_type})
    expect("ACTION_NOT_SUPPORTED_FOR_PROTOCOL", protocol.gate_target_action, conn, SCOPE, OID, action_type,
           profile.CONTRACT_A_CONTRACT_VERSION)


def test_a3_retirement_leaves_legacy_targets_of_the_same_types_alone():
    for object_type in ("ExecutionCommitment", "WorkItem"):
        conn = legacy_env(object_types={OID: object_type})
        assert protocol.gate_target_action(conn, SCOPE, OID, "propose_revision", None) == (
            profile.LEGACY_CONTRACT_VERSION)


def test_resolve_creation_domain_policy_overrides_scope_default():
    domain_env = FakeConn(
        domain_policies={DOMAIN: policy_row()},
        scope_policy=policy_row(allow_legacy_create=False),
        profiles={(profile.LEGACY_PROFILE_ID, profile.LEGACY_PROFILE_REVISION):
                  legacy_profile_row()},
        registries={profile.LEGACY_PROTOCOL_ID: registry_row(profile.LEGACY_CONTRACT_VERSION)})
    fields = protocol.resolve_creation(domain_env, SCOPE, DOMAIN, "WorkItem", None)
    assert fields["protocol_id"] == profile.LEGACY_PROTOCOL_ID


def test_resolve_creation_evidence_upload_path():
    a_env = FakeConn(scope_policy=contract_a_policy_row(),
                     profiles={(A_PROFILE_ID, A_PROFILE_REVISION): contract_a_profile_row()},
                     registries={profile.CONTRACT_A_PROTOCOL_ID:
                                 {"contract_version": profile.CONTRACT_A_CONTRACT_VERSION,
                                  "content": copy.deepcopy(profile.CONTRACT_A_REGISTRY_CONTENT)}})
    # Evidence upload is a metadata-level operation and is allowed for a
    # registered Contract-A scope even though business creation is not.
    fields = protocol.evidence_protocol_fields(a_env, SCOPE, DOMAIN)
    assert fields["protocol_id"] == profile.CONTRACT_A_PROTOCOL_ID
    disabled = copy.deepcopy(profile.LEGACY_REGISTRY_CONTENT)
    disabled["evidence_upload"] = False
    legacy_env_disabled = FakeConn(
        scope_policy=policy_row(),
        profiles={(profile.LEGACY_PROFILE_ID, profile.LEGACY_PROFILE_REVISION):
                  legacy_profile_row()},
        registries={profile.LEGACY_PROTOCOL_ID:
                    {"contract_version": profile.LEGACY_CONTRACT_VERSION,
                     "content": disabled}})
    expect("PROTOCOL_WRITE_DISABLED",
           protocol.evidence_protocol_fields, legacy_env_disabled, SCOPE, DOMAIN)


def test_gate_effect_dispatch_matrix():
    protocol.gate_effect_dispatch(legacy_env(), SCOPE, OID, "propose_revision")
    expect("PROTOCOL_BINDING_MISSING",
           protocol.gate_effect_dispatch, FakeConn(), SCOPE, OID, "propose_revision")
    # B04: withdrawing a single action stops already-queued dispatches.
    conn = legacy_env(registries={profile.LEGACY_PROTOCOL_ID:
                                  registry_row(profile.LEGACY_CONTRACT_VERSION,
                                               actions=["create_object"])})
    expect("ACTION_NOT_SUPPORTED_FOR_PROTOCOL",
           protocol.gate_effect_dispatch, conn, SCOPE, OID, "propose_revision")
    # Kill switch: can_write=false blocks every queued dispatch.
    conn = legacy_env(registries={profile.LEGACY_PROTOCOL_ID:
                                  registry_row(profile.LEGACY_CONTRACT_VERSION,
                                               can_write=False)})
    expect("PROTOCOL_WRITE_DISABLED",
           protocol.gate_effect_dispatch, conn, SCOPE, OID, "propose_revision")
    expect("ACTION_NOT_SUPPORTED_FOR_PROTOCOL",
           protocol.gate_effect_dispatch, contract_a_env(), SCOPE, OID, "propose_revision")


def test_read_support_matrix():
    conn = FakeConn()
    metadata = protocol.read_metadata(conn, SCOPE, OID)
    assert metadata["registration_status"] == "unregistered"
    assert metadata["interpretation_status"] == "unsupported_unregistered"
    assert metadata["protocol_id"] is None
    expect("PROTOCOL_NOT_SUPPORTED", protocol.require_read_support, conn, SCOPE, OID)

    metadata = protocol.require_read_support(legacy_env(), SCOPE, OID)
    assert metadata["interpretation_status"] == "legacy_v0_2"
    assert metadata["protocol_id"] == profile.LEGACY_PROTOCOL_ID

    metadata = protocol.require_read_support(contract_a_env(), SCOPE, OID)
    assert metadata["interpretation_status"] == "contract_a_metadata_read_only"

    # Profile missing: explicitly unsupported, never silently legacy.
    conn = legacy_env(profiles={})
    metadata = protocol.read_metadata(conn, SCOPE, OID)
    assert metadata["interpretation_status"] == "profile_unsupported"
    expect("PROTOCOL_NOT_SUPPORTED", protocol.require_read_support, conn, SCOPE, OID)

    # Registry revokes read support.
    conn = legacy_env(registries={profile.LEGACY_PROTOCOL_ID:
                                  registry_row(profile.LEGACY_CONTRACT_VERSION,
                                               can_read=False)})
    metadata = protocol.read_metadata(conn, SCOPE, OID)
    assert metadata["interpretation_status"] == "read_unsupported"
    expect("PROTOCOL_NOT_SUPPORTED", protocol.require_read_support, conn, SCOPE, OID)

    # Registry row naming a different contract version is not read support.
    conn = legacy_env(registries={profile.LEGACY_PROTOCOL_ID:
                                  registry_row("tkos.governed/v9.9")})
    expect("PROTOCOL_NOT_SUPPORTED", protocol.require_read_support, conn, SCOPE, OID)


def test_list_metadata_marks_unregistered_objects():
    conn = legacy_env()
    result = protocol.list_metadata(conn, SCOPE, [OID, "00000000-0000-0000-0000-000000000099"])
    assert result[OID]["interpretation_status"] == "legacy_v0_2"
    assert result["00000000-0000-0000-0000-000000000099"]["registration_status"] == "unregistered"


# ------------------------------------------------------- B10 legacy gate


def test_require_legacy_read_support_matrix():
    # Legacy-registered object passes and returns the metadata.
    metadata = protocol.require_legacy_read_support(legacy_env(), SCOPE, OID)
    assert metadata["interpretation_status"] == "legacy_v0_2"

    # Readable Contract-A metadata is NOT legacy interpretation (B10 core).
    expect("PROTOCOL_NOT_SUPPORTED",
           protocol.require_legacy_read_support, contract_a_env(), SCOPE, OID)

    # Missing binding / withdrawn read support / unsupported profile keep
    # their original hard-gate error.
    expect("PROTOCOL_NOT_SUPPORTED",
           protocol.require_legacy_read_support, FakeConn(), SCOPE, OID)
    conn = legacy_env(registries={profile.LEGACY_PROTOCOL_ID:
                                  registry_row(profile.LEGACY_CONTRACT_VERSION,
                                               can_read=False)})
    expect("PROTOCOL_NOT_SUPPORTED",
           protocol.require_legacy_read_support, conn, SCOPE, OID)
    conn = legacy_env(profiles={})
    expect("PROTOCOL_NOT_SUPPORTED",
           protocol.require_legacy_read_support, conn, SCOPE, OID)


def _a3_shaped_commands():
    ref = {"object_id": OID, "revision_id": OID, "payload_hash": "0" * 64}
    envelope = {"expected_versions": [], "idempotency_key": "a3-retired-http-boundary-0001",
                "reason": "retired A3 command", "contract_version": profile.CONTRACT_A_CONTRACT_VERSION}
    target = {"object_id": OID, "revision_id": OID, "expected_version": 1}
    return [
        {**envelope, "action_type": "create_object", "target": None,
         "params": {"object_type": "ExecutionPlan", "domain_id": DOMAIN,
                    "payload": {"title": "plan", "work_item_ref": ref, "execution_commitment_ref": ref,
                                "steps": [{"step_id": "s1", "description": "step"}]}}},
        {**envelope, "action_type": "accept_work_item", "target": target,
         "params": {"execution_authority_id": OID, "execution_epoch": 1}},
    ]


def test_retired_a3_commands_over_http_401_without_bearer_then_422_before_any_lookup():
    from fastapi.testclient import TestClient
    from memory_service_app.main import app

    client = TestClient(app)
    for body in _a3_shaped_commands():
        response = client.post("/v1/actions", json=body)
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "UNAUTHENTICATED"
        response = client.post("/v1/actions", json=body, headers={"Authorization": "Bearer synthetic-a3-retired"})
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "INVALID_REQUEST"


# ------------------------------------------------- A2 company composition retired (#245)

A2_TYPES = ("CompanyReference", "CapacityObservation", "FormationRound", "DomainSubmission",
            "CompanyComposition", "Mission", "DomainCommitment")
DOCS = Path(__file__).resolve().parents[2] / "docs"


def _installed_registry(name):
    """A Contract-A registry as installed before the retirement (docs/runtime-a2-registry.json, or the A3 one that
    carries the A2 types too)."""
    content = canon.load_json_strict((DOCS / name).read_text(encoding="utf-8"))
    return {profile.CONTRACT_A_PROTOCOL_ID: {"contract_version": profile.CONTRACT_A_CONTRACT_VERSION,
                                             "content": content}}


def _says_a2_retired_use_world(error, object_type):
    body = error.body()["error"]
    assert body["code"] == "PROTOCOL_NOT_SUPPORTED"
    assert body["message"].startswith(f"{object_type} under tkos.contract-a/0.1 (A2 company composition) is retired")
    assert "contract_version tkos.world/0.3" in body["message"]


@pytest.mark.parametrize("registry", ["runtime-a2-registry.json", "runtime-a3-registry.json"])
@pytest.mark.parametrize("object_type", A2_TYPES)
@pytest.mark.parametrize("action_type", ["propose_revision", "accept_commitment", "confirm_decision"])
def test_writes_on_a2_objects_are_retired_where_the_registry_installed_a2(registry, object_type, action_type):
    conn = contract_a_env(registries=_installed_registry(registry), object_types={OID: object_type})
    error = expect("PROTOCOL_NOT_SUPPORTED", protocol.gate_target_action, conn, SCOPE, OID, action_type,
                   profile.CONTRACT_A_CONTRACT_VERSION)
    _says_a2_retired_use_world(error, object_type)


@pytest.mark.parametrize("object_type", A2_TYPES)
def test_creating_an_a2_object_is_retired_where_the_registry_installed_a2(object_type):
    conn = FakeConn(scope_policy=contract_a_policy_row(),
                    profiles={(A_PROFILE_ID, A_PROFILE_REVISION): contract_a_profile_row()},
                    registries=_installed_registry("runtime-a2-registry.json"))
    error = expect("PROTOCOL_NOT_SUPPORTED", lambda: protocol.resolve_creation(
        conn, SCOPE, DOMAIN, object_type, profile.CONTRACT_A_CONTRACT_VERSION, action_type="create_object"))
    _says_a2_retired_use_world(error, object_type)


@pytest.mark.parametrize("object_type", A2_TYPES)
def test_contract_a_registries_that_never_had_a2_answer_as_before(object_type):
    conn = contract_a_env(object_types={OID: object_type})
    for action_type in ("propose_revision", "accept_commitment"):
        expect("ACTION_NOT_SUPPORTED_FOR_PROTOCOL", protocol.gate_target_action, conn, SCOPE, OID, action_type,
               profile.CONTRACT_A_CONTRACT_VERSION)
    expect("PROTOCOL_UPGRADE_REQUIRED", protocol.gate_target_action, conn, SCOPE, OID, "propose_revision", None)


def test_a_registry_with_a2_and_a3_names_each_family_in_its_own_refusal():
    conn = contract_a_env(registries=_installed_registry("runtime-a3-registry.json"),
                          object_types={OID: "CompanyReference"})
    error = expect("PROTOCOL_NOT_SUPPORTED", protocol.gate_target_action, conn, SCOPE, OID,
                   "record_outcome_assessment", profile.CONTRACT_A_CONTRACT_VERSION)
    assert error.message.startswith("record_outcome_assessment on CompanyReference under tkos.contract-a/0.1 "
                                    "(A3 execution handover) is retired")
    error = expect("PROTOCOL_NOT_SUPPORTED", protocol.gate_target_action, conn, SCOPE, OID, "propose_revision",
                   profile.CONTRACT_A_CONTRACT_VERSION)
    _says_a2_retired_use_world(error, "CompanyReference")


@pytest.mark.parametrize("object_type", A2_TYPES)
def test_an_a2_object_reads_as_plain_contract_a_metadata(object_type):
    conn = contract_a_env(registries=_installed_registry("runtime-a2-registry.json"),
                          object_types={OID: object_type})
    metadata = protocol.require_read_support(conn, SCOPE, OID)
    assert metadata["interpretation_status"] == "contract_a_metadata_read_only"
    assert metadata["protocol_id"] == profile.CONTRACT_A_PROTOCOL_ID


def _a2_shaped_commands():
    envelope = {"expected_versions": [], "idempotency_key": "a2-retired-http-boundary-0001",
                "reason": "retired A2 command", "contract_version": profile.CONTRACT_A_CONTRACT_VERSION}
    target = {"object_id": OID, "revision_id": OID, "expected_version": 1}
    reference = {"title": "公司 Reference", "statement": "本期要什么", "period_id": DOMAIN}
    return [
        {**envelope, "action_type": "create_object", "target": None,
         "params": {"object_type": "CompanyReference", "domain_id": DOMAIN, "payload": reference}},
        {**envelope, "action_type": "propose_revision", "target": target, "params": {"payload": reference}},
        {**envelope, "action_type": "open_formation_round", "target": None,
         "params": {"company_id": DOMAIN, "period_id": DOMAIN}},
        {**envelope, "action_type": "activate_company_composition", "target": target, "params": {}},
    ]


def test_retired_a2_commands_over_http_401_without_bearer_then_422_before_any_lookup():
    from fastapi.testclient import TestClient
    from memory_service_app.main import app

    client = TestClient(app)
    for body in _a2_shaped_commands():
        for path in ("/v1/actions", "/v1/actions/prepare"):
            response = client.post(path, json=body)
            assert response.status_code == 401
            assert response.json()["error"]["code"] == "UNAUTHENTICATED"
            response = client.post(path, json=body, headers={"Authorization": "Bearer synthetic-a2-retired"})
            assert response.status_code == 422
            assert response.json()["error"]["code"] == "INVALID_REQUEST"



EVIDENCE = "00000000-0000-0000-0000-0000000000e1"


def _evidence_receipt(action_type="upload_evidence"):
    return {"receipt_id": "00000000-0000-0000-0000-0000000000f1", "action_type": action_type,
            "principal_id": "00000000-0000-0000-0000-000000000009", "status": "succeeded",
            "result": {"domain_id": DOMAIN, "object_id": EVIDENCE, "referenced_object_ids": [EVIDENCE]},
            "object_versions": [{"object_id": EVIDENCE, "object_version": 1}], "target_object_id": EVIDENCE}


def _judge_receipt(monkeypatch, receipt, *, protocol_id, object_readable=True, read_supported=True):
    from types import SimpleNamespace
    from memory_service_runtime.governed import db, readers

    calls = []

    def object_row(conn, ctx, object_id):
        if not object_readable:
            raise GovernedError("NOT_FOUND", "The requested record is unavailable.", status=404)
        return {"object_id": object_id}

    def require_read_support(conn, scope_id, object_id):
        if not read_supported:
            raise GovernedError("PROTOCOL_NOT_SUPPORTED", "read support withdrawn", status=409)

    monkeypatch.setattr(db, "object_row", object_row)
    monkeypatch.setattr(db, "authorize_domain", lambda conn, ctx, domain_id, *args, **kwargs: calls.append(domain_id))
    monkeypatch.setattr(protocol, "current_binding", lambda conn, scope_id, object_id: {"protocol_id": protocol_id})
    monkeypatch.setattr(protocol, "require_read_support", require_read_support)
    ctx = SimpleNamespace(scope_id=SCOPE, principal_id="00000000-0000-0000-0000-000000000009", assignments=[{}])
    try:
        readers.authorize_receipt(None, ctx, receipt)
    except GovernedError as exc:
        return (exc.code, exc.status, exc.message), calls
    return "ok", calls


@pytest.mark.parametrize("withheld", ["object", "read_support"])
def test_a_contract_a_evidence_receipt_is_still_judged_per_referenced_object(monkeypatch, withheld):
    """Contract-A 上的证据上传回执不属于 A2；A2 退役前它由 A2 读侧逐个引用对象判权（读不到、或登记撤了读支持，都是
    404 Receipt was not found），退役后照旧。"""
    answer, _ = _judge_receipt(monkeypatch, _evidence_receipt(), protocol_id=profile.CONTRACT_A_PROTOCOL_ID,
                               object_readable=withheld != "object", read_supported=withheld != "read_support")
    assert answer == ("NOT_FOUND", 404, "Receipt was not found")


def test_a_readable_contract_a_evidence_receipt_is_served_and_a_legacy_one_still_checks_its_domain(monkeypatch):
    assert _judge_receipt(monkeypatch, _evidence_receipt(), protocol_id=profile.CONTRACT_A_PROTOCOL_ID) == ("ok", [])
    assert _judge_receipt(monkeypatch, _evidence_receipt(), protocol_id=profile.LEGACY_PROTOCOL_ID) == ("ok", [DOMAIN])
    answer, _ = _judge_receipt(monkeypatch, _evidence_receipt(), protocol_id=profile.LEGACY_PROTOCOL_ID,
                               read_supported=False)
    assert answer == "ok"


def test_a_receipt_of_a_retired_a2_composition_action_is_no_longer_served(monkeypatch):
    answer, _ = _judge_receipt(monkeypatch, _evidence_receipt("confirm_company_composition"),
                               protocol_id=profile.CONTRACT_A_PROTOCOL_ID)
    assert answer == ("NOT_FOUND", 404, "Receipt was not found")


# ------------------------------------------------- Method 0.1–0.5 retired (#245)

METHOD_VERSIONS = ("tkos.method/0.1", "tkos.method/0.2", "tkos.method/0.3", "tkos.method/0.4", "tkos.method/0.5")
METHOD_PROFILES = {"tkos.method/0.1": "method-profile.json", "tkos.method/0.2": "method-profile-0.2.json",
                   "tkos.method/0.3": "method-profile-0.3.json", "tkos.method/0.4": "method-profile-0.4.json",
                   "tkos.method/0.5": "method-profile-0.5.json"}
CONTRACTS = Path(__file__).resolve().parents[2] / "docs/contracts"


def _says_method_retired_use_world(message, version):
    assert f"{version} is retired" in message and "contract_version tkos.world/0.3" in message


def _method_env(version, **kwargs):
    """A scope registered for one Method version before the retirement: binding, profile and a registry that
    still claims read, create and write."""
    core = canon.load_json_strict((CONTRACTS / METHOD_PROFILES[version]).read_text(encoding="utf-8"))
    content = copy.deepcopy(profile.LEGACY_REGISTRY_CONTENT)
    content.update(readonly_compat=[version], actions=["create_object", "propose_revision"],
                   object_types=["Strategy", "EvidenceAsset"])
    env = {"bindings": {OID: binding_row("tkos.method", version, core["profile_id"], core["revision"],
                                         core["canonical_hash"], record_origin="synthetic")},
           "profiles": {(core["profile_id"], core["revision"]):
                        profile_row(core["profile_core_schema_version"], core, core["canonical_hash"],
                                    core["profile_id"], core["revision"])},
           "registries": {"tkos.method": {"contract_version": version, "content": content}},
           "object_types": {OID: "Strategy"}}
    env.update(kwargs)
    return FakeConn(**env), core


@pytest.mark.parametrize("version", METHOD_VERSIONS)
@pytest.mark.parametrize("declared", [None, "same", "tkos.world/0.3"])
def test_a_write_touching_a_method_bound_object_is_retired_whatever_it_declares(version, declared):
    conn, _ = _method_env(version)
    declared = version if declared == "same" else declared
    error = expect("PROTOCOL_NOT_SUPPORTED", protocol.gate_target_action, conn, SCOPE, OID, "propose_revision",
                   declared)
    _says_method_retired_use_world(error.message, version)
    error = expect("PROTOCOL_NOT_SUPPORTED", protocol.gate_dependency, conn, SCOPE, OID, declared or version)
    _says_method_retired_use_world(error.message, version)


@pytest.mark.parametrize("version", METHOD_VERSIONS)
def test_creating_or_uploading_evidence_in_a_domain_whose_policy_defaults_to_method_is_retired(version):
    conn, core = _method_env(version)
    conn.scope_policy = policy_row(default_protocol="tkos.method", default_contract_version=version,
                                   allow_legacy_create=False, record_origin="synthetic",
                                   default_profile_ref={"profile_id": core["profile_id"], "revision": core["revision"]})
    for declared in (None, version, "tkos.world/0.3"):
        error = expect("PROTOCOL_NOT_SUPPORTED", protocol.resolve_creation, conn, SCOPE, DOMAIN, "Strategy",
                       declared)
        _says_method_retired_use_world(error.message, version)
    error = expect("PROTOCOL_NOT_SUPPORTED", protocol.evidence_protocol_fields, conn, SCOPE, DOMAIN)
    _says_method_retired_use_world(error.message, version)


@pytest.mark.parametrize("version", METHOD_VERSIONS)
def test_a_method_bound_object_is_no_longer_read_as_method(version):
    conn, _ = _method_env(version)
    assert not protocol.read_metadata(conn, SCOPE, OID)["interpretation_status"].startswith("method_")
    expect("PROTOCOL_NOT_SUPPORTED", protocol.require_read_support, conn, SCOPE, OID)


def _generic_commands_declaring(version):
    envelope = {"expected_versions": [], "idempotency_key": "method-retired-generic-0001",
                "reason": "retired Method contract", "contract_version": version}
    return [
        {**envelope, "action_type": "create_object", "target": None,
         "params": {"object_type": "CompanyOutcome", "domain_id": DOMAIN, "payload": {"title": "目标"}}},
        {**envelope, "action_type": "propose_revision",
         "target": {"object_id": OID, "revision_id": OID, "expected_version": 1},
         "params": {"payload": {"title": "目标"}}},
    ]


@pytest.mark.parametrize("version", METHOD_VERSIONS)
def test_a_generic_command_declaring_a_method_version_is_refused_before_any_object_is_read(version):
    """不带连接也拒：拒绝只看请求声明的版本，目标在不在答复都一样。"""
    from types import SimpleNamespace
    from memory_service_runtime.governed import service
    from memory_service_runtime.governed.models import ActionRequest
    for body in _generic_commands_declaring(version):
        with pytest.raises(GovernedError) as info:
            service._execution_factory(None, SimpleNamespace(scope_id=SCOPE), ActionRequest.model_validate(body))
        assert (info.value.code, info.value.status) == ("PROTOCOL_NOT_SUPPORTED", 409)
        _says_method_retired_use_world(info.value.message, version)


def _method_shaped_commands():
    envelope = {"expected_versions": [], "idempotency_key": "method-retired-http-boundary-0001",
                "reason": "retired Method command"}
    ref = {"object_id": OID, "revision_id": OID, "payload_hash": "0" * 64}
    return [
        {**envelope, "action_type": "m1a_create_issue", "target": None, "contract_version": "tkos.method/0.1",
         "params": {"domain_id": DOMAIN, "payload": {"title": "issue"}}},
        {**envelope, "action_type": "method_open_run", "target": None, "contract_version": "tkos.method/0.5",
         "params": {"domain_id": DOMAIN, "payload": {"title": "run"}}},
        {**envelope, "action_type": "m1b_confirm_constraint", "contract_version": "tkos.method/0.5",
         "target": {"object_id": OID, "revision_id": OID, "expected_version": 1},
         "params": {"statement": "constraint", "source_refs": [ref]}},
    ]


def test_method_commands_over_http_401_without_bearer_then_422_before_any_lookup():
    from fastapi.testclient import TestClient
    from memory_service_app.main import app

    client = TestClient(app)
    for body in _method_shaped_commands() + _generic_commands_declaring("tkos.method/0.5"):
        for path in ("/v1/actions", "/v1/actions/prepare"):
            response = client.post(path, json=body)
            assert response.status_code == 401
            assert response.json()["error"]["code"] == "UNAUTHENTICATED"
    for body in _method_shaped_commands():
        response = client.post("/v1/actions", json=body, headers={"Authorization": "Bearer synthetic-method-retired"})
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "INVALID_REQUEST"


# 退役前写下的 world-app 记录请求：命令按 model_dump(mode="json") 存，带着 Method 0.1 的 run_ref、step_key 两个 null。
STORED_RECORD_REQUEST = {
    "interface_version": "tkos.world-app-record/0.1",
    "binding": {"scope_id": "00000000-0000-0000-0000-000000000001", "principal_id": "00000000-0000-0000-0000-000000000009"},
    "command": {
        "action_type": "world_record_event", "target": None, "expected_versions": [],
        "idempotency_key": "manual-record-0001", "reason": "Agent write through tkos-world-mcp",
        "params": {
            "category": "other", "subject_refs": ["00000000-0000-0000-0000-00000000004d@1"],
            "occurred_at": "2026-11-01T00:00:00Z",
            "content": {"text": "Synthetic ordinary progress; not a formal completion.", "artifacts": [], "components": [],
                        "refs": []},
            "supersedes_event_id": None,
            "declaration": {"scene": "00000000-0000-0000-0000-00000000004d@1",
                            "trigger": "Explicit request to record this ordinary fact",
                            "human_acceptance": {"required": False, "acceptor": None}}},
        "contract_version": "tkos.world/0.3", "run_ref": None, "step_key": None},
    "source_events": [],
    "digest": "23d93daa970c87ac18927f83302e314afdf928116875b7469bc875dff1b485a2",
}


def test_a_world_app_request_saved_before_the_method_retirement_reads_back_with_the_same_digest():
    from memory_service_runtime.governed.world_app_requests_record import RecordCommand, RecordRequest

    assert RecordRequest.model_validate(copy.deepcopy(STORED_RECORD_REQUEST)).digest == STORED_RECORD_REQUEST["digest"]
    fresh = RecordCommand.model_validate(copy.deepcopy(STORED_RECORD_REQUEST["command"])).model_dump(mode="json")
    assert fresh == STORED_RECORD_REQUEST["command"]
    for field in ("run_ref", "step_key"):
        with pytest.raises(ValidationError):
            RecordCommand.model_validate({**STORED_RECORD_REQUEST["command"], field: "anything"})


def test_a_context_pack_request_spelling_out_the_non_method_defaults_is_still_accepted():
    from memory_service_runtime.governed.routes import ContextRequest

    base = {"object_ids": ["00000000-0000-0000-0000-00000000004d"], "valid_at": "2026-11-01T00:00:00Z",
            "known_at": "2026-11-01T00:00:00Z"}
    ContextRequest.model_validate({**base, "contract_version": None, "stage": None, "purpose": None, "include_drafts": False})
    for method_field in ({"contract_version": "tkos.method/0.5"}, {"stage": "diagnose"}, {"purpose": "research"},
                         {"include_drafts": True}, {"include_drafts": 0}):
        with pytest.raises(ValidationError):
            ContextRequest.model_validate({**base, **method_field})


@pytest.mark.parametrize("version", METHOD_VERSIONS)
def test_installing_a_method_profile_says_it_is_retired_before_any_database_work(version):
    import argparse
    from memory_service_runtime.governed import control
    with pytest.raises(control.ControlError) as info:
        control.install_profile(None, argparse.Namespace(profile_json=str(CONTRACTS / METHOD_PROFILES[version])))
    assert info.value.code == "PROTOCOL_NOT_SUPPORTED"
    _says_method_retired_use_world(info.value.message, version)
