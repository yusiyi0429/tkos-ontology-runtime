"""Anonymous invitation claims through a single constrained database entry point."""
from __future__ import annotations

import hashlib
import secrets

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import PoolTimeout

from . import db
from .errors import GovernedError


def claim(invite_code: str, requester: str) -> dict:
    token = secrets.token_urlsafe(48)
    digests = tuple(hashlib.sha256(value.encode()).hexdigest() for value in (invite_code, token, requester))
    url, max_size, timeout, connect_timeout = db._pool_config()
    if not url:
        raise GovernedError("EVIDENCE_UNAVAILABLE", "Credential claim is unavailable.")
    try:
        connection = (db._pool(url, max_size, connect_timeout).connection(timeout=timeout) if max_size
                      else psycopg.connect(url, row_factory=dict_row, connect_timeout=connect_timeout))
        with connection as conn, conn.transaction():
            db.set_timeouts(conn)
            result = conn.execute("SELECT public.gov_claim_credential(%s,%s,%s) AS result", digests).fetchone()["result"]
        # Commit even a rejected guess, so its rate-limit attempt is durable.
    except (psycopg.Error, PoolTimeout):
        raise GovernedError("EVIDENCE_UNAVAILABLE", "Credential claim is unavailable.") from None
    return result if "error" in result else {**result, "token": token}
