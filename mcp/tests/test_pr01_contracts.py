import hashlib
import re
from pathlib import Path
from types import SimpleNamespace

import pytest


def test_catalog_matches_the_spec_in_both_directions():
    from mate_mcp.catalog import CATALOG, OPERATIONS

    spec = Path(__file__).resolve().parents[2] / "docs/mcp/DEVELOPMENT-SPEC.md"
    expected = {}
    for name, scope, actions, owner in re.findall(
        r"^\| `(?P<name>mate_\w+)` \| (.+?) \| (.+?) \| (\d\d) \|$",
        spec.read_text(), re.M,
    ):
        actions = re.sub(r"\([^)]*\)", "", actions.split(";", 1)[0])
        expected[name] = (scope.split(",", 1)[0].strip("`"), tuple(re.findall(r"`(\w+)`", actions)), owner)
    assert len(expected) == 35
    assert {tool.name: (tool.scope, tool.actions, tool.owner) for tool in CATALOG.values()} == expected
    assert [t.name for t in CATALOG.values() if t.implemented] == ["mate_list_vehicles"]
    assert len(OPERATIONS) == sum(max(1, len(t.actions)) for t in CATALOG.values())
    assert OPERATIONS["update_settings.integration_destination"].scope == "admin"
    assert OPERATIONS["update_wallbox.set_connection"].confirmation
    assert not OPERATIONS["admin.diagnostics"].confirmation


@pytest.mark.parametrize("receipt,expected", [
    ("confirmed", "confirmed"), ("accepted", "accepted_unconfirmed"),
    ("accepted_untracked", "accepted_unconfirmed"), ("unconfirmed", "accepted_unconfirmed"),
    ("rejected", "refused"), ("unknown", "unknown"), ("future", "unknown"), (None, "unknown"),
])
def test_receipt_projection_never_returns_the_provider_payload(receipt, expected):
    from mate_mcp.results import receipt_result

    source = None if receipt is None else SimpleNamespace(outcome=receipt, api_code=40, raw="private")
    assert receipt_result(source) == {"outcome": expected, **({"code": 40} if receipt == "rejected" else {})}


def test_result_error_and_demo_contract():
    from mate_mcp.results import Error, Outcome, ToolError, demo_success, not_sent

    assert {member.value for member in Error} == {
        "invalid_argument", "forbidden", "not_found", "not_ready", "unsupported_capability",
        "integration_unavailable", "conflict", "rate_limited",
    }
    assert {member.value for member in Outcome} == {
        "done", "confirmed", "accepted_unconfirmed", "refused", "not_sent", "unknown",
        "confirmation_required", "cancelled",
    }
    assert ToolError(Error.FORBIDDEN).details == {"code": "forbidden"}
    assert not_sent("cooldown", retry_in=2) == {"outcome": "not_sent", "reason": "cooldown", "retry_in": 2}
    assert demo_success() == {"outcome": "done", "demo": True}
    assert demo_success(command=True) == {"outcome": "confirmed", "demo": True}


def test_fingerprint_canonical_serialization():
    from mate_mcp.fingerprint import fingerprint

    payload = {"é": {"z": False, "a": [1, 2]}, "b": None}
    expected = hashlib.sha256('{"b":null,"é":{"a":[1,2],"z":false}}'.encode()).hexdigest()
    assert fingerprint(payload) == expected == fingerprint({"b": None, "é": {"a": [1, 2], "z": False}})
    assert expected != fingerprint({**payload, "b": 0})
    with pytest.raises(ValueError):
        fingerprint(float("nan"))
