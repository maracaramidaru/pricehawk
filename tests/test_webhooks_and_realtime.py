"""Networking tests. They use REAL sockets: a local HTTP server receives the webhooks, and a real WebSocket session."""
import json

from fastapi.testclient import TestClient

from app.factory import create_app
from app.services.webhooks import verify_signature
from tests.conftest import make_settings, wait_for


def _arm_alert(client, auth, new_asset, threshold=90):
    asset = new_asset(initial_price=100)
    client.post("/api/v1/alerts", json={"asset_id": asset["id"], "direction": "below", "threshold": threshold}, headers=auth)
    return asset


def _crossing(client, auth, asset, price=80):
    return client.post(f"/api/v1/assets/{asset['id']}/prices", json={"price": price}, headers=auth)


def _hook(client, auth, receiver, events=None):
    body = {"url": receiver.url, **({"events": events} if events else {})}
    r = client.post("/api/v1/webhooks", json=body, headers=auth)
    assert r.status_code == 201
    return r.json()


def test_alert_is_delivered_with_a_valid_signature(client, auth, new_asset, receiver):
    hook = _hook(client, auth, receiver)
    assert len(hook["secret"]) == 48 and hook["events"] == ["alert.triggered"]
    asset = _arm_alert(client, auth, new_asset)
    _crossing(client, auth, asset)

    wait_for(lambda: receiver.requests)
    request = receiver.requests[0]
    headers, body = request["headers"], request["body"]
    assert headers["content-type"] == "application/json" and headers["user-agent"].startswith("PriceHawk/")
    assert headers["x-pricehawk-event"] == "alert.triggered"
    assert verify_signature(hook["secret"], headers["x-pricehawk-timestamp"], body, headers["x-pricehawk-signature"])
    assert not verify_signature("wrong-secret", headers["x-pricehawk-timestamp"], body, headers["x-pricehawk-signature"])
    payload = json.loads(body)
    assert payload["type"] == "alert.triggered" and payload["id"] == headers["x-pricehawk-delivery"]
    assert (payload["data"]["asset_id"], payload["data"]["price"], payload["data"]["threshold"]) == (asset["id"], 80, 90)

    log = wait_for(lambda: client.get(f"/api/v1/webhooks/{hook['id']}/deliveries", headers=auth).json())
    assert (log[0]["success"], log[0]["attempts"], log[0]["status_code"], log[0]["event_type"]) == (True, 1, 200, "alert.triggered")


def test_webhook_secret_is_shown_only_once(client, auth, receiver):
    hook = _hook(client, auth, receiver)
    listed = client.get("/api/v1/webhooks", headers=auth).json()
    assert listed[0]["id"] == hook["id"] and "secret" not in listed[0]


def test_webhooks_only_receive_the_events_they_subscribed_to(client, auth, new_asset, receiver):
    _hook(client, auth, receiver, events=["price.recorded"])
    asset = _arm_alert(client, auth, new_asset)
    _crossing(client, auth, asset)
    wait_for(lambda: receiver.requests)
    types = {json.loads(r["body"])["type"] for r in receiver.requests}
    assert types == {"price.recorded"}


def test_server_errors_are_retried_with_backoff_then_logged(client, auth, new_asset, receiver):
    receiver.status = 500
    hook = _hook(client, auth, receiver)
    _crossing(client, auth, _arm_alert(client, auth, new_asset))
    log = wait_for(lambda: client.get(f"/api/v1/webhooks/{hook['id']}/deliveries", headers=auth).json())
    assert (log[0]["success"], log[0]["attempts"], log[0]["status_code"], log[0]["error"]) == (False, 3, 500, "HTTP 500")
    assert len(receiver.requests) == 3


def test_client_errors_are_not_retried(client, auth, new_asset, receiver):
    receiver.status = 404
    hook = _hook(client, auth, receiver)
    _crossing(client, auth, _arm_alert(client, auth, new_asset))
    log = wait_for(lambda: client.get(f"/api/v1/webhooks/{hook['id']}/deliveries", headers=auth).json())
    assert (log[0]["success"], log[0]["attempts"], log[0]["error"]) == (False, 1, "HTTP 404")


