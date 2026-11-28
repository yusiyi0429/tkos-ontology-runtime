"""Authorized version and historical context reads from authoritative records."""
from __future__ import annotations

from datetime import datetime
import uuid

from psycopg.types.json import Jsonb

from memory_service_runtime.governed import db, delivery, profile, protocol
from memory_service_runtime.governed.errors import GovernedError
from memory_service_runtime.service_info import service_info


FORMAL_TYPES = {"BusinessCommitment", "ExecutionCommitment", "CompanyOutcome", "Decision", "WorkItem"}


def timestamp(value):
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def whoami(conn, ctx) -> dict:
    """调用者是谁：主体、本凭证的级别、到期与上一份使用采样、scope（带控制面设的公司名 company_name，A27；没设为 null）、
    当前生效的角色指派，以及本服务的版本与内部构建号（service，A18；取不到的为 null）。
    凭证本身与它的摘要都不返回；没有生效指派的主体照旧 403（_assignments）。"""
    assignments = db._assignments(conn, ctx)
    principal = conn.execute("SELECT display_name FROM gov_principals WHERE scope_id=%s AND principal_id=%s",
                             (ctx.scope_id, ctx.principal_id)).fetchone()
    company = conn.execute("SELECT company_name FROM gov_scopes WHERE scope_id=%s", (ctx.scope_id,)).fetchone()
    domains = {str(row["domain_id"]): row["name"] for row in conn.execute(
        "SELECT domain_id, name FROM gov_domains WHERE scope_id=%s", (ctx.scope_id,)).fetchall()}
    usage = conn.execute(
        "SELECT last_used_at, last_used_client FROM gov_credentials"
        " WHERE credential_digest=current_setting('app.governed_credential_digest')").fetchone()
    return db.jsonable({
        "principal": {"principal_id": ctx.principal_id, "display_name": principal["display_name"],
                      "principal_type": ctx.principal_type},
        "credential": {"access_level": ctx.access_level, "expires_at": ctx.credential_expires_at, **usage},
        "scope": {"scope_id": ctx.scope_id, "tenant_id": ctx.tenant_id, "company_id": ctx.company_id,
                  "company_name": company["company_name"]},
        "assignments": [{"domain_id": item["domain_id"], "domain_name": domains.get(item["domain_id"]),
                         "role": item["role"], "valid_to": item["valid_to"]} for item in assignments],
        "service": service_info(),
    })


def object_state(conn, ctx, object_id: str) -> dict:
    obj = db.object_row(conn, ctx, object_id)
    result = dict(obj)
    # Protocol metadata attaches to every authorized read; legacy type
    # interpretation (delivery/feedback/outcome projections) runs only when
    # the current registration actually supports legacy v0.2 interpretation.
    metadata = protocol.read_metadata(conn, ctx.scope_id, object_id)
    result["protocol"] = metadata
    legacy = metadata["interpretation_status"] == "legacy_v0_2"
    for label in ("latest", "effective"):
        rid = obj.get(f"{label}_revision_id")
        result[f"{label}_revision"] = db.revision_row(conn, ctx, object_id, str(rid)) if rid else None
    if not legacy:
        return db.jsonable(result)
    if obj["object_type"] == "WorkItem":
        result["delivery"] = delivery.read_work_item(conn, ctx, obj)
    elif obj["object_type"] == "FeedbackThread":
        result["feedback"] = feedback_state(conn, ctx, obj)
    elif obj["object_type"] == "CompanyOutcome":
        assessment = delivery.read_outcome_assessment(conn, ctx, object_id, obj["effective_revision_id"])
        result["outcome_assessment"] = assessment
        result["outcome_achievement"] = assessment["assessment_result"] if assessment else "not_assessed"
    elif obj["object_type"] == "Deliverable":
        result["delivery_review"] = delivery.read_delivery_review(conn, ctx, object_id, obj["latest_revision_id"])
    return db.jsonable(result)


