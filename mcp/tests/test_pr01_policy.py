import pytest
from starlette.datastructures import Headers


def test_direct_peer_controls_forwarded_address_and_origin():
    from mate_mcp.auth import origin_allowed, source_address
    from mate_mcp.config import Config

    cfg = Config(enabled=True, allowed_hosts=frozenset({"mate.test"}), trusted_proxies=frozenset({"127.0.0.1"}))
    headers = Headers({"host": "MATE.test:4000", "origin": "https://mate.test", "x-forwarded-for": "192.0.2.1, 198.51.100.2"})
    assert origin_allowed(cfg, headers)
    assert source_address(cfg, headers, ("127.0.0.1", 1234)) == "198.51.100.2"
    assert source_address(cfg, headers, ("203.0.113.1", 1234)) == "203.0.113.1"
    assert not origin_allowed(cfg, Headers({"host": "mate.test", "origin": "null"}))
    assert not origin_allowed(cfg, Headers({"host": "mate.test", "origin": "https://other.test"}))
    assert not origin_allowed(cfg, Headers(raw=[(b"host", b"mate.test"), (b"host", b"mate.test")]))
    assert origin_allowed(cfg, Headers({"host": "mate.test"}))


def test_rate_budget_counts_held_slots_across_windows_and_charges_use_once():
    from mate_mcp.admission import Budget
    from mate_mcp.results import ToolError

    budget = Budget(now=0)
    budget.charge(2, now=0)
    reservation = budget.reserve(2, now=1)
    with pytest.raises(ToolError, match="rate_limited"):
        budget.charge(2, now=2)
    budget.charge(2, now=65)
    budget.use(reservation, 2, now=66)
    with pytest.raises(ToolError, match="rate_limited"):
        budget.charge(2, now=66)
    with pytest.raises(KeyError):
        budget.use(reservation, 2, now=66)
    assert budget.reserve(2, now=120) is not None


def test_releasing_a_continuation_does_not_consume_a_request_slot():
    from mate_mcp.admission import Budget

    budget = Budget(now=0)
    reservation = budget.reserve(1, now=0)
    budget.release(reservation)
    budget.charge(1, now=1)


def test_post_ids_have_an_explicit_namespace_and_canonical_key():
    from mate_mcp.admission import post_key

    assert post_key(17) == post_key("17") == "17"
    assert post_key("caller-17") == "caller-17"
    for value in (True, None, 2.5, "", "spaces are not IDs"):
        with pytest.raises(ValueError):
            post_key(value)
