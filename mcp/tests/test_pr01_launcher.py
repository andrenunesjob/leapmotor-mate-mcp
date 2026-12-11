import json
import os
import re
import runpy
import signal
import site
import socket
import sqlite3
import subprocess
import sys
import time
import traceback
from email.message import Message
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest

from test_pr01_transport import _handshake


ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("stopping", [False, True], ids=["poller-relaunch", "external-stop"])
@pytest.mark.parametrize("failure", ["already-exited", "already-killed", "cleanup-failed", "reap-timeout"])
def test_supervisor_reports_non_graceful_web_exit_without_relaunch(failure, stopping, monkeypatch, tmp_path):
    launcher = runpy.run_path(str(ROOT / "mcp/supervisor.py"))
    supervisor = launcher["Supervisor"]()
    web = Mock(pid=101)
    poller = Mock(pid=102)
    poller.poll.return_value = poller.wait.return_value = 42
    exited_status = {"already-exited": 70, "already-killed": -signal.SIGKILL}.get(failure)
    web.poll.return_value = exited_status
    if failure == "reap-timeout":
        web.wait.side_effect = [subprocess.TimeoutExpired("web", 12), -signal.SIGKILL]
    else:
        web.wait.return_value = 70 if exited_status is None else exited_status

    cycles = 0

    def cycle(_):
        nonlocal cycles
        cycles += 1
        assert cycles == 1, "web was relaunched after nongraceful exit"
        supervisor.children.update(poller=poller, web=web)
        if stopping:
            supervisor.stop()
        return supervisor.wait_first()[1]

    monkeypatch.setattr(supervisor, "cycle", cycle)
    monkeypatch.setenv("DB_PATH", str(tmp_path / "mate.db"))
    assert supervisor.run() == 70
    assert not supervisor.children
    assert web.terminate.called == (exited_status is None)
    assert web.kill.called == (failure == "reap-timeout")


def test_supervisor_preserves_first_web_exit_status(monkeypatch):
    launcher = runpy.run_path(str(ROOT / "mcp/supervisor.py"))
    supervisor = launcher["Supervisor"]()
    web = Mock(pid=101)
    web.poll.return_value = web.wait.return_value = 3

    def cycle(_):
        supervisor.children["web"] = web
        return supervisor.wait_first()[1]

    monkeypatch.setattr(supervisor, "cycle", cycle)
    assert supervisor.run() == 3
    web.terminate.assert_not_called()


@pytest.fixture(scope="module")
def child_fixture():
    assert sys.prefix != sys.base_prefix, "Run the launcher tests in a dedicated virtual environment"
    pth = Path(site.getsitepackages()[0]) / "mate-pr01-fixture.pth"
    with pth.open("x") as output:
        output.write(str(ROOT / "mcp/tests/fakes") + "\n")
    try:
        yield
    finally:
        pth.unlink()


def _wait(predicate):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    pytest.fail("condition did not become true before the launcher test deadline")