def feedback_state(conn, ctx, obj: dict) -> dict:
    """Read MF handoff evidence with current authorization on every source.

    Consumers can resume the independent MF review after another person logs in
    without maintaining a second business ledger or reusing a delivery review.
    """
    state = conn.execute(
        "SELECT * FROM gov_feedback_state WHERE scope_id=%s AND object_id=%s",
        (ctx.scope_id, obj["object_id"]),
    ).fetchone()
    reviews = conn.execute(
        "SELECT * FROM gov_acceptances WHERE scope_id=%s AND feedback_object_id=%s ORDER BY recorded_at,acceptance_id",
        (ctx.scope_id, obj["object_id"]),
    ).fetchall()
    revision_ids = set()
    if state and state["resolution_decision_revision_id"]:
        revision_ids.add(str(state["resolution_decision_revision_id"]))
    for review in reviews:
        revision_ids.add(str(review["decision_revision_id"]))
        revision_ids.update(str(rid) for rid in review["evidence_revision_ids"])
    sources = {}
    for rid in sorted(revision_ids):
        source = conn.execute(
            "SELECT object_id FROM gov_object_revisions WHERE scope_id=%s AND revision_id=%s",
            (ctx.scope_id, rid),
        ).fetchone()
        if source is None:
            raise GovernedError("NOT_FOUND")
        source_id = str(source["object_id"])
        db.revision_row(conn, ctx, source_id, rid)
        sources[rid] = source_id
    decision = None
    decision_revision = None
    if state and state["resolution_decision_revision_id"]:
        rid = str(state["resolution_decision_revision_id"])
        decision = object_state(conn, ctx, sources[rid])
        decision_revision = db.revision_row(conn, ctx, sources[rid], rid)
    if state and state["resolution_adjustment_object_id"]:
        db.object_row(conn, ctx, str(state["resolution_adjustment_object_id"]))
    return db.jsonable({"state": state, "resolution_decision": decision,
                       "resolution_decision_revision": decision_revision, "acceptances": reviews})


def revision(conn, ctx, object_id: str, revision_id: str) -> dict:
    result = db.jsonable(db.revision_row(conn, ctx, object_id, revision_id))
    # A1-12: revision reads carry the object's current protocol identity, just
    # like object GET; stored revision bytes and payload_hash stay untouched.
    result["protocol"] = protocol.read_metadata(conn, ctx.scope_id, object_id)
    return result


def authorize_receipt(conn, ctx, receipt: dict):
    from . import world_v01_readers, world_v02_readers, world_v03_readers
    if world_v03_readers.is_receipt(receipt):
        return world_v03_readers.authorize_receipt(conn, ctx, db.jsonable(receipt))
    if world_v02_readers.is_receipt(receipt):
        return world_v02_readers.authorize_receipt(conn, ctx, db.jsonable(receipt))
    if world_v01_readers.is_receipt(receipt):
        return world_v01_readers.authorize_receipt(conn, ctx, db.jsonable(receipt))
    if authorize_contract_a_receipt(conn, ctx, db.jsonable(receipt)):
        return
    domain_id = receipt["result"].get("domain_id")
    if domain_id:
        db.authorize_domain(conn, ctx, str(domain_id), "read")
    ids = {str(item["object_id"]) for item in receipt["object_versions"]}
    ids.update(str(item) for item in receipt["result"].get("referenced_object_ids", []))
    if receipt.get("target_object_id"):
        ids.add(str(receipt["target_object_id"]))
    for object_id in ids:
        db.object_row(conn, ctx, object_id)
    if not ids:
        if str(receipt["principal_id"]) != ctx.principal_id:
            raise GovernedError("NOT_FOUND", "Receipt was not found", status=404)
        # An empty receipt (e.g. revocation) cannot be an authorization shortcut.
        if not ctx.assignments:
            raise GovernedError("FORBIDDEN", "No current read assignment", status=403)



# A2 组合的六个动作（#245 退役）：它们的回执原来还要核当前 Round 席位，这条随 A2 删了，回执不再给读。
_RETIRED_A2_COMPOSITION_ACTIONS = frozenset({
    "open_formation_round", "amend_formation_round", "publish_domain_submission", "form_company_composition",
    "confirm_company_composition", "activate_company_composition",
})


def authorize_contract_a_receipt(conn, ctx, receipt: dict) -> bool:
    """引用了 Contract-A 绑定对象的回执（如 Contract-A 上的证据上传）：A2 退役前它们都由 A2 读侧判权，这里照它对每个
    引用对象的判法——当前读得到、回执记下的修订也读得到、登记仍给读支持；任何一处不过一律 404，不按回执所在域判。
    不是这类回执返回 False，交给通用判法。"""
    result = receipt.get("result") or {}
    refs = [(receipt["target_object_id"], None)] if receipt.get("target_object_id") else []
    refs += [(item.get("object_id"), item.get("revision_id"))
             for item in receipt.get("object_versions") or [] if isinstance(item, dict)]
    refs += [(object_id, None) for object_id in result.get("referenced_object_ids") or []]
    retired = receipt.get("action_type") in _RETIRED_A2_COMPOSITION_ACTIONS
    if not retired and not any(
            (binding := protocol.current_binding(conn, ctx.scope_id, str(object_id))) is not None
            and binding["protocol_id"] == profile.CONTRACT_A_PROTOCOL_ID
            for object_id, _ in refs if object_id):
        return False
    try:
        if retired:
            raise GovernedError("NOT_FOUND")
        for object_id, revision_id in refs:
            db.object_row(conn, ctx, str(object_id))
            if revision_id:
                db.revision_row(conn, ctx, str(object_id), str(revision_id))
            protocol.require_read_support(conn, ctx.scope_id, str(object_id))
    except GovernedError:
        raise GovernedError("NOT_FOUND", "Receipt was not found", status=404) from None
    return True


