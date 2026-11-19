"""Authentication, scope fencing and current policy checks for the pilot.

The per-scope FOR UPDATE fence deliberately serializes authorized transactions.
Callers must not commit midway through an authenticated operation or retain an
AuthContext for a later transaction. Historical reads still use current rights.
The one sanctioned split is evidence bytes (ADR-0006): upload and download are
two separately authenticated transactions with object-store I/O between them,
and only the second transaction's commit counts.

After the authenticated transaction ends, credential usage is sampled in a
separate short transaction. It has no business writes or retained AuthContext;
failure to record telemetry cannot change the business transaction's outcome.
"""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
import atexit
import hashlib
import math
import os
import threading
import time
from typing import Any, Iterator
from uuid import UUID

import psycopg
from psycopg.rows import dict_row, tuple_row
from psycopg_pool import ConnectionPool, PoolTimeout

from memory_service_runtime import observability, tracing
from . import checkpoints
from .errors import GovernedError

# 本事务 scope 栅栏那条语句的起止（time.perf_counter 的秒）：acquire_fence 发语句前写下开始、拿到锁后补上结束（语句没返回的
# 结束为 None）；事务结束时算运行记录的等锁耗时，并交给追踪。
FENCE: ContextVar[tuple[float, float | None] | None] = ContextVar("governed_fence", default=None)
# 本事务提交的动作（动作类型、回执、效果任务）：只在事务提交后随运行记录写出。
ACTION: ContextVar[dict[str, Any] | None] = ContextVar("governed_action", default=None)
# 只给 runtime-api 追踪用、不进运行记录的两样（没开追踪时不记）：INTENT 是本事务要做的动作（record_intent，事务节点的
# input），VERSIONS 是提交的回执里的对象版本（record_action，事务节点的 output）。
INTENT: ContextVar[dict[str, Any] | None] = ContextVar("governed_intent", default=None)
VERSIONS: ContextVar[list[dict[str, Any]] | None] = ContextVar("governed_versions", default=None)


@dataclass(frozen=True)
class AuthContext:
    scope_id: str
    tenant_id: str
    company_id: str
    principal_id: str
    principal_type: str
    auth_epoch: int
    assignments: list[dict[str, Any]]
    # 本凭证的访问级别与到期时间（#161）：read 是只读凭证，每个写入口在判权与幂等重放之前拒绝它（require_write）。
    access_level: str = "full"
    credential_expires_at: datetime | None = None
    # 重放回执时回执里的契约版本（service._replay 设，其余判权为 None）：authorize_domain 据此取写给这个版本的激活策略。
    replay_contract_version: str | None = None
    source_service: dict[str, Any] | None = None
    # 主体的显示名（authenticate 读主体那一步顺带取的）：只给 runtime-api 的追踪记 principal_name，不参与判权。
    display_name: str | None = None