@pytest.mark.parametrize("mode", ["external-stop", "poller-relaunch", "concurrent-stop", "browser-relaunch"])
def test_supervisor_reaps_web_after_one_sdk_cleanup(mode, child_fixture, tmp_path):
    from mate_mcp.store import Store
    from mate_mcp.tokens import create_token

    mcp_dir = tmp_path / "mcp"
    store = Store(mcp_dir)
    _, secret = create_token(store, "launcher-fixture", {"read"})
    (mcp_dir / "config.toml").write_text('enabled=true\nallowed_hosts=["127.0.0.1"]\n')
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    log_path = tmp_path / "launcher.log"
    demo = mode == "external-stop"
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "DB_PATH": str(tmp_path / "mate.db"),
           "CERT_DIR": str(tmp_path / "certs"), "DATA_CERT_DIR": str(tmp_path / "certs"),
           "WEB_PORT": str(port), "MATE_DESKTOP": "1", "MATE_MCP_DIR": str(mcp_dir),
           "MATE_TEST_FIXTURE_ROOT": str(ROOT / "tests"), "MATE_TEST_PROCESS_CONTROLS": str(tmp_path),
           "MATE_TEST_IMAGE_FIXTURES": "1", "MATE_TEST_HA_INGRESS": "1", "SUPERVISOR_TOKEN": "offline-fixture",
           "FORWARDED_ALLOW_IPS": "127.0.0.2", "PYTHONUNBUFFERED": "1"}
    if demo:
        env["MATE_DEMO"] = "1"
    preflight = subprocess.run([sys.executable, "-c", "pass"], env=env, capture_output=True, timeout=5, text=True)
    assert preflight.returncode == 0 and "fixture-ready pid=" in preflight.stderr
    with log_path.open("w") as log:
        child = subprocess.Popen([sys.executable, str(ROOT / "mcp/supervisor.py"), "1" if demo else ""],
                                 env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            _wait(lambda: "Application startup complete." in log_path.read_text() or child.poll() is not None)
            assert child.poll() is None, log_path.read_text()
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=5, trust_env=False) as client:
                assert client.get("/healthz").status_code == 200
                if mode == "browser-relaunch":
                    runpy.run_path(str(ROOT / "mcp/scripts/image-check-companion.py"))["ingress"](port)
                    assert client.post("/api/demo/enable", headers={"Origin": str(client.base_url).rstrip("/")}).json() == {
                        "ok": True, "restarting": True,
                    }
                    _wait(lambda: log_path.read_text().count("Application startup complete.") == 2)
                    assert client.get("/api/demo/status").json() == {"demo": True}
                    with sqlite3.connect(f"file:{tmp_path / 'demo.db'}?mode=ro", uri=True) as db:
                        trip_id, = db.execute("SELECT id FROM trips WHERE vehicle_id=1 ORDER BY id DESC LIMIT 1").fetchone()
                        note = "Synthetic image check"
                        assert client.post(f"/api/trips/{trip_id}/note", data={"note": note}).status_code == 200
                        assert db.execute("SELECT note FROM trips WHERE id=?", (trip_id,)).fetchone() == (note,)
                    command = client.post("/api/command/find_car", headers={"Accept": "application/json"})
                    assert command.json() == {"ok": True, "status": "done"}
                    provider_events = (tmp_path / "provider-events.jsonl").read_text()
                    assert '"home_assistant"' in provider_events and '"unexpected_cloud"' not in provider_events
                    evidence = log_path.read_text()
                    assert "status=42" in evidence and "MCP SDK cleanup completed" not in evidence
                    child.send_signal(signal.SIGTERM)
                    assert child.wait(10) == 0
                    assert log_path.read_text().count("MCP SDK cleanup completed") == 1
                    return
                bearer_dir = tmp_path / "bearers"
                bearer_dir.mkdir(mode=0o700)
                bearer = bearer_dir / "test-bearer"
                bearer.touch(mode=0o600)
                bearer.write_text(secret)
                probe = runpy.run_path(str(ROOT / "mcp/scripts/image-check-client.py"))["probe"]
                probe.__globals__["base"] = f"http://127.0.0.1:{port}"
                probe("demo" if demo else "waiting-setup", data=tmp_path, bearer_dir=bearer_dir)
                headers = _handshake(client, secret)
                with client.stream("GET", "/mcp", headers=headers) as stream:
                    assert stream.status_code == 200
                    started = time.monotonic()
                    if mode == "external-stop":
                        child.send_signal(signal.SIGTERM)
                    else:
                        trigger = tmp_path / ".poller-exit"
                        trigger.write_text(mode)
                        trigger.replace(tmp_path / "poller-exit")
                    assert not list(stream.iter_bytes())
                if mode == "poller-relaunch":
                    _wait(lambda: log_path.read_text().count("Application startup complete.") == 2)
                    assert child.poll() is None
                    evidence = log_path.read_text()
                    assert evidence.count("fixture-poller-42") == 1
                    assert evidence.count("MCP SDK cleanup completed") == 1
                else:
                    assert child.wait(10) == 0
                    evidence = log_path.read_text()
                    assert evidence.count("web started pid=") == 1
                    assert "relaunch requested" not in evidence
                elapsed = time.monotonic() - started
                assert elapsed < 12
                old_web = re.search(r"web started pid=(\d+)", evidence)[1]
                assert f"fixture-providers role=web pid={old_web}" in evidence
                assert evidence.index("MCP SDK cleanup completed") < evidence.index(f"web reaped pid={old_web} status=0")
                assert "nongraceful" not in evidence
                if mode == "poller-relaunch":
                    assert evidence.index(f"web reaped pid={old_web} status=0") < evidence.index("relaunch requested")
                    child.send_signal(signal.SIGTERM)
                    assert child.wait(10) == 0
                    assert log_path.read_text().count("MCP SDK cleanup completed") == 2
                print(f"{mode}: SDK cleanup and reap {elapsed:.3f}s")
        finally:
            if child.poll() is None:
                child.send_signal(signal.SIGTERM)
                child.wait(15)


