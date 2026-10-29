"""One finite Runtime handler: recheck the claimed personal watch, never a saved token."""
from datetime import datetime
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from memory_service_runtime.config import db_connect_timeout, env_value
from memory_service_runtime.handlers import TaskExecutionError
from memory_service_runtime import observability
from . import db, feishu_source_notifications as feishu
from .world_app_source_notifications_models import WatchState
from .world_app_source_notifications import CHECK_INTERVAL_SECONDS, MAINTENANCE_DELAY, queue_check, suppress_delivery
from .world_source_notice_reads import read_context
from .world_app_source_pending import unresolved
from .errors import GovernedError


def _moment(value):
    return datetime.fromisoformat(value.replace("Z","+00:00")) if isinstance(value,str) else value


def _context(conn,task):
    return conn.execute("SELECT gov_source_notice_task_context(%s::uuid,%s::uuid) AS result",
                        (task.task_id,task.lease_token)).fetchone()["result"]


def _current_pending(task,context):
    with read_context(task) as (conn,ctx,reader):
        current=unresolved(conn,ctx,reader.context["selection_id"],reader=reader)
        necessary=[row for row in current["unresolved"] if (row.get("handler") or {}).get("principal_id")==ctx.principal_id
            and row["next_step"] not in {"respect_rejection","resume_original_import"}]
        reader.validate_scope(ctx,reader.context["selection_id"])
        context={**context,"business_pending":bool(necessary),"pending_since":reader.pending_since(necessary)}
    return context


def _append(conn,task,watch,state,*,schedule):
    next_task = queue_check(conn,watch["scope_id"],watch["principal_id"],watch["watch_id"],
        f"source-notice-check:{watch['watch_id']}:{watch['version']+1}",delay=CHECK_INTERVAL_SECONDS) if schedule else None
    row = conn.execute("SELECT gov_source_notice_task_append(%s::uuid,%s::uuid,%s,%s,%s::uuid) AS result",
        (task.task_id,task.lease_token,watch["version"],Jsonb(state.model_dump(mode="json")),next_task)).fetchone()["result"]
    if row is None:
        raise TaskExecutionError("source_notice_claim_changed",retryable=False)
    return row


def _observed(context,state):
    """Old receipts prove only their observation cutoff, not current coverage."""
    now = _moment(context["now"])
    run = context["latest_run"]
    observed = _moment(run["observed_at"]) if run else None
    state.checked_at = now
    state.last_observation_at = observed
    state.last_run_id = UUID(run["run_id"]) if run else None
    fresh = observed is not None and now-observed<=MAINTENANCE_DELAY
    local_pending = fresh and run["pending_count"]>0
    pending_released = state.kind=="needs_person" and state.pending_basis=="source" and not context["business_pending"] and not local_pending
    if context["business_pending"] or local_pending:
        kind = "needs_person"
        since = _moment(context.get("pending_since")) or observed or now
    elif not fresh:
        # Change/end-of-day producers need not emit a heartbeat every 15m.
        # Silence alone is unknown coverage, not proof of an interruption.
        since = _moment(context["failure_since"]) or (state.problem_since if state.kind in {"coverage_gap","coverage_unknown"} else None)
        kind = "coverage_unknown" if since is not None and now-since>=MAINTENANCE_DELAY else None
    elif run["coverage_status"]!="ready" or run["delivery_status"]!="accepted":
        since = _moment(context["failure_since"]) or observed
        kind = "coverage_gap" if now-since>=MAINTENANCE_DELAY else None
    else:
        kind, since = None, None
    if kind:
        new_episode = state.issue_id is None or (state.phase=="recovered" and state.sent_phase=="recovered")
        if new_episode and state.delivery_state!="delivery_unknown":
            state.issue_id, state.message_id, state.send_key = uuid4(),None,None
            state.sent_phase, state.intended_phase, state.intended_text = None,None,None
            state.delivery_state, state.error_code = "idle",None
            state.problem_since = since
        else:
            state.problem_since = min(state.problem_since,since) if state.problem_since else since
        state.kind, state.phase = kind,"open"
        state.pending_basis = ("source" if context["business_pending"] else "run") if kind=="needs_person" else None
    elif pending_released or (fresh and run["coverage_status"]=="ready" and run["delivery_status"]=="accepted"):
        state.phase = "recovered" if state.issue_id else "idle"
        if state.issue_id is None:
            state.problem_since = None
    return state


def _text(watch,state):
    label = str(watch["watch_id"])[:8]
    cutoff = state.last_observation_at.isoformat() if state.last_observation_at else "尚无完整观察"
    if state.phase=="recovered":
        impact = ("当前登记的本人必要处理已由真实回执与受影响字段核对解除，来源覆盖仍以实际运行观察为准。"
                  if state.pending_basis=="source" else f"已取得后续合法检查，观察截至 {cutoff}。")
        return (f"world 来源提醒 {label} · 恢复更新\n影响：{impact}\n"
                "处理状态：本次来源问题已恢复；提醒不确认 Task 正式完成。\n"
                "本人动作：无需重复处理本通知；具体待决定事项仍以 world 实际回执为准。")
    impact = {"coverage_gap":"所选来源持续未完成正常检查。","coverage_unknown":"近期没有新的有效观察，当前覆盖未知。",
              "needs_person":"所选来源有需要本人查看的具体待处理事项。"}[state.kind]
    action = ("请在已连接的 Agent 中查看 world 来源提醒和待处理项；具体决定仍由事项要求的有权人作出。"
              if state.kind=="needs_person" else "诊断与恢复交维护方处理；本人无需查日志或运行终端命令。")
    return (f"world 来源提醒 {label}\n影响：{impact} 首次问题时点 {state.problem_since.isoformat()}。\n"
            f"处理状态：尚未核实恢复；已知观察截至 {cutoff}。\n本人动作：{action}\n发送回执不代表业务事项已完成。")