def frozen_receipt(row: dict) -> dict:
    return db.jsonable({"receipt_id": row["receipt_id"], "action_type": row["action_type"],
                        "actor_id": row["principal_id"], "auth_epoch": row["auth_epoch"],
                        "status": row["status"], "result": row["result"],
                        "object_versions": row["object_versions"], "effect_task_ids": row["effect_task_ids"],
                        "recorded_at": row["recorded_at"]})


def world_receipt(receipt: dict) -> bool:
    """world 各版本（0.3、0.2、0.1）的回执。"""
    from . import world_v01_readers, world_v02_readers, world_v03_readers
    return any(module.is_receipt(receipt) for module in (world_v03_readers, world_v02_readers, world_v01_readers))


def action_receipt(conn, ctx, receipt_id: str, reading=None) -> dict:
    """取回执。reading 是路由开的 world_read_policy.Reading：装了读策略的 scope 上，world 回执另按读策略判（ADR-0029）。"""
    receipt = conn.execute("SELECT * FROM gov_action_receipts WHERE scope_id=%s AND receipt_id=%s",
                           (ctx.scope_id, receipt_id)).fetchone()
    if receipt is None:
        raise GovernedError("NOT_FOUND", "Receipt was not found", status=404)
    authorize_receipt(conn, ctx, receipt)
    if reading is not None and world_receipt(receipt):
        reading.require_receipt(db.jsonable(receipt))
    tasks = []
    if receipt["effect_task_ids"]:
        tasks = conn.execute(
            "SELECT task_id, state, attempt, error_code, result FROM runtime_tasks WHERE tenant_id=%s AND organization_id=%s AND task_id=ANY(%s::uuid[]) ORDER BY task_id",
            (ctx.tenant_id, ctx.company_id, receipt["effect_task_ids"]),
        ).fetchall()
    return {"receipt": frozen_receipt(receipt), "effects": db.jsonable(tasks)}


def _selected_revision(conn, ctx, obj: dict, valid_at: datetime, known_at: datetime):
    if obj["object_type"] in FORMAL_TYPES:
        row = conn.execute(
            """SELECT r.* FROM gov_lifecycle_events e
               JOIN gov_object_revisions r ON r.scope_id=e.scope_id AND r.object_id=e.object_id
                 AND r.revision_id=NULLIF(e.detail->>'effective_revision_id','')::uuid
               WHERE e.scope_id=%s AND e.object_id=%s AND e.recorded_at<=%s
                 AND r.recorded_at<=%s AND r.valid_from<=%s AND (r.valid_to IS NULL OR r.valid_to>%s)
               ORDER BY e.recorded_at DESC, e.event_id DESC LIMIT 1""",
            (ctx.scope_id, obj["object_id"], known_at, known_at, valid_at, valid_at),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT * FROM gov_object_revisions WHERE scope_id=%s AND object_id=%s AND recorded_at<=%s AND valid_from<=%s AND (valid_to IS NULL OR valid_to>%s) ORDER BY recorded_at DESC, object_version DESC LIMIT 1",
            (ctx.scope_id, obj["object_id"], known_at, valid_at, valid_at),
        ).fetchone()
    return row


def _sources(conn, ctx, row: dict, known_at: datetime) -> list[dict] | None:
    sources = []
    for reference in delivery.payload_references(row["payload"]):
        parent = db.object_row(conn, ctx, reference["object_id"])
        # Every source must also be read-supported under its current binding;
        # a cross-protocol parent never flows into a legacy interpretation.
        protocol.require_read_support(conn, ctx.scope_id, parent["object_id"])
        source = db.revision_row(conn, ctx, parent["object_id"], reference["revision_id"])
        if timestamp(source["recorded_at"]) > known_at:
            return None
        item = {"object_id": parent["object_id"], "revision_id": reference["revision_id"],
                "payload_hash": source["payload_hash"], "recorded_at": source["recorded_at"]}
        if parent["object_type"] == "EvidenceAsset":
            item["evidence"] = {key: source["payload"][key] for key in ("bucket", "key", "version_id", "sha256", "length")}
        sources.append(item)
    return db.jsonable(sources)