def test_standard_dependency_set_refuses_fork_entry_without_sdk():
    standard = os.environ.get("MATE_TEST_STANDARD_PYTHON")
    if not standard:
        pytest.skip("set MATE_TEST_STANDARD_PYTHON to the standard Mate virtualenv interpreter")
    command = [standard, "-m", "mate_mcp.serve"]
    env = {"PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT / "mcp/src")}
    process = subprocess.run(command, env=env, cwd=ROOT, capture_output=True, timeout=5, text=True)
    assert process.returncode == 3
    assert "requires the pinned MCP SDK" in process.stderr


def test_offline_image_mount_preflight_requires_writable_data_and_private_bearers(tmp_path):
    probe = runpy.run_path(str(ROOT / "mcp/scripts/image-check-client.py"))["probe"]
    data = tmp_path / "data"
    bearer_dir = tmp_path / "bearers"
    data.mkdir()
    bearer_dir.mkdir(mode=0o700)
    probe("mount-check", data=data, bearer_dir=bearer_dir)
    assert not list(data.iterdir())
    with pytest.raises(FileNotFoundError):
        probe("mount-check", data=data / "missing", bearer_dir=bearer_dir)
    public = tmp_path / "public"
    public.mkdir()
    public.chmod(0o755)
    with pytest.raises(RuntimeError, match="private fixture directory"):
        probe("mount-check", data=data, bearer_dir=public)


@pytest.mark.parametrize(("status", "content_type", "wire", "diagnostic"), [
    (409, "text/plain", b"fixture-private", "expected HTTP 200, got 409"),
    (429, "text/plain", b"fixture-private", "expected HTTP 200, got 429"),
    (200, "application/json", b'{"private":"fixture-private"}', "expected text/event-stream"),
    (200, "text/event-stream", b": fixture-private\n\n", "no result event"),
    (200, "text/event-stream", b"data: fixture-private\n\n", "invalid event JSON"),
    (200, "text/event-stream", b'data: {"jsonrpc":"2.0","id":9,"result":{"private":"fixture-private"}}\n\n',
     "unexpected result event"),
    (200, "text/event-stream", b'data: {"jsonrpc":"2.0","id":3,"error":{"message":"fixture-private"}}\n\n',
     "unexpected result event"),
])
def test_offline_image_client_reports_bad_rpc_replies_without_payload(status, content_type, wire, diagnostic):
    client = runpy.run_path(str(ROOT / "mcp/scripts/image-check-client.py"))
    reply = BytesIO(wire)
    reply.status = status
    reply.headers = Message()
    reply.headers["Content-Type"] = content_type
    reply.headers["MCP-Session-Id"] = "fixture-private"
    with pytest.raises(RuntimeError, match=f"tools/call: {diagnostic}") as raised:
        client["rpc_result"](reply, "tools/call", id=3)
    assert "fixture-private" not in "".join(traceback.format_exception(raised.value))


def test_offline_image_client_distinguishes_allowed_and_denied_provider_calls(
        child_fixture, tmp_path, tmp_path_factory, monkeypatch):
    from mate_mcp.store import Store
    from mate_mcp.tokens import create_token

    mcp_dir = tmp_path / "mcp"
    _, secret = create_token(Store(mcp_dir), "image-fixture", {"read"})
    (mcp_dir / "config.toml").write_text('enabled=true\nallowed_hosts=["127.0.0.1"]\n')
    bearer_dir = tmp_path_factory.mktemp("image-bearers")
    bearer = bearer_dir / "test-bearer"
    bearer.touch(mode=0o600)
    bearer.write_text(secret)
    db_path = tmp_path / "mate.db"

    def vehicles_ready():
        try:
            with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as db:
                rows = db.execute("SELECT vin FROM vehicles ORDER BY vin").fetchall()
        except sqlite3.OperationalError:
            return False
        return rows == [("MCPFIXTURE0000001",), ("MCPFIXTURE0000002",)]

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    log_path = tmp_path / "launcher.log"
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "DB_PATH": str(db_path),
           "CERT_DIR": str(tmp_path / "certs"), "DATA_CERT_DIR": str(tmp_path / "certs"),
           "WEB_PORT": str(port), "MATE_DESKTOP": "1", "MATE_MCP_DIR": str(mcp_dir),
           "MATE_TEST_FIXTURE_ROOT": str(ROOT / "tests"), "MATE_TEST_PROCESS_CONTROLS": str(tmp_path),
           "MATE_TEST_IMAGE_FIXTURES": "1", "MATE_TEST_MCP_MEMBERSHIP": "1", "LEAPMOTOR_USER": "synthetic",
           "PYTHONUNBUFFERED": "1"}
    with log_path.open("w") as log:
        child = subprocess.Popen([sys.executable, str(ROOT / "mcp/supervisor.py")],
                                 env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            _wait(lambda: child.poll() is not None or ("Application startup complete." in log_path.read_text()
                  and vehicles_ready()))
            assert child.poll() is None, log_path.read_text()
            probe = runpy.run_path(str(ROOT / "mcp/scripts/image-check-client.py"))["probe"]
            monkeypatch.setitem(probe.__globals__, "base", f"http://127.0.0.1:{port}")
            probe("provider-policy", data=tmp_path, bearer_dir=bearer_dir)
        finally:
            if child.poll() is None:
                child.terminate()
                assert child.wait(10) == 0


def test_offline_image_fixture_feeds_real_poller_and_ready_follows_vin(child_fixture, tmp_path):
    db = tmp_path / "mate.db"
    events = tmp_path / "provider-events.jsonl"
    log_path = tmp_path / "poller.log"
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "DB_PATH": str(db),
           "CERT_DIR": str(tmp_path / "certs"), "DATA_CERT_DIR": str(tmp_path / "certs"),
           "MATE_TEST_FIXTURE_ROOT": str(ROOT / "tests"), "MATE_TEST_PROCESS_CONTROLS": str(tmp_path),
           "MATE_TEST_IMAGE_FIXTURES": "1", "LEAPMOTOR_USER": "synthetic",
           "PYTHONUNBUFFERED": "1", "PYTHONPATH": str(ROOT / "poller")}
    with log_path.open("w") as log:
        child = subprocess.Popen([sys.executable, str(ROOT / "poller/main.py")], env=env, stdout=log,
                                 stderr=subprocess.STDOUT)
        try:
            def rows():
                try:
                    with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as conn:
                        return conn.execute("SELECT v.vin, count(*) FROM vehicles v JOIN positions p "
                                            "ON p.vehicle_id=v.id GROUP BY v.vin ORDER BY v.vin").fetchall()
                except sqlite3.OperationalError:
                    return []

            _wait(lambda: len(rows()) == 2 or child.poll() is not None)
            assert child.poll() is None, log_path.read_text()
            assert f"fixture-providers role=poller pid={child.pid}" in log_path.read_text()
            assert [vin for vin, _ in rows()] == ["MCPFIXTURE0000001", "MCPFIXTURE0000002"]
            with sqlite3.connect(db) as conn:
                conn.execute("INSERT INTO settings (key, value) VALUES (?, ?)",
                             ("ready_automation_mcpfixture0000002", '{"enabled":true,"ac_preset":"cool"}'))
            (tmp_path / "ready-on").touch()
            _wait(lambda: events.exists() and '"prepare_car"' in events.read_text())
            _wait(lambda: len(current := rows()) == 2 and all(count >= 3 for _, count in current))
            calls = [json.loads(line) for line in events.read_text().splitlines()]
            assert [(event, vin) for _, event, vin in calls if event == "prepare_car"] == [
                ("prepare_car", "MCPFIXTURE0000002")]
            assert all(event != "unexpected_cloud" for _, event, _ in calls)
        finally:
            if child.poll() is None:
                child.terminate()
                child.wait(10)