def _needed(state):
    if state.delivery_state=="delivery_unknown" or state.phase not in {"open","recovered"}:
        return False
    if state.phase=="open":
        return state.issue_id is not None and state.sent_phase!="open"
    return state.message_id is not None and state.sent_phase!="recovered"


def _connect():
    return psycopg.connect(env_value("DATABASE_URL",required=True),row_factory=dict_row,connect_timeout=db_connect_timeout())


def dispatch(task):
    failure = None
    try:
        with _connect() as conn:
            db.set_write_capability(conn)
            db.set_timeouts(conn)
            context = _context(conn,task)
            if context is None:
                return {"ok":True,"status":"stale_claim","notification_only":True}
            watch = context["watch"]
            state = WatchState.model_validate(watch["payload"])
            if not context["allowed"]:
                suppress_delivery(state,"current_authority_changed")
                _append(conn,task,watch,state,schedule=False)
                return {"ok":True,"status":"stopped","notification_only":True}
            context=_current_pending(task,context)
            # A prior process left no precise create receipt. It may already have
            # sent: the safe recovery is visible uncertainty, never another POST.
            if state.delivery_state=="sending":
                state.delivery_state = "retryable" if state.message_id else "delivery_unknown"
                state.error_code = "feishu_update_unverified" if state.message_id else "delivery_unknown"
            state = _observed(context,state)
            if not _needed(state):
                _append(conn,task,watch,state,schedule=True)
                return {"ok":True,"status":state.delivery_state,"phase":state.phase,"notification_only":True}
            if state.intended_phase != state.phase or state.intended_text is None:
                state.intended_phase = state.phase
                state.intended_text = _text(watch,state)
            state.send_key = state.send_key or uuid5(NAMESPACE_URL,f"source-notification:{state.issue_id}")
            state.delivery_state = "sending"
            _append(conn,task,watch,state,schedule=False)
        # Independent transaction, current scope fence, current lease and current
        # recipient/source rights. No AuthContext survives the first transaction.
        with _connect() as conn:
            db.set_write_capability(conn)
            db.set_timeouts(conn)
            context = _context(conn,task)
            if context is None:
                return {"ok":True,"status":"stale_claim","notification_only":True}
            watch = context["watch"]
            state = WatchState.model_validate(watch["payload"])
            if not context["allowed"]:
                suppress_delivery(state,"current_authority_changed")
                _append(conn,task,watch,state,schedule=False)
                return {"ok":True,"status":"stopped","notification_only":True}
            context=_current_pending(task,context)
            intended = state.intended_phase
            current = _observed(context,state.model_copy(deep=True))
            if current.phase!=intended:
                current.delivery_state = "delivered" if current.message_id else "idle"
                current.error_code = "source_changed_before_send"
                _append(conn,task,watch,current,schedule=True)
                return {"ok":True,"status":"superseded_before_send","notification_only":True}
            state.checked_at = current.checked_at
            try:
                config = feishu.settings(watch["scope_id"])
                provider = context["provider"]
                if config is None or provider["app_id"]!=config.app_id or provider["tenant_key"]!=config.tenant_key:
                    raise feishu.FeishuFailure("feishu_not_configured")
                identifier = feishu.deliver(config,provider["open_id"],state.intended_text,str(state.send_key),message_id=state.message_id)
                state.message_id,state.sent_phase,state.delivery_state,state.error_code = identifier,intended,"delivered",None
            except feishu.FeishuFailure as exc:
                state.delivery_state = "delivery_unknown" if exc.unknown else "retryable" if exc.retryable else "blocked"
                state.error_code = exc.code
                failure = exc
            _append(conn,task,watch,state,schedule=failure is None or not failure.retryable)
        if failure and failure.retryable:
            raise TaskExecutionError(failure.code,retryable=True)
        return {"ok":failure is None,"status":state.delivery_state,"phase":state.phase,"notification_only":True}
    except TaskExecutionError:
        raise
    except GovernedError:
        return {"ok":False,"status":"read_authority_lost","notification_only":True}
    except psycopg.Error as exc:
        code = f"source_notification_database_{exc.sqlstate or 'error'}"
        observability.log("source_notification_database_error",task_id=task.task_id,sqlstate=exc.sqlstate,code=code)
        raise TaskExecutionError(code,retryable=True) from None
    except (ValueError,TypeError,KeyError):
        raise TaskExecutionError("source_notification_unavailable",retryable=True) from None
