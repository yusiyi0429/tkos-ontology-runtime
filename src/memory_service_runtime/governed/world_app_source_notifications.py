"""Personal provider proof and source watches; business state remains authoritative."""
from datetime import timedelta
import hashlib
import secrets
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from memory_service_runtime.config import db_connect_timeout, env_value
from memory_service_runtime.repository import enqueue_task
from . import canon, db, feishu_source_notifications as feishu
from .errors import GovernedError
from .world_app_common import authorize_binding
from .world_app_source_notifications_models import BindingRequest, WatchState
from .world_app_sources_guards import require_source_person, assert_selection_current
from . import world_app_sources_store as sources


TASK = "world.source-notification"
INTERFACE = "tkos.world-source-notifications/0.1"
MAINTENANCE_DELAY = timedelta(minutes=15)
CHECK_INTERVAL_SECONDS = 300


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def service_call(statement, arguments):
    try:
        with psycopg.connect(env_value("DATABASE_URL", required=True), row_factory=dict_row,
                             connect_timeout=db_connect_timeout()) as conn:
            db.set_write_capability(conn)
            db.set_timeouts(conn)
            return conn.execute(statement, arguments).fetchone()["result"]
    except psycopg.Error:
        raise GovernedError("NOTIFICATION_UNAVAILABLE", "The notification state is temporarily unavailable.", status=503) from None


def configured(scope_id):
    try:
        return feishu.settings(scope_id)
    except feishu.FeishuFailure:
        raise GovernedError("FEISHU_CONFIGURATION_INVALID", "The service's Feishu configuration requires maintenance.", status=503) from None


def binding(conn, ctx):
    return conn.execute("""SELECT * FROM gov_world_source_notice_bindings WHERE scope_id=%s AND principal_id=%s
        ORDER BY version DESC LIMIT 1""", (ctx.scope_id, ctx.principal_id)).fetchone()


def binding_view(row):
    return db.jsonable({"binding_id": row["binding_id"], "version": row["version"], "status": row["payload"]["status"],
        "provider": row["payload"]["provider"], "verified_by": "official_feishu_login_and_current_world_person",
        "recorded_at": row["recorded_at"]}) if row else None


def connection(token):
    with db.transaction(token) as (conn, ctx):
        require_source_person(conn, ctx)
        config, bound = configured(ctx.scope_id), binding(conn, ctx)
        matches = config is not None and bound is not None and bound["payload"]["status"] == "active" and bound["payload"]["provider"]["app_id"] == config.app_id and bound["payload"]["provider"]["tenant_key"] == config.tenant_key
        return {"provider": "feishu", "adapter": "official_oauth_and_im", "status": "not_configured" if config is None else "identity_verified" if matches else "unverified",
                "binding": binding_view(bound), "delivery": "requires_provider_receipt", "business_completion": "not_granted",
                "maintenance_delay_seconds": int(MAINTENANCE_DELAY.total_seconds())}


def prepare_binding(token):
    with db.transaction(token) as (conn, ctx):
        require_source_person(conn, ctx, write=True)
        config = configured(ctx.scope_id)
        if config is None:
            raise GovernedError("FEISHU_NOT_CONFIGURED", "This company's Feishu service is not configured.", status=503)
        challenge_id, state = str(uuid4()), secrets.token_urlsafe(32)
        conn.execute("""INSERT INTO gov_world_source_notice_oauth(scope_id,principal_id,challenge_id,version,state_digest,expires_at,payload)
            VALUES(%s,%s,%s,1,%s,clock_timestamp()+interval '10 minutes',%s)""",
            (ctx.scope_id,ctx.principal_id,challenge_id,digest(state),Jsonb({"status":"pending","app_id":config.app_id,
             "tenant_key":config.tenant_key,"redirect_uri":config.redirect_uri})))
        return {"challenge_id": challenge_id, "authorization_url": feishu.authorization_url(config,state),
                "status":"provider_login_required", "binding_activated":False}


