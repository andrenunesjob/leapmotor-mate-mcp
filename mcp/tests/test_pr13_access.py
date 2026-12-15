from dataclasses import replace
import time

import db_reader
import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from mate_mcp.fingerprint import fingerprint
from mate_mcp.tokens import create_token, revoke_token
from test_pr01_targeting import native
from test_pr01_transport import _handshake, _post, transport
from test_pr03_trips import drives, history
from test_pr09_commands import cars
from test_pr11_actions import call, charge
from test_pr12_admin import api


def test_access_per_request_and_rotation(transport, monkeypatch):
    client, config, _, _, calls, store = transport
    config.write_text('enabled=true\nallowed_hosts=["mate.test"]\nroute="cloudflare"\n'
                      '[cloudflare]\nteam_domain="team.cloudflareaccess.com"\naudience="app"\n')
    issuer = "https://team.cloudflareaccess.com"
    header = "Cf-Access-Jwt-Assertion"
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    fetches = []

    async def get(self, url):
        assert url == issuer + "/cdn-cgi/access/certs"
        fetches.append(url)
        if len(fetches) == 3:
            raise httpx.ConnectError("unavailable")
        current = key if len(fetches) == 1 else other
        jwk = jwt.algorithms.RSAAlgorithm.to_jwk(current.public_key(), as_dict=True)
        return httpx.Response(200, request=httpx.Request("GET", url),
                              json={"keys": [dict(jwk, kid=str(len(fetches)), alg="RS256")]})

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    claims = dict(iss=issuer, aud=["app"], exp=int(time.time()) + 600)

    def signed(private=key, kid="1", **changes):
        return jwt.encode({**claims, **changes}, private, algorithm="RS256", headers={"kid": kid})

    client.headers[header] = signed()
    assert client.get("/mcp", headers={"Host": "other.test"}).status_code == 403
    assert not fetches
    expiry = int(time.time()) + 3600
    for expires, elicitation in [(None, True), (expiry, False), (expiry + 90 * 86400, True)]:
        _, invalid = create_token(store, "fixture", {"read"}, expires_at=expires, elicitation_only=elicitation)
        assert client.get("/mcp", headers={"Authorization": f"Bearer {invalid}"}).status_code == 401
    _, secret = create_token(store, "fixture", {"read"}, expires_at=expiry, elicitation_only=True)
    headers = _handshake(client, secret)
    del client.headers[header]
    params = {"name": "mate_list_vehicles", "arguments": {}}

    def request(extra):
        return _post(client, {**headers, **extra}, "tools/call", params=params)

    assert request({}).status_code == 403
    for bad in ["invalid", signed(other), signed(exp=1), signed(exp=None), signed(iss=issuer + ".bad"),
                signed(aud="wrong"), signed(kid="unknown"), signed(nbf=int(time.time()) + 3600)]:
        assert request({header: bad}).status_code == 403
    assert client.get("/mcp", headers=[(header, signed()), (header, signed())]).status_code == 403
    assert request({header: signed(), "Origin": "https://else.test"}).status_code == 403
    assert not calls and len(fetches) == 1
    assert request({header: signed()}).status_code == 200 and calls == ["list"]
    access = client.app.access
    access.refresh_after = 0
    assert request({header: signed(other, "2")}).status_code == 200
    assert request({header: signed()}).status_code == 403
    access.snapshot = replace(access.snapshot, expires=0)
    access.refresh_after = 0
    assert request({header: signed(other, "2")}).status_code == 403
    assert len(fetches) == 3 and calls == ["list", "list"]
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM audit WHERE summary='Access authentication failed'").fetchone()[0] >= 12


def test_read_edit_with_control_off(api):
    api.app.loader.path.write_text('enabled=true\ncontrol_enabled=false\nallowed_hosts=["mate.test"]\n')
    assert api.call("diagnostics")["code"] == "forbidden"
    assert api.call("metadata", tool="mate_update_trips", scopes=("edit",), vehicle_id=api.car,
                    trip_id=1, drive_mode="eco")["outcome"] == "done"
    assert api.export("trips_csv")["structuredContent"]["outcome"] == "done"


def test_saved_rules_outlive_authorization(call, cars, charge):
    with db_reader.vehicle_scope(2):
        before = db_reader.get_ready_automation_config()
    args = dict(before, enabled=True, windows_pct=0, vehicle_id=cars.b, fingerprint=fingerprint(before))
    assert call(action="ready_automation", **args)["outcome"] == "done"
    assert call(action="charge_limit", percent=90, vehicle_id=cars.b)["verified"]
    cars.app.loader.path.write_text('enabled=true\ncontrol_enabled=false\nallowed_hosts=["mate.test"]\n')
    assert call(action="charge_limit", percent=70, vehicle_id=cars.b)["code"] == "forbidden"
    revoke_token(cars.app.store, cars.token_id)
    with db_reader.vehicle_scope(2):
        assert db_reader.get_ready_automation_config()["enabled"]
    assert charge["chargesoc"] == 90 and charge["chargeEnable"]