def jsonable(value: Any) -> Any:
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {str(key): jsonable(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [jsonable(item) for item in value]
    return value


def _uuid(value: Any) -> str:
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise GovernedError("NOT_FOUND") from exc


def _set_scope(conn: psycopg.Connection, scope_id: str) -> None:
    conn.execute("SELECT set_config('app.governed_scope_id', %s, true)", (scope_id,))


def _assignments(conn: psycopg.Connection, ctx: AuthContext) -> list[dict[str, Any]]:
    principal = conn.execute(
        "SELECT active FROM gov_principals WHERE scope_id=%s AND principal_id=%s",
        (ctx.scope_id, ctx.principal_id),
    ).fetchone()
    if principal is None or not principal["active"]:
        raise GovernedError("FORBIDDEN")
    rows = conn.execute(
        """SELECT assignment_id, scope_id, principal_id, domain_id, role, active,
                  valid_from, valid_to
             FROM gov_role_assignments
            WHERE scope_id=%s AND principal_id=%s AND active
              AND valid_from <= clock_timestamp()
              AND (valid_to IS NULL OR valid_to > clock_timestamp())
            ORDER BY domain_id, role, assignment_id""",
        (ctx.scope_id, ctx.principal_id),
    ).fetchall()
    if not rows:
        raise GovernedError("FORBIDDEN")
    return jsonable(rows)


def set_write_capability(conn: psycopg.Connection, *, local: bool = True) -> None:
    """Declare the A1 write capability for this transaction/session.

    Migration 0018 rejects governed business writes from connections that do
    not carry this declaration, which stops pre-A1 writer/worker binaries.  It
    is a stale-implementation fence, not a security boundary against SQL.
    """
    from .profile import WRITE_CAPABILITY

    conn.execute("SELECT set_config('app.runtime_write_capability', %s, %s)",
                 (WRITE_CAPABILITY, local))


def authenticate(conn: psycopg.Connection, token: str) -> AuthContext:
    """Resolve digest, acquire the auth fence, then recheck all current authority."""
    conn.row_factory = dict_row
    if not isinstance(token, str) or not 32 <= len(token) <= 1024 or token != token.strip():
        raise GovernedError("UNAUTHENTICATED")
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    _set_scope(conn, "")
    # Declare the A1 runtime capability before the first protected read: the
    # 0018 restrictive policies hide gov_credentials/gov_scopes/... rows from
    # connections without it, which is exactly what stops pre-A1 binaries here.
    # This declares code currency only; identity is still fully verified below.
    set_write_capability(conn)
    conn.execute("SELECT set_config('app.governed_credential_digest', %s, true)", (digest,))
    credential = conn.execute(
        """SELECT credential_id, scope_id, principal_id FROM gov_credentials
            WHERE credential_digest=%s AND revoked_at IS NULL
              AND (expires_at IS NULL OR expires_at > clock_timestamp())""", (digest,),
    ).fetchone()
    if credential is None:
        raise GovernedError("UNAUTHENTICATED")
    scope_id = str(credential["scope_id"])
    principal_id = str(credential["principal_id"])
    _set_scope(conn, scope_id)
    scope = acquire_fence(conn, "SELECT * FROM gov_scopes WHERE scope_id=%s FOR UPDATE", (scope_id,))
    if scope is None:
        raise GovernedError("UNAUTHENTICATED")
    checkpoints.checkpoint("auth_fence_acquired", {
        "scope_id": scope_id, "principal_id": principal_id, "auth_epoch": scope["auth_epoch"],
    })
    current = conn.execute(
        """SELECT credential_id, access_level, expires_at FROM gov_credentials
            WHERE credential_digest=%s AND scope_id=%s AND principal_id=%s
              AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at > clock_timestamp())""",
        (digest, scope_id, principal_id),
    ).fetchone()
    if current is None:
        raise GovernedError("UNAUTHENTICATED")
    principal = conn.execute(
        "SELECT principal_type, active, display_name FROM gov_principals WHERE scope_id=%s AND principal_id=%s",
        (scope_id, principal_id),
    ).fetchone()
    if principal is None or not principal["active"]:
        raise GovernedError("FORBIDDEN")
    base = AuthContext(scope_id, scope["tenant_id"], scope["company_id"], principal_id,
                       principal["principal_type"], int(scope["auth_epoch"]), [],
                       current["access_level"], current["expires_at"], display_name=principal["display_name"])
    from .world_source_services import current_grant

    return replace(base, assignments=_assignments(conn, base), source_service=current_grant(conn, base))


def require_write(ctx: AuthContext) -> None:
    """写入口的第一步（#161）：只读凭证在这里被拒，早于判权、幂等重放与任何业务读写；不认识的级别同样按只读拒。"""
    if ctx.access_level != "full":
        raise GovernedError("READ_ONLY_CREDENTIAL")
    if ctx.source_service is not None:
        from .world_source_services import require_write_context

        require_write_context(ctx)


def authorize_domain(conn: psycopg.Connection, ctx: AuthContext, domain_id: str,
                     action_type: str = "read") -> list[dict[str, Any]]:
    """Return current assignments explicitly allowed by the current policy version.

    重放回执按回执里的契约版本判权（world 0.3 契约第 1.5 节，ADR-0011 决定 4）：激活策略可以写明它是给哪个契约版本
    写的（content 的 contract_version，原地升级装的 0.3 策略带它），重放时取写给回执那个版本、或没写版本的最新一版，
    所以升级前提交的 0.2 动作仍按升级前的策略判，0.3 的策略里已经没有的验收通过、退回也是。不是重放的判权一律取
    最新一版。"""
    conn.row_factory = dict_row
    domain_id = _uuid(domain_id)
    current = _assignments(conn, ctx)
    version = getattr(ctx, "replay_contract_version", None)
    policy = conn.execute(
        """SELECT policy_revision_id, content FROM gov_activation_policies
            WHERE scope_id=%s AND domain_id=%s
              AND (%s::text IS NULL OR content->>'contract_version' IS NULL OR content->>'contract_version' = %s)
            ORDER BY policy_seq DESC LIMIT 1""", (ctx.scope_id, domain_id, version, version),
    ).fetchone()
    if policy is None or not isinstance(policy["content"], dict):
        raise GovernedError("FORBIDDEN")
    action_roles = policy["content"].get("action_roles", {})
    allowed = action_roles.get(action_type) if isinstance(action_roles, dict) else None
    if not isinstance(allowed, list) or not allowed or any(not isinstance(role, str) for role in allowed):
        raise GovernedError("FORBIDDEN")
    matches = [item for item in current if item["domain_id"] == domain_id and item["role"] in allowed]
    if not matches:
        raise GovernedError("FORBIDDEN")
    return matches


def object_row(conn: psycopg.Connection, ctx: AuthContext, object_id: str,
               lock: bool = False) -> dict[str, Any]:
    conn.row_factory = dict_row
    _assignments(conn, ctx)  # an actor with no current assignment remains a 403
    object_id = _uuid(object_id)
    suffix = " FOR UPDATE" if lock else ""
    row = conn.execute("SELECT * FROM gov_objects WHERE scope_id=%s AND object_id=%s" + suffix,
                       (ctx.scope_id, object_id)).fetchone()
    if row is None:
        raise GovernedError("NOT_FOUND")
    try:
        authorize_domain(conn, ctx, str(row["domain_id"]), "read")
    except GovernedError as exc:
        if exc.code == "FORBIDDEN":
            raise GovernedError("NOT_FOUND") from exc
        raise
    return jsonable(row)


def revision_row(conn: psycopg.Connection, ctx: AuthContext, object_id: str,
                 revision_id: str) -> dict[str, Any]:
    head = object_row(conn, ctx, object_id)
    revision_id = _uuid(revision_id)
    row = conn.execute(
        "SELECT * FROM gov_object_revisions WHERE scope_id=%s AND object_id=%s AND revision_id=%s",
        (ctx.scope_id, head["object_id"], revision_id),
    ).fetchone()
    if row is None:
        raise GovernedError("NOT_FOUND")
    return jsonable(row)


# Session GUCs the governed path declares.  Every governed call sets these
# transaction-locally, so COMMIT/ROLLBACK already clears them; the pool clears
# them again on return so a reused connection cannot carry an identity or a
# scope into the next caller even if some future path forgets the `local` flag.
_SESSION_GUCS = ("app.governed_scope_id", "app.runtime_write_capability",
                 "app.governed_credential_digest", "app.credential_claim", "app.structure_change_id")

_POOL_LOCK = threading.Lock()
_POOL: ConnectionPool | None = None
_POOL_KEY: tuple[str, int, int] | None = None


class DatabaseIdentityError(psycopg.OperationalError):
    """新连接连到的库或身份不是部署写定的那个：这条连接不给任何调用方用。"""


def check_identity(conn: psycopg.Connection) -> None:
    """新连接一连上就核 current_database()、current_user、session_user（ADR-0019 第 3 节）。

    期望值是部署写定的 DATABASE_EXPECTED_DBNAME、DATABASE_EXPECTED_USER，不从连接串里推；两个都不设就不核，
    本机与测试照旧。只设一个算配置错误。对不上就关掉这条连接再抛错：连接池把它当连接失败，请求拿不到连接，
    不会写进错的库。报错和日志只说哪一项不对，不带期望值和实际值。核完回滚，连接留在空闲状态。
    """
    database = os.environ.get("DATABASE_EXPECTED_DBNAME", "").strip()
    user = os.environ.get("DATABASE_EXPECTED_USER", "").strip()
    if not database and not user:
        return
    problem = None
    if not database or not user:
        problem = "not_configured"
    else:
        with conn.cursor(row_factory=tuple_row) as cursor:
            got = cursor.execute("SELECT current_database(), current_user, session_user").fetchone()
        conn.rollback()
        if got[0] != database:
            problem = "database"
        elif got[1] != user or got[2] != user:
            problem = "user"
    if problem is not None:
        observability.log("database_identity_mismatch", item=problem)
        conn.close()
        raise DatabaseIdentityError(f"DATABASE_IDENTITY_MISMATCH:{problem}")


def _reset(conn: psycopg.Connection) -> None:
    """Clear governance session state before the connection is reused."""
    conn.execute("SELECT " + ", ".join(f"set_config('{name}', '', false)"
                                       for name in _SESSION_GUCS))
    conn.commit()


def _pool_config() -> tuple[str, int, float, int]:
    """Pool sizing from the environment.  max_size 0 disables pooling.

    DATABASE_URL is read through env_value so DATABASE_URL_FILE works here too:
    the DSN carries the application password, and a secret file keeps it out of
    the container environment where `docker inspect` would expose it.
    """
    from memory_service_runtime.config import RuntimeConfigError, db_connect_timeout, env_value

    try:
        url = env_value("DATABASE_URL").strip()
    except RuntimeConfigError:
        url = ""
    try:
        connect_timeout = db_connect_timeout()
    except RuntimeConfigError:
        # Unusable like a missing DSN: a 503, not a silent fallback timeout.
        url, connect_timeout = "", 0
    try:
        max_size = int(os.environ.get("GOVERNED_POOL_MAX_SIZE", "10"))
        timeout = float(os.environ.get("GOVERNED_POOL_TIMEOUT_SECONDS", "10"))
    except ValueError:
        max_size, timeout = 10, 10.0
    return url, max(max_size, 0), max(timeout, 0.1), connect_timeout


def _pool(url: str, max_size: int, connect_timeout: int) -> ConnectionPool:
    """One bounded pool per process, rebuilt when the DSN, bound or connect timeout changes."""
    global _POOL, _POOL_KEY
    with _POOL_LOCK:
        if _POOL is not None and _POOL_KEY == (url, max_size, connect_timeout):
            return _POOL
        if _POOL is not None:
            _POOL.close()
            _POOL, _POOL_KEY = None, None
        pool = ConnectionPool(url, min_size=0, max_size=max_size, open=True,
                              configure=check_identity, reset=_reset,
                              kwargs={"row_factory": dict_row,
                                                    "connect_timeout": connect_timeout})
        _POOL, _POOL_KEY = pool, (url, max_size, connect_timeout)
        return pool


@atexit.register
def _close_pool() -> None:
    """Release pooled backends on SIGTERM so shutdown stays inside the grace period."""
    global _POOL, _POOL_KEY
    with _POOL_LOCK:
        if _POOL is not None:
            _POOL.close()
            _POOL, _POOL_KEY = None, None


def _timeouts() -> tuple[int, int]:
    """等锁与单条语句的上限（毫秒），可由环境变量调整；0 表示不设上限。"""
    try:
        lock = int(os.environ.get("GOVERNED_LOCK_TIMEOUT_MS", "5000"))
        statement = int(os.environ.get("GOVERNED_STATEMENT_TIMEOUT_MS", "30000"))
    except ValueError:
        lock, statement = 5000, 30000
    return max(lock, 0), max(statement, 0)


def acquire_fence(conn: psycopg.Connection, query: str, params: tuple) -> dict[str, Any] | None:
    """取 scope 栅栏（FOR UPDATE 那一条语句），整体受 GOVERNED_LOCK_TIMEOUT_MS 约束。

    lock_timeout 按每次取锁计：排在别人后面时要先等元组锁、再等持锁事务，最多两倍。
    这条语句另用 statement_timeout 限在同一上限内，之后恢复平常的语句上限；起止记进 FENCE，运行记录的等锁耗时由它算。
    """
    lock, statement = _timeouts()
    if lock:
        conn.execute("SELECT set_config('statement_timeout', %s, true)", (f"{lock}ms",))
    waited = time.perf_counter()
    FENCE.set((waited, None))
    row = conn.execute(query, params).fetchone()
    FENCE.set((waited, time.perf_counter()))
    if lock:
        conn.execute("SELECT set_config('statement_timeout', %s, true)", (f"{statement}ms",))
    return row


def record_action(receipt: dict[str, Any], *, replayed: bool) -> dict[str, Any]:
    """记下本事务提交的动作（类型、回执、效果任务），事务提交后随运行记录写出；不含请求内容。开了追踪的另记回执里的对象
    版本（只有 id 与版本），给事务节点的 output。"""
    ACTION.set({"action_type": receipt["action_type"], "receipt_id": receipt["receipt_id"],
                "effect_task_ids": receipt.get("effect_task_ids") or [], "replayed": replayed})
    if tracing.NOTED.get() is not None:
        VERSIONS.set([{"object_id": item.get("object_id"), "object_version": item.get("object_version")}
                      for item in receipt.get("object_versions") or [] if isinstance(item, dict)])
    return receipt


def record_intent(action_type: str, target: Any = None, expected_versions: Any = ()) -> None:
    """记下本事务要做的动作：类型，主体对象与写入带的 expected_version（target 有 object_id、expected_version），依赖的
    expected_versions。只给开了追踪的请求用（事务节点的 input），不进运行记录；没开时什么都不记。一个事务里记了几次的
    取最后一次（prepare 之后又按改过的命令 prepare 一次的那种）。"""
    if tracing.NOTED.get() is None:
        return
    intent: dict[str, Any] = {"action_type": action_type}
    if target is not None:
        intent.update(object_id=target.object_id, expected_version=target.expected_version)
    if expected_versions:
        intent["expected_versions"] = [{"object_id": item.object_id, "expected_version": item.expected_version}
                                       for item in expected_versions]
    INTENT.set(intent)


def set_timeouts(conn: psycopg.Connection) -> None:
    """事务内生效：等 scope 栅栏（或任何锁）、执行单条语句超过上限，都由数据库中止。"""
    lock, statement = _timeouts()
    conn.execute("SELECT set_config('lock_timeout', %s, true), set_config('statement_timeout', %s, true)",
                 (f"{lock}ms", f"{statement}ms"))


def _record_credential_usage(conn: psycopg.Connection, token: str) -> None:
    """业务事务已结束；只按本凭证摘要采样，每分钟至多写一次，不取 scope 栅栏。"""
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    try:
        with conn.transaction():
            conn.execute("SELECT set_config('lock_timeout', '100ms', true),"
                         " set_config('statement_timeout', '1000ms', true)")
            set_write_capability(conn)
            conn.execute("SELECT set_config('app.governed_credential_digest', %s, true)", (digest,))
            conn.execute(
                """UPDATE gov_credentials SET last_used_at=clock_timestamp(), last_used_client=%s
                   WHERE credential_digest=%s AND revoked_at IS NULL
                     AND (expires_at IS NULL OR expires_at > clock_timestamp())
                     AND (last_used_at IS NULL OR last_used_at <= clock_timestamp()-interval '1 minute')""",
                (observability.USER_AGENT.get(), digest))
    except psycopg.Error as exc:
        # 不打印异常正文：它可能含 SQL、参数或连接串。下次认证成功会再次尝试。
        observability.log("credential_usage_failed", error=exc.__class__.__name__)


def _busy(waited_seconds: float) -> GovernedError:
    """排队等了一个上限还没轮到：Retry-After 取这个上限，更早再来只会重新排进同一个队。上限关掉（0）时用登记的默认值。"""
    return GovernedError("SERVICE_BUSY", retry_after=max(1, math.ceil(waited_seconds)) if waited_seconds else None)


def _unavailable() -> GovernedError:
    return GovernedError("EVIDENCE_UNAVAILABLE", "The governed database is unavailable.")


def _pool_saturated(pool: ConnectionPool, refused_before: int) -> bool:
    """借不到连接是池里的连接都借出去了（忙），还是数据库连不上（不可用）？

    PoolTimeout 两种都是：连不上时 psycopg_pool 在后台重试、只记日志，借连接照样以 PoolTimeout 超时，
    异常类型分不出来。所以看池：池已满额，且这段等待里没有新增的连接失败，才是别的请求占着。
    """
    stats = pool.get_stats()
    return stats["pool_size"] >= stats["pool_max"] and stats.get("connections_errors", 0) == refused_before


@contextmanager
def _governed(conn: psycopg.Connection, token: str,
              pool_wait_ms: float) -> Iterator[tuple[psycopg.Connection, AuthContext]]:
    """一个治理事务：设超时、认证并拿 scope 栅栏；超时是可重试的 503（SERVICE_BUSY）；结束后记一行运行记录。
    开了 runtime-api 追踪的请求另取表汇总：事务开头、事务体（含认证）结束后各取一次本后端的表计数，相减（见
    tracing.table_counts）；两次都还在这个事务里、各包一个 savepoint，不提交、不换连接。没开时一条都不多查。"""
    FENCE.set(None)
    ACTION.set(None)
    INTENT.set(None)
    VERSIONS.set(None)
    started, scope_id, outcome, ctx, tables = time.perf_counter(), None, "error", None, None
    try:
        with conn.transaction():
            set_timeouts(conn)
            before = tracing.table_counts(conn)
            try:
                ctx = authenticate(conn, token)
                scope_id = ctx.scope_id
                yield conn, ctx
            except (psycopg.errors.LockNotAvailable, psycopg.errors.QueryCanceled) as exc:
                # Both are the limits set_timeouts installed. acquire_fence also caps the fence statement's
                # statement_timeout at the lock limit, so a queued fence wait can surface as either one.
                raise _busy(_timeouts()[0] / 1000) from exc
            finally:
                tables = tracing.tables_since(conn, before)
        outcome = "committed"
    except GovernedError as exc:
        outcome = exc.code
        raise
    finally:
        ended, fence = time.perf_counter(), FENCE.get()
        action = ACTION.get() if outcome == "committed" else None
        locked = None if fence is None or fence[1] is None else round((fence[1] - fence[0]) * 1000, 1)
        line = {"scope_id": scope_id, "pool_wait_ms": round(pool_wait_ms, 1), "lock_wait_ms": locked,
                "held_ms": round((ended - started) * 1000, 1), "outcome": outcome, **(action or {})}
        observability.log("governed_transaction", **line)
        # 开了 runtime-api 追踪的请求：这一行连同时间点（等连接从入口时刻按 pool_wait_ms 推回）留到请求结束时，记下的请求
        # 发成一棵树（没开时什么都不做）。
        tracing.note(line, ctx, pool=(started - pool_wait_ms / 1000, started), fence=fence, end=ended,
                     intent=INTENT.get(), versions=VERSIONS.get() if outcome == "committed" else None, tables=tables)
        if scope_id is not None:
            _record_credential_usage(conn, token)


def _refused(error: GovernedError, pool_wait_ms: float) -> GovernedError:
    """没拿到连接（池满、库连不上）：没有事务、不记运行记录；开了 runtime-api 追踪的请求另记一个失败的事务，只有错误码和
    等连接耗时，时间点只有等连接（没开时什么都不做）。"""
    now = time.perf_counter()
    tracing.note({"scope_id": None, "pool_wait_ms": round(pool_wait_ms, 1), "outcome": error.code}, None,
                 pool=(now - pool_wait_ms / 1000, now))
    return error


@contextmanager
def transaction(token: str) -> Iterator[tuple[psycopg.Connection, AuthContext]]:
    url, max_size, timeout, connect_timeout = _pool_config()
    if not url:
        raise _refused(_unavailable(), 0.0)
    if max_size == 0:
        with psycopg.connect(url, row_factory=dict_row, connect_timeout=connect_timeout) as conn:
            with _governed(conn, token, 0.0) as bound:
                yield bound
        return
    pool = _pool(url, max_size, connect_timeout)
    with ExitStack() as stack:
        refused_before = pool.get_stats().get("connections_errors", 0)
        started = time.perf_counter()
        try:
            conn = stack.enter_context(pool.connection(timeout=timeout))
        except PoolTimeout as exc:
            raise _refused(_busy(timeout) if _pool_saturated(pool, refused_before) else _unavailable(),
                           (time.perf_counter() - started) * 1000) from exc
        except psycopg.OperationalError as exc:
            raise _refused(_unavailable(), (time.perf_counter() - started) * 1000) from exc
        with _governed(conn, token, (time.perf_counter() - started) * 1000) as bound:
            yield bound
