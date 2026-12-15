import ipaddress
from contextlib import nullcontext
import re
import time

from .catalog import OPERATIONS
from .results import Error, Outcome
from .store import Store
from .tokens import Principal


_OPAQUE_TARGET = re.compile(r"v_[a-f0-9]{32}\Z")


def audit_auth_failure(store: Store, source_ip: str | None, *, access=False) -> None:
    if source_ip is not None:
        source_ip = str(ipaddress.ip_address(source_ip))
    with store.connect() as db:
        db.execute("INSERT INTO audit (at, source_ip, summary, outcome) VALUES (?, ?, ?, ?)",
                   (int(time.time()), source_ip, "Access authentication failed" if access else "bearer authentication failed", "unauthorized"))


def audit_operation(store: Store, principal: Principal, operation: str, outcome: Outcome | Error, *,
                    target: str | None = None, mate_log_id: int | None = None,
                    db=None, event: str = "operation") -> None:
    """Record catalog metadata, never caller-provided summary text or inputs."""
    if operation not in OPERATIONS or not isinstance(outcome, (Outcome, Error)):
        raise ValueError("invalid audit operation or outcome")
    if target is not None and target != "instance" and not _OPAQUE_TARGET.fullmatch(target):
        raise ValueError("invalid audit target")
    if event not in {"operation", "request", "accept", "decline", "cancel", "token_use", "no_start"}:
        raise ValueError("invalid audit event")
    values = (int(time.time()), principal.agent, target, operation, operation, outcome.value, mate_log_id)
    with (store.connect() if db is None else nullcontext(db)) as db:
        if event == "operation":
            db.execute("""
                INSERT INTO audit (at, agent, target, operation, summary, outcome, mate_log_id)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, values)
        else:
            db.execute("""
                INSERT INTO audit (at, agent, target, operation, summary, outcome, mate_log_id, event)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (*values, event))
