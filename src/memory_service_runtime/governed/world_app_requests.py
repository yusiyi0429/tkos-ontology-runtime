"""Append-only personal work items; business execution remains in the governed adapters."""
from uuid import uuid4

from psycopg.types.json import Jsonb

from . import db, list_query
from .errors import GovernedError


ENDPOINT = "world_app_work_items"


def view(row):
    return db.jsonable({"item_id": row["item_id"], "version": row["version"], "kind": row["kind"],
                       "status": row["status"], "title": row["title"],
                       "binding": {"scope_id": row["scope_id"], "principal_id": row["principal_id"]},
                       "created_at": row["created_at"], "recorded_at": row["recorded_at"], **row["payload"]})


def get(conn, ctx, item_id, version=None):
    row = conn.execute(
        """SELECT * FROM gov_world_app_work_items
           WHERE scope_id=%s AND principal_id=%s AND item_id=%s
             AND (%s::int IS NULL OR version=%s::int)
           ORDER BY version DESC LIMIT 1""", (ctx.scope_id, ctx.principal_id, item_id, version, version)).fetchone()
    if row is None:
        raise GovernedError("NOT_FOUND")
    return row


def append(conn, ctx, current, expected_version, status, payload, kind=None):
    if current["version"] != expected_version:
        raise GovernedError("VERSION_CONFLICT", "The saved work item changed; read it again before deciding.")
    return conn.execute(
        """INSERT INTO gov_world_app_work_items
           (scope_id,principal_id,item_id,version,idempotency_key,kind,status,title,payload,created_at)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
        (ctx.scope_id, ctx.principal_id, current["item_id"], current["version"] + 1, current["idempotency_key"],
         kind or current["kind"], status, current["title"], Jsonb(payload),
         current["created_at"])).fetchone()


def initial(conn, ctx, key):
    return conn.execute(
        """SELECT * FROM gov_world_app_work_items
           WHERE scope_id=%s AND principal_id=%s AND idempotency_key=%s AND version=1""",
        (ctx.scope_id, ctx.principal_id, key)).fetchone()


def create(conn, ctx, key, title, payload, kind):
    existing = initial(conn, ctx, key)
    if existing:
        if existing["title"] != title or existing["payload"] != payload:
            raise GovernedError("IDEMPOTENCY_CONFLICT")
        return get(conn, ctx, existing["item_id"])
    status = "prepared" if payload["request"] else "pending"
    return conn.execute(
        """INSERT INTO gov_world_app_work_items
           (scope_id,principal_id,item_id,version,idempotency_key,kind,status,title,payload)
           VALUES (%s,%s,%s,1,%s,%s,%s,%s,%s) RETURNING *""",
        (ctx.scope_id, ctx.principal_id, str(uuid4()), key, kind, status, title, Jsonb(payload))).fetchone()


def listing(conn, ctx, limit, cursor):
    key = list_query.decode_cursor(cursor, ENDPOINT, ctx, {})
    if key is not None:
        if len(key) != 1:
            raise GovernedError("INVALID_REQUEST", "The supplied cursor is not valid for this read.", status=422)
        key = list_query.key_uuid(key[0])
    rows = conn.execute(
        """WITH latest AS (
             SELECT DISTINCT ON (item_id) * FROM gov_world_app_work_items
             WHERE scope_id=%s AND principal_id=%s ORDER BY item_id,version DESC
           ) SELECT * FROM latest WHERE (%s::uuid IS NULL OR item_id>%s::uuid)
           ORDER BY item_id LIMIT %s""", (ctx.scope_id, ctx.principal_id, key, key, limit + 1)).fetchall()
    more, rows = len(rows) > limit, rows[:limit]
    return {"items": [view(row) for row in rows], "next_cursor": list_query.encode_cursor(
        ENDPOINT, ctx, {}, [str(rows[-1]["item_id"])]) if more and rows else None}
