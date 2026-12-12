import io
import json
import zipfile
from types import SimpleNamespace

import pytest

from test_pr01_targeting import native


@pytest.fixture
def provider(native, monkeypatch):
    import api_v2_bridge as bridge

    send = bridge.UrllibTransport.send
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as package:
        package.writestr("android/xxhdpi/carpic_for_tripsum.png", b"fixture")
    native.picture = archive.getvalue()
    native.reply_vin = "SYNTHETIC_B"
    native.signals = {"2646": "240"}
    native.after_key = lambda: None

    def transport(self, request, *, client_cert):
        if "vehicle/list" in request.url:
            return send(self, request, client_cert=client_cert)
        name = request.url.split("?")[0].rsplit("/", 1)[-1]
        native.cloud.calls.append(name)
        if name == "package":
            assert request.body == b"key=fixture"
            return SimpleNamespace(status=200, body=native.picture)
        assert request.headers["carvin"] == "SYNTHETIC_B"
        if name == "getCarRoute":
            data = dict(vin="SYNTHETIC_B", appCenter=bridge.CENTER_ORIGIN, appRegion=bridge.CENTER_ORIGIN)
        elif name == "query":
            data = dict(vin=native.reply_vin, signalMap=native.signals)
        elif name == "key":
            native.after_key()
            data = {"key": "fixture"}
        else:
            pytest.fail(name)
        return SimpleNamespace(status=200, body=json.dumps({"code": 0, "data": data}).encode())

    monkeypatch.setattr(bridge.UrllibTransport, "send", transport)
    return native


def test_verified_native_vehicle_reads(tmp_path, provider):
    from mate_mcp.native_proof import ReadOnlyBridge
    from mate_mcp.results import ToolError
    from mate_mcp.store import Store
    from mate_mcp.vehicles import Vehicles

    vehicles = Vehicles(Store(tmp_path / "policy"))
    rows, _ = vehicles.list()
    car = next(row["vehicle_id"] for row in rows if row["model"] == "T03")
    provider.cloud.calls.clear()
    assert vehicles.read_provider(car, ReadOnlyBridge.live_readings)["signal"] == provider.signals
    assert vehicles.read_provider(car, ReadOnlyBridge.picture_package) == provider.picture
    assert provider.cloud.calls == ["list", "getCarRoute", "query", "list", "getCarRoute", "key", "package"]
    provider.reply_vin = "SYNTHETIC_A"
    with pytest.raises(ToolError, match="integration_unavailable"):
        vehicles.read_provider(car, ReadOnlyBridge.live_readings)
    provider.after_key = lambda: provider.setting("leapmotor_user", "")
    with pytest.raises(ToolError, match="not_ready"):
        vehicles.read_provider(car, ReadOnlyBridge.picture_package)
    assert provider.cloud.calls[-1] == "key"
