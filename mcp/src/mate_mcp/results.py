from enum import StrEnum
from typing import Literal


class Error(StrEnum):
    INVALID_ARGUMENT = "invalid_argument"
    FORBIDDEN = "forbidden"
    NOT_FOUND = "not_found"
    NOT_READY = "not_ready"
    UNSUPPORTED_CAPABILITY = "unsupported_capability"
    INTEGRATION_UNAVAILABLE = "integration_unavailable"
    CONFLICT = "conflict"
    RATE_LIMITED = "rate_limited"


class Outcome(StrEnum):
    DONE = "done"
    CONFIRMED = "confirmed"
    ACCEPTED_UNCONFIRMED = "accepted_unconfirmed"
    REFUSED = "refused"
    NOT_SENT = "not_sent"
    UNKNOWN = "unknown"
    CONFIRMATION_REQUIRED = "confirmation_required"
    CANCELLED = "cancelled"


class ToolError(Exception):
    def __init__(self, code: Error, *, retry_in: int | None = None):
        super().__init__(code.value)
        self.details = {"code": code.value}
        if code is Error.RATE_LIMITED and retry_in is not None:
            self.details["retry_in"] = retry_in


_RECEIPTS = {
    "confirmed": Outcome.CONFIRMED,
    "accepted": Outcome.ACCEPTED_UNCONFIRMED,
    "accepted_untracked": Outcome.ACCEPTED_UNCONFIRMED,
    "unconfirmed": Outcome.ACCEPTED_UNCONFIRMED,
    "rejected": Outcome.REFUSED,
    "unknown": Outcome.UNKNOWN,
}


def receipt_result(receipt):
    name = getattr(receipt, "outcome", None)
    outcome = _RECEIPTS.get(name, Outcome.UNKNOWN) if isinstance(name, str) else Outcome.UNKNOWN
    result = {"outcome": outcome.value}
    if outcome is Outcome.REFUSED:
        code = getattr(receipt, "api_code", None)
        if type(code) is int and -2**31 <= code < 2**31:
            result["code"] = code
    return result


def not_sent(reason: Literal["cooldown", "driving", "no_pin", "contract"], *, retry_in: int | None = None):
    if reason not in {"cooldown", "driving", "no_pin", "contract"}:
        raise ValueError("unsupported not_sent reason")
    result = {"outcome": Outcome.NOT_SENT.value, "reason": reason}
    if reason == "cooldown" and retry_in is not None:
        result["retry_in"] = retry_in
    return result


def demo_success(*, command=False):
    """Use only after the caller has passed all authorization and Mate guards."""
    return {"outcome": (Outcome.CONFIRMED if command else Outcome.DONE).value, "demo": True}
