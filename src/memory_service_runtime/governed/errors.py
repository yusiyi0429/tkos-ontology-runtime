"""Public errors whose messages never expose SQL, credentials or provider responses."""
from __future__ import annotations

from dataclasses import dataclass

_STATUS = {
    "UNAUTHENTICATED": 401,
    "FORBIDDEN": 403,
    "READ_ONLY_CREDENTIAL": 403,
    "NOT_FOUND": 404,
    "VERSION_CONFLICT": 409,
    "IDEMPOTENCY_CONFLICT": 409,
    "INVALID_STATE": 409,
    "REVIEW_DEADLINE_PASSED": 409,
    "DEPENDENCY_MISSING": 409,
    "STALE_DEPENDENCY": 409,
    "INVALID_REQUEST": 422,
    "EVIDENCE_UNAVAILABLE": 503,
    "SERVICE_BUSY": 503,
    "PROTOCOL_UPGRADE_REQUIRED": 409,
    "PROTOCOL_NOT_SUPPORTED": 409,
    "METHOD_PROFILE_UNSUPPORTED": 409,
    "ACTION_NOT_SUPPORTED_FOR_PROTOCOL": 409,
    "PROFILE_CONTENT_CONFLICT": 409,
    "PROTOCOL_POLICY_MISSING": 409,
    "PROTOCOL_BINDING_MISSING": 409,
    "PROTOCOL_BINDING_CONFLICT": 409,
    "PROTOCOL_WRITE_DISABLED": 409,
    "COMPOSITION_INPUT_CHANGED": 409,
    "COMPOSITION_NOT_READY": 409,
    "CONFIRMATION_INCOMPLETE": 409,
    "EXECUTION_AUTHORITY_EXPIRED": 409,
    "ACCEPTANCE_APPOINTMENT_EXPIRED": 409,
    "STRUCTURE_NOT_MANAGED": 409,
}

_MESSAGES = {
    "UNAUTHENTICATED": "A valid bearer credential is required.",
    "FORBIDDEN": "Current authority does not permit this operation.",
    "READ_ONLY_CREDENTIAL": "This credential is read-only; writing needs a full-access credential.",
    "NOT_FOUND": "The requested record is unavailable.",
    "VERSION_CONFLICT": "An object version has changed.",
    "IDEMPOTENCY_CONFLICT": "The idempotency key identifies a different request.",
    "INVALID_STATE": "The current state does not permit this operation.",
    "DEPENDENCY_MISSING": "A required dependency version is missing.",
    "STALE_DEPENDENCY": "A referenced dependency is no longer effective.",
    "INVALID_REQUEST": "The request does not satisfy the command schema.",
    "EVIDENCE_UNAVAILABLE": "Required evidence could not be verified.",
    "SERVICE_BUSY": "The service is busy and committed nothing; retry later as the retry field says.",
    "PROTOCOL_UPGRADE_REQUIRED": "The target is registered under a newer protocol; the request must declare that contract version.",
    "PROTOCOL_NOT_SUPPORTED": "The declared or registered protocol is not supported here.",
    "METHOD_PROFILE_UNSUPPORTED": "The bound method profile is not installed or not supported.",
    "ACTION_NOT_SUPPORTED_FOR_PROTOCOL": "This action has no handler for the object's registered protocol.",
    "PROFILE_CONTENT_CONFLICT": "The same profile id and revision were installed with different content.",
    "PROTOCOL_POLICY_MISSING": "No server-side protocol policy registers this creation scope.",
    "PROTOCOL_BINDING_MISSING": "The object has no server-side protocol registration.",
    "PROTOCOL_BINDING_CONFLICT": "A referenced object is registered under a conflicting protocol.",
    "PROTOCOL_WRITE_DISABLED": "Protocol writes are disabled by the current server-side registry.",
    "COMPOSITION_INPUT_CHANGED": "Composition inputs or versions do not match the candidate manifest.",
    "COMPOSITION_NOT_READY": "Composition is not yet ready to confirm or activate.",
    "CONFIRMATION_INCOMPLETE": "Composition confirmation set is not complete.",
    "EXECUTION_AUTHORITY_EXPIRED": "The execution authority window has expired.",
    "ACCEPTANCE_APPOINTMENT_EXPIRED": "The acceptance appointment window has expired.",
    "STRUCTURE_NOT_MANAGED": "This scope has no structure policy; its roster is not written by the structure core.",
}


@dataclass(frozen=True)
class Retry:
    """How a caller retries a failure that committed nothing.

    A code listed in RETRY answers with a Retry-After header, and its body repeats the interval and
    these two sentences, so a client that never read the docs still learns what to do.
    """
    after_seconds: int  # used when the raiser has no better figure
    read: str
    write: str


RETRY = {
    # 5 is the default GOVERNED_LOCK_TIMEOUT_MS: the caller already waited that long behind the same queue.
    "SERVICE_BUSY": Retry(
        after_seconds=5,
        read="Retry the same request after retry_after_seconds.",
        write="Replay the same command, with its original idempotency_key, after retry_after_seconds.",
    ),
}


class GovernedError(Exception):
    def __init__(self, code: str, message: str = "", status: int | None = None, retry_after: int | None = None):
        self.code = code
        self.message = message or _MESSAGES.get(code, "The governed operation failed.")
        self.status = status if status is not None else _STATUS.get(code, 500)
        self.status_code = self.status
        retry = RETRY.get(code)
        self.retry_after = (retry.after_seconds if retry_after is None else retry_after) if retry else None
        super().__init__(self.message)

    def body(self) -> dict:
        error = {"code": self.code, "message": self.message}
        if self.retry_after is not None:
            retry = RETRY[self.code]
            error.update(retryable=True, retry_after_seconds=self.retry_after,
                         retry={"read": retry.read, "write": retry.write})
        return {"error": error}

    def headers(self) -> dict[str, str]:
        headers = {"Cache-Control": "no-store"}
        if self.retry_after is not None:
            headers["Retry-After"] = str(self.retry_after)
        return headers