def context_pack(conn, ctx, object_ids: list[str], valid_at: datetime, known_at: datetime) -> dict:
    selected, excluded = [], []
    for object_id in object_ids:
        obj = db.object_row(conn, ctx, object_id)
        # Protocol support is resolved before the legacy FORMAL_TYPES
        # selection: an unsupported or non-legacy object is excluded with an
        # explicit reason, never silently read under legacy meaning.
        metadata = protocol.read_metadata(conn, ctx.scope_id, object_id)
        if metadata["interpretation_status"] != "legacy_v0_2":
            excluded.append({"object_id": object_id,
                             "reason": "protocol_interpretation_not_supported",
                             "protocol": metadata})
            continue
        row = _selected_revision(conn, ctx, obj, valid_at, known_at)
        if row is None:
            excluded.append({"object_id": object_id, "reason": "no_effective_revision_at_requested_times",
                             "protocol": metadata})
            continue
        sources = _sources(conn, ctx, row, known_at)
        if sources is None:
            excluded.append({"object_id": object_id, "reason": "source_not_known_at_requested_time",
                             "protocol": metadata})
            continue
        selection = {"object_id": object_id, "object_type": obj["object_type"],
                                     "revision_id": row["revision_id"], "payload": row["payload"],
                                     "payload_hash": row["payload_hash"], "recorded_at": row["recorded_at"],
                                     "valid_from": row["valid_from"], "valid_to": row["valid_to"],
                                     "source_refs": sources,
                                     "protocol": metadata}
        if obj["object_type"] == "CompanyOutcome":
            assessment = delivery.read_outcome_assessment(conn, ctx, object_id, str(row["revision_id"]), known_at=known_at, valid_at=valid_at)
            selection["outcome_assessment"] = assessment
            selection["outcome_achievement"] = assessment["assessment_result"] if assessment else "not_assessed"
        elif obj["object_type"] == "Deliverable":
            review = delivery.read_delivery_review(conn, ctx, object_id, str(row["revision_id"]), known_at=known_at, valid_at=valid_at)
            selection["delivery_review"] = review
            selection["delivery_status"] = review["verification_result"] if review else "submitted"
        selected.append(db.jsonable(selection))
    snapshot_id = str(uuid.uuid4())
    stored = conn.execute(
        "INSERT INTO gov_context_snapshots(snapshot_id,scope_id,principal_id,valid_at,known_at,selected,excluded) VALUES(%s,%s,%s,%s,%s,%s,%s) RETURNING recorded_at",
        (snapshot_id, ctx.scope_id, ctx.principal_id, valid_at, known_at, Jsonb(selected), Jsonb(excluded)),
    ).fetchone()
    return db.jsonable({"context_snapshot_id": snapshot_id, "valid_at": valid_at, "known_at": known_at,
                        "selected": selected, "excluded": excluded, "recorded_at": stored["recorded_at"]})


def context_snapshot(conn, ctx, snapshot_id: str) -> dict:
    row = conn.execute("SELECT * FROM gov_context_snapshots WHERE scope_id=%s AND snapshot_id=%s",
                       (ctx.scope_id, snapshot_id)).fetchone()
    if row is None:
        raise GovernedError("NOT_FOUND", "Context snapshot was not found", status=404)
    for item in row["selected"]:
        db.object_row(conn, ctx, item["object_id"])
        # Frozen content is never recomputed, but a selected object whose read
        # support was withdrawn since the snapshot must not be served again.
        # The stored item was selected under legacy interpretation, so the
        # current registration must still be exactly legacy (B10).
        protocol.require_legacy_read_support(conn, ctx.scope_id, item["object_id"])
        for source in item.get("source_refs", []):
            db.revision_row(conn, ctx, source["object_id"], source["revision_id"])
            protocol.require_read_support(conn, ctx.scope_id, source["object_id"])
        review = item.get("delivery_review")
        if review:
            db.revision_row(conn, ctx, review["work_item_object_id"], review["work_item_revision_id"])
            protocol.require_legacy_read_support(conn, ctx.scope_id, review["work_item_object_id"])
        assessment = item.get("outcome_assessment")
        if assessment:
            delivery.read_outcome_assessment(conn, ctx, item["object_id"], item["revision_id"], known_at=row["known_at"], valid_at=row["valid_at"])
    for item in row["excluded"]:
        db.object_row(conn, ctx, item["object_id"])
        for source in item.get("source_refs", []):
            db.revision_row(conn, ctx, source["object_id"], source["revision_id"])
        review = item.get("delivery_review")
        if review:
            db.revision_row(conn, ctx, review["work_item_object_id"], review["work_item_revision_id"])
        assessment = item.get("outcome_assessment")
        if assessment:
            delivery.read_outcome_assessment(conn, ctx, item["object_id"], item["revision_id"], known_at=row["known_at"], valid_at=row["valid_at"])
    return db.jsonable({"context_snapshot_id": row["snapshot_id"], "valid_at": row["valid_at"],
                        "known_at": row["known_at"], "selected": row["selected"], "excluded": row["excluded"],
                        "recorded_at": row["recorded_at"]})