def complete_oauth(state, code, denied=False):
    if not isinstance(state,str) or not 16 <= len(state) <= 512 or (not denied and (not isinstance(code,str) or not 1 <= len(code) <= 4096)):
        raise GovernedError("FEISHU_PROOF_UNAVAILABLE", "Restart personal Feishu verification.", status=403)
    key = digest(state)
    row = service_call("SELECT gov_source_notice_oauth_claim(%s) AS result",(key,))
    if row is None:
        raise GovernedError("FEISHU_PROOF_UNAVAILABLE", "The verification is expired or already used.", status=403)
    result = {"status":"failed","error_code":"feishu_authorization_declined"}
    if not denied:
        try:
            config = feishu.settings(row["scope_id"])
            if config is None or any(row["payload"][key] != getattr(config,key) for key in ("app_id","tenant_key","redirect_uri")):
                raise feishu.FeishuFailure("feishu_configuration_changed")
            result = {"status":"verified","provider":feishu.verify_identity(config,code)}
        except feishu.FeishuFailure as exc:
            result = {"status":"failed","error_code":exc.code}
    recorded = service_call("SELECT gov_source_notice_oauth_result(%s,%s::uuid,%s) AS result",
        (key,row["payload"]["claim"],Jsonb(result)))
    return recorded is True and result["status"] == "verified"


def _challenge(conn,ctx,challenge_id):
    row = conn.execute("""SELECT * FROM gov_world_source_notice_oauth WHERE scope_id=%s AND principal_id=%s AND challenge_id=%s
        ORDER BY version DESC LIMIT 1""",(ctx.scope_id,ctx.principal_id,challenge_id)).fetchone()
    if row is None:
        raise GovernedError("NOT_FOUND")
    return row


def _proposal(conn,ctx,row):
    if row["payload"]["status"] != "verified" or row["expires_at"] <= conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]:
        return None
    value = {"interface_version":INTERFACE,"challenge_id":str(row["challenge_id"]),"binding":{"scope_id":ctx.scope_id,"principal_id":ctx.principal_id},
        **row["payload"]["provider"],"purpose":"personal_source_issue_notifications"}
    return BindingRequest.model_validate({**value,"digest":canon.digest(value)}).model_dump(mode="json")


def read_challenge(token,challenge_id):
    with db.transaction(token) as (conn,ctx):
        require_source_person(conn,ctx)
        row = _challenge(conn,ctx,challenge_id)
        return {"challenge_id":str(row["challenge_id"]),"status":row["payload"]["status"],"request":_proposal(conn,ctx,row),
                "error_code":row["payload"].get("error_code"),"binding_activated":False}


def confirm_binding(token,body):
    with db.transaction(token) as (conn,ctx):
        require_source_person(conn,ctx,write=True)
        authorize_binding(ctx,body.request.binding)
        previous = binding(conn,ctx)
        if previous and previous["payload"].get("challenge_id") == str(body.request.challenge_id):
            if previous["payload"]["consent"]["approved_digest"]!=body.request.digest or previous["payload"]["consent"]["confirmation_digest"]!=canon.digest(body.confirmation.model_dump(mode="json")):
                raise GovernedError("IDEMPOTENCY_CONFLICT","Replay the original personal destination and confirmation.",status=409)
            return {"binding":binding_view(previous)}
        row = _challenge(conn,ctx,body.request.challenge_id)
        if _proposal(conn,ctx,row) != body.request.model_dump(mode="json"):
            raise GovernedError("FEISHU_PROOF_CHANGED","Review the exact provider-verified personal destination.",status=409)
        config = configured(ctx.scope_id)
        if config is None or config.app_id != body.request.app_id or config.tenant_key != body.request.tenant_key:
            raise GovernedError("FEISHU_NOT_CONFIGURED","The provider configuration no longer matches this proof.",status=503)
        consent = {"approved_digest":body.request.digest,"confirmed_at":body.confirmation.confirmed_at.isoformat(),
                   "confirmation_digest":canon.digest(body.confirmation.model_dump(mode="json"))}
        bound = conn.execute("SELECT gov_source_notice_binding_confirm(%s::uuid,%s::uuid,%s::uuid,%s) AS result",
            (ctx.scope_id,ctx.principal_id,str(body.request.challenge_id),Jsonb(consent))).fetchone()["result"]
        if bound is None:
            raise GovernedError("FEISHU_PROOF_UNAVAILABLE","The identity proof is no longer eligible for this binding.",status=409)
        return {"binding":binding_view(bound)}


