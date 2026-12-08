"""The built-in receiver: our own signed webhooks come back to us, are verified, stored and shown."""
import json
import time
from datetime import datetime

import httpx
from fastapi.testclient import TestClient

from app.factory import create_app
from app.models import Asset
from app.services import prices
from app.services.receiver import receiver_secret
from app.services.webhooks import sign
from tests.conftest import make_settings, wait_for


def _signed(settings, *, uuid="d-1", event="alert.triggered", data=None, secret=None, timestamp=None):
    body = json.dumps({"id": uuid, "type": event, "created_at": "2026-12-08T10:00:00Z", "data": data or {
        "asset_name": "EUR/RON", "price": 5.12, "quote_currency": "RON", "direction": "above", "threshold": 5.1,
    }}).encode()
    timestamp = int(time.time()) if timestamp is None else timestamp
    headers = {"X-PriceHawk-Timestamp": str(timestamp), "X-PriceHawk-Signature": sign(secret or receiver_secret(settings), timestamp, body)}
    return body, headers


def test_a_correctly_signed_event_is_stored_listed_and_a_repeat_is_ignored(app, client):
    body, headers = _signed(app.state.settings)
    first = client.post("/hooks/receive", content=body, headers=headers)
    assert first.status_code == 200 and first.json() == {"accepted": True, "duplicate": False}
    again = client.post("/hooks/receive", content=body, headers=headers)
    assert again.json()["duplicate"] is True
    items = client.get("/api/v1/received").json()
    assert len(items) == 1 and items[0]["event_type"] == "alert.triggered"
    assert items[0]["summary"] == "EUR/RON at 5.12 RON crossed above 5.1"


def test_unsigned_tampered_stale_or_wrongly_keyed_requests_are_refused_and_not_stored(app, client):
    settings = app.state.settings
    body, headers = _signed(settings)
    assert client.post("/hooks/receive", content=body).status_code == 401
    assert client.post("/hooks/receive", content=body + b" ", headers=headers).status_code == 401
    stale = _signed(settings, timestamp=int(time.time()) - 3600)
    assert client.post("/hooks/receive", content=stale[0], headers=stale[1]).status_code == 401
    other_key = _signed(settings, secret="not-the-secret")
    assert client.post("/hooks/receive", content=other_key[0], headers=other_key[1]).status_code == 401
    assert client.get("/api/v1/received").json() == []


def test_a_valid_signature_on_something_that_is_not_an_event_is_a_clean_422(app, client):
    settings = app.state.settings
    body = b"not json"
    timestamp = int(time.time())
    headers = {"X-PriceHawk-Timestamp": str(timestamp), "X-PriceHawk-Signature": sign(receiver_secret(settings), timestamp, body)}
    assert client.post("/hooks/receive", content=body, headers=headers).status_code == 422


def test_the_whole_chain_rate_alert_signed_webhook_receiver(tmp_path):
    """A new rate crosses an alert: the app signs a webhook, sends it to its own address and shows it as verified."""
    holder = {}

    async def to_the_app(request: httpx.Request) -> httpx.Response:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=holder["app"]), base_url="http://rates.test") as caller:
            return await caller.request(request.method, str(request.url), content=request.content, headers=dict(request.headers))

    settings = make_settings(tmp_path, demo_mode=True, public_url="http://rates.test")
    holder["app"] = app = create_app(settings, http_client=httpx.AsyncClient(transport=httpx.MockTransport(to_the_app)))
    with TestClient(app) as client:
        key = {"X-API-Key": client.post("/auth/keys", json={"name": "t"}).json()["key"]}
        hooks = client.get("/api/v1/webhooks", headers=key).json()
        assert [h["url"] for h in hooks] == ["http://rates.test/hooks/receive"] and hooks[0]["events"] == ["alert.triggered"]
        asset = client.post("/api/v1/assets", json={"pair": "EUR/RON"}, headers=key).json()
        client.post("/api/v1/alerts", json={"asset_id": asset["id"], "direction": "above", "threshold": 5.1}, headers=key)
        with app.state.session_factory() as db:
            prices.record_price(db, db.get(Asset, asset["id"]), 5.0, datetime(2026, 12, 1))
            db.commit()
            result = prices.record_price(db, db.get(Asset, asset["id"]), 5.2, datetime(2026, 12, 2))
            db.commit()
        prices.publish(app.state.bus, result)
        items = wait_for(lambda: client.get("/api/v1/received").json())
        assert items[0]["event_type"] == "alert.triggered" and "crossed above 5.1" in items[0]["summary"]
        ping = client.post(f"/api/v1/webhooks/{hooks[0]['id']}/test", headers=key).json()
        assert ping["success"] is True and ping["status_code"] == 200
        assert [i["event_type"] for i in client.get("/api/v1/received").json()] == ["ping", "alert.triggered"]


def _hook_urls(settings):
    with TestClient(create_app(settings)) as client:
        headers = {"X-API-Key": settings.bootstrap_api_key}
        return [h["url"] for h in client.get("/api/v1/webhooks", headers=headers).json()]


def test_the_built_in_webhook_is_registered_once(tmp_path):
    key = "phk_" + "a" * 40
    settings = make_settings(tmp_path, demo_mode=True, public_url="http://rates.test/", bootstrap_api_key=key)
    assert _hook_urls(settings) == ["http://rates.test/hooks/receive"]
    assert _hook_urls(settings) == ["http://rates.test/hooks/receive"]       # a restart does not add a second one


def test_the_built_in_webhook_obeys_the_same_address_rules_as_any_other(tmp_path):
    key = "phk_" + "b" * 40
    settings = make_settings(tmp_path, demo_mode=True, public_url="http://127.0.0.1:8000", bootstrap_api_key=key,
                             webhook_allow_private_targets=False)
    assert _hook_urls(settings) == []
