from pathlib import Path


def test_config_is_disabled_by_default_and_reloads_after_edits(tmp_path, caplog):
    from mate_mcp.config import ConfigLoader

    path = tmp_path / "config.toml"
    loader = ConfigLoader(tmp_path)
    assert not loader.read().enabled
    path.write_text('enabled=true\nallowed_hosts=["mate.test"]\n[limits]\nrequests_per_minute=7\n')
    cfg = loader.read()
    assert cfg.enabled and cfg.allowed_hosts == {"mate.test"} and cfg.requests_per_minute == 7
    path.write_text('enabled=true\nallowed_hosts=["mate.test"]\nprobe=true\n[limits]\nrequests_per_minute=2\n')
    cfg = loader.read()
    assert cfg.probe and cfg.requests_per_minute == 2
    path.write_text('enabled=true\nallowed_hosts="private value"\n')
    assert not loader.read().enabled
    assert "allowed_hosts" in caplog.text and "private value" not in caplog.text
    path.unlink()
    assert not loader.read().enabled


def test_example_config_and_policy_switches(tmp_path):
    import pytest

    from mate_mcp.config import ConfigLoader, require_scope
    from mate_mcp.results import ToolError

    data = Path(__file__).resolve().parents[1] / "config.example.toml"
    (tmp_path / "config.toml").write_bytes(data.read_bytes())
    cfg = ConfigLoader(tmp_path).read()
    assert not cfg.enabled and "send_command.unlock" in cfg.confirm
    for scope in ("control", "admin"):
        with pytest.raises(ToolError, match="forbidden"):
            require_scope(cfg, {scope}, scope)
    require_scope(cfg, {"read", "edit"}, "read")
    require_scope(cfg, {"read", "edit"}, "edit")
    with pytest.raises(ToolError, match="forbidden"):
        require_scope(cfg, {"edit"}, "read")