def revoke_binding(token,expected_version):
    with db.transaction(token) as (conn,ctx):
        require_source_person(conn,ctx,write=True)
        old = binding(conn,ctx)
        if old is None:
            raise GovernedError("NOT_FOUND")
        if old["version"] != expected_version:
            raise GovernedError("VERSION_CONFLICT")
        row = conn.execute("""INSERT INTO gov_world_source_notice_bindings(scope_id,principal_id,binding_id,version,payload)
            VALUES(%s,%s,%s,%s,%s) RETURNING *""",(ctx.scope_id,ctx.principal_id,old["binding_id"],old["version"]+1,
                Jsonb({**old["payload"],"status":"revoked"}))).fetchone()
        return {"binding":binding_view(row)}


def watch(conn,ctx,selection_id):
    return conn.execute("""SELECT * FROM gov_world_source_notice_watches WHERE scope_id=%s AND principal_id=%s AND selection_id=%s
        ORDER BY version DESC LIMIT 1""",(ctx.scope_id,ctx.principal_id,selection_id)).fetchone()


def watch_view(row):
    return db.jsonable({"watch_id":row["watch_id"],"selection_id":row["selection_id"],"selection_version":row["selection_version"],
        "version":row["version"],"binding_version":row["binding_version"],"created_at":row["created_at"],"recorded_at":row["recorded_at"],
        "state":{key:value for key,value in row["payload"].items() if key!="intended_text"},
        "business_completion":"not_granted","coverage_currently_observed":False})


def suppress_delivery(state,code):
    # Suppression is current authority; it cannot erase an uncertain create.
    state.phase,state.error_code = "suppressed",code
    if state.delivery_state=="sending" and state.message_id is None:
        state.delivery_state = "delivery_unknown"
    elif state.delivery_state!="delivery_unknown":
        state.delivery_state = "blocked"


def queue_check(conn,scope_id,person,watch_id,key,*,delay=0):
    scope = conn.execute("SELECT tenant_id,company_id FROM gov_scopes WHERE scope_id=%s",(scope_id,)).fetchone()
    made = enqueue_task(conn,tenant_id=scope["tenant_id"],organization_id=scope["company_id"],task_type=TASK,
        idempotency_key=key,payload={"scope_id":str(scope_id),"principal_id":str(person),"watch_id":str(watch_id)},delay_seconds=delay)
    return made.task.task_id


