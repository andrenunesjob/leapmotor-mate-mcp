"""Browser and broker checks from the application's offline network namespace."""
import http.client
import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path


BASE = "http://127.0.0.1:4000"
VINS = ("MCPFIXTURE0000001", "MCPFIXTURE0000002")
TEST_PASSWORD = "isolated-fixture-password"
DATA = Path("/data")


def eventually(check, *, timeout=25):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if result := check():
            return result
        time.sleep(0.1)
    raise AssertionError(f"Timed out waiting for {check.__name__}")


def select(db, statement, params=()):
    with sqlite3.connect(f"file:{DATA / db}?mode=ro", uri=True) as conn:
        return conn.execute(statement, params).fetchall()


def login(page):
    page.goto(BASE + "/", wait_until="domcontentloaded")
    if page.url == BASE + "/login":
        page.locator('input[name="password"]').fill(TEST_PASSWORD)
        with page.expect_response(lambda r: r.url.endswith("/login") and r.request.method == "POST") as result:
            page.locator('form[action="login"] button[type="submit"]').click()
        assert result.value.status == 303
        assert any(c["name"] == "mate_session" and c["httpOnly"] for c in page.context.cookies())


def browser_journey(mode):
    from playwright.sync_api import Error, expect, sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context(viewport={"width": 1440, "height": 900}, service_workers="block")
        context.route("**/*", lambda r: r.continue_() if r.request.url.startswith(BASE + "/") else r.abort())
        page = context.new_page()
        page.set_default_timeout(12000)
        login(page)
        if mode == "setup-demo":
            page.wait_for_url(BASE + "/setup")
            with page.expect_response(BASE + "/api/demo/enable") as response:
                page.locator("#demo-cta-btn").click()
            assert response.value.json() == {"ok": True, "restarting": True}
            # The replacement can use a distinct demo DB. Do not rely on any old cookie.
            def demo_started():
                try:
                    r = context.request.get(BASE + "/api/demo/status", timeout=1000)
                    return r.ok and r.json() == {"demo": True}
                except Error as error:
                    if "ECONN" not in str(error) and "socket hang up" not in str(error):
                        raise
                    return False

            # Rotate through the new login page when the session is tied to the old DB.
            def demo_page():
                try:
                    login(page)
                except Error as error:
                    if "net::ERR_" not in str(error):
                        raise
                    return False
                return demo_started()

            eventually(demo_page)
            assert context.request.get(BASE + "/mcp").status == 404
            trip_id, = select("demo.db", "SELECT id FROM trips WHERE vehicle_id=1 ORDER BY id DESC LIMIT 1")[0]
            page.goto(f"{BASE}/trips/{trip_id}", wait_until="domcontentloaded")
            form = page.locator(f'form[hx-post="api/trips/{trip_id}/note"]')
            form.locator('[name="note"]').fill("Synthetic image check")
            with page.expect_response(f"{BASE}/api/trips/{trip_id}/note") as response:
                form.locator('button[type="submit"]').click()
            assert response.value.status == 200
            assert select("demo.db", "SELECT note FROM trips WHERE id=?", (trip_id,)) == [("Synthetic image check",)]
            page.goto(BASE + "/commands", wait_until="domcontentloaded")
            with page.expect_response(BASE + "/api/command/find_car") as response:
                page.locator('button[hx-post="api/command/find_car"]').click()
            assert response.value.status == 200 and 'data-ok="1"' in response.value.text()
            assert not provider_calls("unexpected_cloud")
        else:
            assert mode == "picker"
            page.wait_for_url(BASE + "/")
            picker = page.locator('select[name="vin"]:visible')
            expect(picker.locator("option")).to_have_count(2)
            for vin in (VINS[1], VINS[0]):
                with page.expect_event("domcontentloaded"), page.expect_response(BASE + "/api/select-vehicle") as response:
                    picker.select_option(vin)
                assert response.value.status == 204 and response.value.headers["hx-refresh"] == "true"
                expect(picker).to_have_value(vin)
                assert selected_vin() == [(vin,)]
        browser.close()


def ingress(port=4000):
    for peer, framed in [("127.0.0.1", False), ("127.0.0.2", True)]:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5, source_address=(peer, 0))
        try:
            conn.request("GET", "/", headers={"X-Ingress-Path": "/fixture-ingress"})
            result = conn.getresponse()
            assert result.status == 307 and result.headers["Location"] == "/fixture-ingress/setup"
            assert (result.headers.get("X-Frame-Options") is None) == framed
        finally:
            conn.close()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5, source_address=("127.0.0.2", 0))
    try:
        conn.request("GET", "/api/wallbox/test")
        result = conn.getresponse()
        assert result.status == 200 and b"Fixture API running" in result.read()
    finally:
        conn.close()


def mqtt(command, *args, **kwargs):
    return subprocess.run([command, "-h", "127.0.0.1", "-p", "18883", *args],
                          check=True, timeout=15, text=True, **kwargs)


def telemetry():
    expected = {}
    for vin, soc, plugged in zip(VINS, ("60.0", "71.0"), ("false", "true"), strict=True):
        expected.update({f"pr01/{vin}/{topic}": value for topic, value in {
            "soc": soc, "evcc/plugged": plugged, "evcc/charging": "false", "evcc/climate": "false",
        }.items()})
    topics = [arg for topic in expected for arg in ("-t", topic)]
    result = mqtt("mosquitto_sub", "--retained-only", "-W", "12", "-C", str(len(expected)),
                  "-F", "%r %t %p", *topics, capture_output=True)
    assert len(result.stdout.splitlines()) == len(expected)
    rows = {}
    for line in result.stdout.splitlines():
        retained, topic, value = line.split(" ", 2)
        assert retained == "1"
        rows[topic] = value
    assert rows == expected, rows


def provider_calls(event):
    path = DATA / "provider-events.jsonl"
    return [vin for _, name, vin in map(json.loads, path.read_text().splitlines()) if name == event] if path.exists() else []


def selected_vin():
    return select("leapmotor_mate.db", "SELECT value FROM settings WHERE key='active_vehicle_vin'")


def poller():
    def positions():
        try:
            rows = select("leapmotor_mate.db", "SELECT v.vin, count(*) FROM vehicles v JOIN positions p "
                          "ON p.vehicle_id=v.id GROUP BY v.vin ORDER BY v.vin")
            return tuple(vin for vin, _ in rows) == VINS and all(n >= 3 for _, n in rows)
        except sqlite3.OperationalError:
            return False

    eventually(positions)
    telemetry()
    assert not provider_calls("find_vehicle")
    assert selected_vin() == [(VINS[0],)]
    mqtt("mosquitto_pub", "-q", "1", "-t", f"pr01/{VINS[1]}/command", "-m", "find_car")
    eventually(lambda: provider_calls("find_vehicle"))
    eventually(lambda: provider_calls("prepare_car"))
    # Wait for subsequent live-frame traffic rather than treating the first invocation as sufficient.
    data_before = len(provider_calls("status"))
    eventually(lambda: len(provider_calls("status")) >= data_before + 4)
    assert provider_calls("find_vehicle") == [VINS[1]]
    assert provider_calls("prepare_car") == [VINS[1]]
    assert not provider_calls("unexpected_cloud")


if __name__ == "__main__":
    mode = sys.argv[1]
    if mode == "ingress":
        ingress()
    elif mode == "poller":
        poller()
    else:
        browser_journey(mode)
    print(f"offline companion passed: {mode}")