def test_unreachable_endpoint_is_reported_not_raised(client, auth):
    hook = client.post("/api/v1/webhooks", json={"url": "http://127.0.0.1:1/nothing"}, headers=auth).json()
    ping = client.post(f"/api/v1/webhooks/{hook['id']}/test", headers=auth)
    assert ping.status_code == 200
    assert ping.json()["success"] is False and ping.json()["attempts"] == 3 and ping.json()["status_code"] is None
    assert ping.json()["error"]


def test_circuit_breaker_stops_calling_a_dead_endpoint(tmp_path, receiver):
    app = create_app(make_settings(tmp_path, webhook_max_attempts=1, webhook_breaker_threshold=2, webhook_breaker_cooldown_seconds=3600))
    with TestClient(app) as client:
        key = {"X-API-Key": client.post("/auth/keys", json={"name": "t"}).json()["key"]}
        receiver.status = 500
        hook = client.post("/api/v1/webhooks", json={"url": receiver.url}, headers=key).json()
        results = [client.post(f"/api/v1/webhooks/{hook['id']}/test", headers=key).json() for _ in range(4)]
    assert [r["attempts"] for r in results] == [1, 1, 0, 0]
    assert "circuit open" in results[2]["error"]
    assert len(receiver.requests) == 2


def test_ping_to_a_healthy_endpoint_and_delivery_log_auth(client, auth, receiver):
    hook = _hook(client, auth, receiver)
    ping = client.post(f"/api/v1/webhooks/{hook['id']}/test", headers=auth).json()
    assert ping["success"] and ping["event_type"] == "ping"
    assert client.get(f"/api/v1/webhooks/{hook['id']}/deliveries").status_code == 401
    assert client.get("/api/v1/webhooks/999/deliveries", headers=auth).status_code == 404
    assert client.delete(f"/api/v1/webhooks/{hook['id']}", headers=auth).status_code == 204
    assert client.post(f"/api/v1/webhooks/{hook['id']}/test", headers=auth).status_code == 404


def test_invalid_webhook_definitions_are_rejected(client, auth):
    for body in ({"url": "javascript:alert(1)"}, {"url": "not a url"}, {"url": "http://x.test", "events": ["nope"]}, {"url": "http://x.test", "events": []}):
        assert client.post("/api/v1/webhooks", json=body, headers=auth).status_code == 422
    assert client.post("/api/v1/webhooks", json={"url": "http://x.test"}).status_code == 401


def test_websocket_streams_price_and_alert_events(client, auth, new_asset):
    asset = _arm_alert(client, auth, new_asset)
    with client.websocket_connect("/ws/prices") as ws:
        _crossing(client, auth, asset, price=80)
        first, second = ws.receive_json(), ws.receive_json()
    assert first["type"] == "price.recorded" and first["data"]["price"] == 80 and first["data"]["previous_price"] == 100
    assert second["type"] == "alert.triggered" and second["data"]["threshold"] == 90
    assert first["data"]["recorded_at"].endswith("Z")


def test_websocket_can_filter_by_asset(client, auth, new_asset):
    wanted, other = new_asset(name="wanted", initial_price=1), new_asset(name="other", initial_price=1)
    with client.websocket_connect(f"/ws/prices?asset_id={wanted['id']}") as ws:
        _crossing(client, auth, other, price=2)
        _crossing(client, auth, wanted, price=3)
        message = ws.receive_json()
    assert message["data"]["asset_id"] == wanted["id"] and message["data"]["price"] == 3


def test_websocket_client_count_is_visible_and_cleaned_up(client):
    assert client.get("/api/v1/diagnostics/info").json()["websocket_clients"] == 0
    with client.websocket_connect("/ws/prices"):
        assert wait_for(lambda: client.get("/api/v1/diagnostics/info").json()["websocket_clients"] == 1)
    assert wait_for(lambda: client.get("/api/v1/diagnostics/info").json()["websocket_clients"] == 0)