def enable(token,selection_id,selection_version):
    with db.transaction(token) as (conn,ctx):
        require_source_person(conn,ctx,write=True)
        assert_selection_current(conn,ctx,selection_id,selection_version)
        bound, config = binding(conn,ctx), configured(ctx.scope_id)
        if config is None or bound is None or bound["payload"]["status"] != "active" or bound["payload"]["provider"] != {
            "app_id":config.app_id,"open_id":bound["payload"]["provider"]["open_id"],"tenant_key":config.tenant_key}:
            raise GovernedError("FEISHU_BINDING_REQUIRED","Verify and confirm your own Feishu identity before enabling reminders.",status=409)
        old = watch(conn,ctx,selection_id)
        if old and old["payload"]["enabled"] and old["binding_version"] == bound["version"] and old["selection_version"] == selection_version:
            return {"watch":watch_view(old)}
        identifier = str(old["watch_id"]) if old else str(uuid4())
        version = old["version"]+1 if old else 1
        state = WatchState()
        if old:
            provider = bound["payload"]["provider"]
            # Historical binding identifies the destination only. All authority
            # above and the new watch below still use the current verified one.
            previous = conn.execute("""SELECT w.payload FROM gov_world_source_notice_watches w
                JOIN gov_world_source_notice_bindings b ON b.scope_id=w.scope_id
                    AND b.principal_id=w.principal_id AND b.version=w.binding_version
                WHERE w.scope_id=%s AND w.principal_id=%s AND w.selection_id=%s
                    AND b.payload->'provider'->>'app_id'=%s AND b.payload->'provider'->>'tenant_key'=%s
                    AND b.payload->'provider'->>'open_id'=%s ORDER BY w.version DESC LIMIT 1""",
                (ctx.scope_id,ctx.principal_id,selection_id,provider["app_id"],provider["tenant_key"],provider["open_id"])).fetchone()
            if previous:
                state = WatchState.model_validate(previous["payload"])
                state.enabled = True
        task_id = queue_check(conn,ctx.scope_id,ctx.principal_id,identifier,f"source-notice-enable:{identifier}:{version}")
        row = conn.execute("""INSERT INTO gov_world_source_notice_watches(scope_id,principal_id,watch_id,version,selection_id,selection_version,binding_version,task_id,payload)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",(ctx.scope_id,ctx.principal_id,identifier,version,selection_id,
                selection_version,bound["version"],task_id,Jsonb(state.model_dump(mode="json")))).fetchone()
        return {"watch":watch_view(row)}


def read_watch(token,selection_id):
    with db.transaction(token) as (conn,ctx):
        require_source_person(conn,ctx)
        sources.selection(conn,ctx,selection_id)
        row = watch(conn,ctx,selection_id)
        queued = conn.execute("SELECT state,error_code FROM runtime_tasks WHERE task_id=%s",(row["task_id"],)).fetchone() if row else None
        return {"watch":watch_view(row) if row else None,"queue":queued,"status":"enabled" if row and row["payload"]["enabled"] else "not_enabled"}


def list_watches(token):
    with db.transaction(token) as (conn,ctx):
        require_source_person(conn,ctx)
        rows = conn.execute("""SELECT DISTINCT ON(watch_id) * FROM gov_world_source_notice_watches
            WHERE scope_id=%s AND principal_id=%s ORDER BY watch_id,version DESC LIMIT 101""",(ctx.scope_id,ctx.principal_id)).fetchall()
        return {"items":[watch_view(row) for row in rows[:100]],"more":len(rows)>100}


def control_watch(token,selection_id,expected_version,operation):
    with db.transaction(token) as (conn,ctx):
        require_source_person(conn,ctx,write=True)
        sources.selection(conn,ctx,selection_id)
        old = watch(conn,ctx,selection_id)
        if old is None:
            raise GovernedError("NOT_FOUND")
        if old["version"] != expected_version:
            raise GovernedError("VERSION_CONFLICT")
        state = WatchState.model_validate(old["payload"])
        if operation == "disable":
            state.enabled = False
            suppress_delivery(state,"watch_disabled")
            next_task = old["task_id"]
        else:
            assert_selection_current(conn,ctx,selection_id,old["selection_version"])
            bound = binding(conn,ctx)
            if not state.enabled or bound is None or bound["payload"]["status"] != "active" or bound["version"] != old["binding_version"]:
                raise GovernedError("FEISHU_BINDING_REQUIRED","Re-enable this source with its currently verified personal binding.",status=409)
            if operation == "retry" and state.delivery_state == "delivery_unknown":
                raise GovernedError("NOTIFICATION_DELIVERY_UNKNOWN","The original send needs maintenance reconciliation; another message was not authorized.",status=409)
            queued = conn.execute("SELECT state FROM runtime_tasks WHERE task_id=%s",(old["task_id"],)).fetchone()
            if queued and queued["state"]=="in_progress":
                return {"watch":watch_view(old),"check":"queued_or_in_progress","business_completion":"not_granted"}
            next_task = queue_check(conn,ctx.scope_id,ctx.principal_id,old["watch_id"],f"source-notice-retry:{old['watch_id']}:{old['version']+1}")
        row = conn.execute("""INSERT INTO gov_world_source_notice_watches VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,clock_timestamp()) RETURNING *""",
            (ctx.scope_id,ctx.principal_id,old["watch_id"],old["version"]+1,old["selection_id"],old["selection_version"],old["binding_version"],
             next_task,Jsonb(state.model_dump(mode="json")),old["created_at"])).fetchone()
        return {"watch":watch_view(row),"business_completion":"not_granted"}
