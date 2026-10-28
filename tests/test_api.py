import gzip
import json

import pytest
from fastapi.testclient import TestClient

from app.factory import create_app
from tests.conftest import make_settings


def test_first_key_is_open_then_authentication_is_required(client):
    first = client.post("/auth/keys", json={"name": "me"})
    assert first.status_code == 201 and first.json()["key"].startswith("phk_")
    assert "key_hash" not in first.json()

    second = client.post("/auth/keys", json={"name": "intruder"})
    assert second.status_code == 401
    assert second.headers["www-authenticate"] == "ApiKey"
    assert second.headers["content-type"].startswith("application/problem+json")

    ok = client.post("/auth/keys", json={"name": "second"}, headers={"X-API-Key": first.json()["key"]})
    assert ok.status_code == 201
    bearer = client.get("/auth/keys", headers={"Authorization": f"Bearer {first.json()['key']}"})
    assert bearer.status_code == 200 and len(bearer.json()) == 2
    assert all("key" not in k and "key_hash" not in k for k in bearer.json())


def test_wrong_key_and_missing_key_are_rejected_on_writes_but_reads_are_public(client, auth):
    assert client.post("/api/v1/assets", json={"name": "x"}).status_code == 401
    assert client.post("/api/v1/assets", json={"name": "x"}, headers={"X-API-Key": "phk_nope"}).status_code == 401
    assert client.get("/api/v1/assets").status_code == 200
    assert client.get("/api/v1/analytics/overview").status_code == 200


def test_revoking_the_last_key_is_refused_and_revoked_keys_stop_working(client, auth):
    keys = client.get("/auth/keys", headers=auth).json()
    assert client.delete(f"/auth/keys/{keys[0]['id']}", headers=auth).status_code == 409
    second = client.post("/auth/keys", json={"name": "b"}, headers=auth).json()
    assert client.delete(f"/auth/keys/{keys[0]['id']}", headers={"X-API-Key": second["key"]}).status_code == 204
    assert client.get("/auth/keys", headers=auth).status_code == 401


def test_create_manual_asset_with_initial_price(client, auth):
    r = client.post("/api/v1/assets", json={"name": "  Laptop ", "initial_price": 3500, "url": "https://shop.example/laptop"}, headers=auth)
    assert r.status_code == 201
    asset = r.json()
    assert r.headers["location"] == f"/api/v1/assets/{asset['id']}"
    assert asset["name"] == "Laptop" and asset["source"] == "manual" and asset["refresh_seconds"] is None
    assert asset["created_at"].endswith("Z")
    history = client.get(f"/api/v1/assets/{asset['id']}/prices").json()
    assert history["total"] == 1 and history["items"][0]["price"] == 3500


@pytest.mark.parametrize("body", [
    {"name": ""}, {"name": "x", "url": "ftp://x"}, {"name": "x", "quote_currency": "ron"},
    {"name": "x", "source": "scraper"}, {"name": "x", "refresh_seconds": 5},
    {"name": "x", "source": "simulator", "source_ref": "garbage"}, {"name": "x", "initial_price": -1},
])
def test_invalid_assets_are_rejected_with_a_problem_document(client, auth, body):
    r = client.post("/api/v1/assets", json=body, headers=auth)
    assert r.status_code == 422
    problem = r.json()
    assert r.headers["content-type"].startswith("application/problem+json")
    assert problem["status"] == 422 and problem["errors"] and problem["request_id"] == r.headers["x-request-id"]


def test_simulator_asset_gets_defaults_and_duplicates_conflict(client, auth):
    first = client.post("/api/v1/assets", json={"name": "Sim", "source": "simulator"}, headers=auth).json()
    assert (first["source_ref"], first["refresh_seconds"]) == ("100@0.01", 30)
    dup = client.post("/api/v1/assets", json={"name": "Sim again", "source": "simulator"}, headers=auth)
    assert dup.status_code == 409 and dup.json()["title"] == "Conflict"


def test_list_assets_paginates_filters_and_sets_link_headers(client, auth, new_asset):
    for i in range(5):
        new_asset(name=f"Item {i}")
    new_asset(name="Special thing")
    page = client.get("/api/v1/assets", params={"limit": 2, "offset": 2})
    assert page.status_code == 200
    body = page.json()
    assert (body["total"], body["limit"], body["offset"], len(body["items"])) == (6, 2, 2, 2)
    assert page.headers["x-total-count"] == "6"
    assert 'rel="next"' in page.headers["link"] and 'rel="prev"' in page.headers["link"]
    assert "offset=4" in page.headers["link"]
    assert [a["name"] for a in client.get("/api/v1/assets", params={"q": "special"}).json()["items"]] == ["Special thing"]
    assert client.get("/api/v1/assets", params={"limit": 0}).status_code == 422
    assert client.get("/api/v1/assets", params={"source": "simulator"}).json()["total"] == 0


def test_update_and_delete_asset_cascades(client, auth, new_asset):
    asset = new_asset(name="Old", initial_price=10)
    patched = client.patch(f"/api/v1/assets/{asset['id']}", json={"name": "New"}, headers=auth)
    assert patched.status_code == 200 and patched.json()["name"] == "New"
    assert client.patch(f"/api/v1/assets/{asset['id']}", json={"refresh_seconds": 10}, headers=auth).status_code == 422
    client.post("/api/v1/alerts", json={"asset_id": asset["id"], "direction": "below", "threshold": 5}, headers=auth)
    assert client.delete(f"/api/v1/assets/{asset['id']}", headers=auth).status_code == 204
    assert client.get(f"/api/v1/assets/{asset['id']}").status_code == 404
    assert client.get("/api/v1/alerts").json() == []
    assert client.delete(f"/api/v1/assets/{asset['id']}", headers=auth).status_code == 404


def test_record_price_returns_change_and_triggered_alerts(client, auth, new_asset):
    asset = new_asset(initial_price=100)
    client.post("/api/v1/alerts", json={"asset_id": asset["id"], "direction": "below", "threshold": 90}, headers=auth)
    up = client.post(f"/api/v1/assets/{asset['id']}/prices", json={"price": 110}, headers=auth).json()
    assert (up["previous_price"], up["change"], up["change_percent"], up["alerts_triggered"]) == (100, 10, 10, [])
    down = client.post(f"/api/v1/assets/{asset['id']}/prices", json={"price": 80}, headers=auth).json()
    assert down["alerts_triggered"][0]["threshold"] == 90 and down["is_latest"] is True


@pytest.mark.parametrize("body,status", [({"price": 0}, 422), ({"price": -5}, 422), ({"price": "abc"}, 422),
                                         ({"price": 5, "recorded_at": "2999-01-01T00:00:00Z"}, 422)])
def test_bad_prices_are_rejected(client, auth, new_asset, body, status):
    asset = new_asset()
    assert client.post(f"/api/v1/assets/{asset['id']}/prices", json=body, headers=auth).status_code == status


def test_price_for_unknown_asset_is_404_and_same_instant_is_409(client, auth, new_asset):
    assert client.post("/api/v1/assets/999/prices", json={"price": 1}, headers=auth).status_code == 404
    asset = new_asset()
    body = {"price": 5, "recorded_at": "2020-01-01T10:00:00Z"}
    assert client.post(f"/api/v1/assets/{asset['id']}/prices", json=body, headers=auth).status_code == 201
    assert client.post(f"/api/v1/assets/{asset['id']}/prices", json=body, headers=auth).status_code == 409


def test_timezone_offsets_are_normalised_to_utc(client, auth, new_asset):
    asset = new_asset()
    r = client.post(f"/api/v1/assets/{asset['id']}/prices", json={"price": 5, "recorded_at": "2020-01-01T12:00:00+02:00"}, headers=auth)
    assert r.json()["price_point"]["recorded_at"] == "2020-01-01T10:00:00Z"


def test_idempotency_key_makes_retries_safe(client, auth, new_asset):
    asset = new_asset()
    url, headers = f"/api/v1/assets/{asset['id']}/prices", {**auth, "Idempotency-Key": "order-42"}
    first = client.post(url, json={"price": 50}, headers=headers)
    retry = client.post(url, json={"price": 50}, headers=headers)
    assert first.status_code == retry.status_code == 201
    assert retry.content == first.content and retry.headers["idempotent-replay"] == "true"
    assert "idempotent-replay" not in first.headers
    assert client.get(url).json()["total"] == 1
    clash = client.post(url, json={"price": 51}, headers=headers)
    assert clash.status_code == 422 and "different request body" in clash.json()["detail"]
    other = client.post(url, json={"price": 51}, headers={**auth, "Idempotency-Key": "order-43"})
    assert other.status_code == 201 and client.get(url).json()["total"] == 2
    assert client.post(url, json={"price": 5}, headers={**auth, "Idempotency-Key": "x" * 200}).status_code == 422


def test_history_filters_and_csv_content_negotiation(client, auth, new_asset):
    asset = new_asset()
    for day, price in enumerate([10, 20, 30], start=1):
        client.post(f"/api/v1/assets/{asset['id']}/prices", json={"price": price, "recorded_at": f"2020-01-0{day}T10:00:00Z"}, headers=auth)
    url = f"/api/v1/assets/{asset['id']}/prices"
    assert [p["price"] for p in client.get(url).json()["items"]] == [30, 20, 10]
    window = client.get(url, params={"from": "2020-01-02T00:00:00Z", "to": "2020-01-02T23:59:59Z"}).json()
    assert [p["price"] for p in window["items"]] == [20]
    csv_response = client.get(url, headers={"Accept": "text/csv"})
    assert csv_response.headers["content-type"].startswith("text/csv")
    assert csv_response.text.splitlines() == ["recorded_at,price", "2020-01-01T10:00:00Z,10.0", "2020-01-02T10:00:00Z,20.0", "2020-01-03T10:00:00Z,30.0"]
    assert "attachment" in csv_response.headers["content-disposition"]


def test_csv_import_over_http(client, auth, new_asset):
    asset = new_asset()
    url = f"/api/v1/assets/{asset['id']}/prices/import"
    payload = "recorded_at,price\n2020-03-01,1.5\n2020-03-02,2.5\nbad,row\n"
    r = client.post(url, content=payload, headers={**auth, "Content-Type": "text/csv"})
    assert r.status_code == 200 and r.json() == {"imported": 2, "skipped_duplicates": 0, "errors": [{"line": 4, "error": "invalid date or price"}]}
    again = client.post(url, content=payload, headers={**auth, "Content-Type": "text/csv"}).json()
    assert (again["imported"], again["skipped_duplicates"]) == (0, 2)
    assert client.post(url, content=payload).status_code == 401
    assert client.post(url, content="nope", headers={**auth, "Content-Type": "text/csv"}).status_code == 422
    assert client.post(url, content=b"\xff\xfe\x00", headers={**auth, "Content-Type": "text/csv"}).status_code == 422


def test_alert_crud(client, auth, new_asset):
    asset = new_asset()
    created = client.post("/api/v1/alerts", json={"asset_id": asset["id"], "direction": "above", "threshold": 7}, headers=auth)
    assert created.status_code == 201 and created.headers["location"] == f"/api/v1/alerts/{created.json()['id']}"
    assert client.get("/api/v1/alerts", params={"asset_id": asset["id"]}).json()[0]["threshold"] == 7
    assert client.post("/api/v1/alerts", json={"asset_id": 999, "direction": "above", "threshold": 7}, headers=auth).status_code == 404
    assert client.post("/api/v1/alerts", json={"asset_id": asset["id"], "direction": "sideways", "threshold": 7}, headers=auth).status_code == 422
    assert client.delete(f"/api/v1/alerts/{created.json()['id']}", headers=auth).status_code == 204
    assert client.delete(f"/api/v1/alerts/{created.json()['id']}", headers=auth).status_code == 404


def test_analytics_endpoints(client, auth, new_asset):
    asset = new_asset()
    for day, price in enumerate([189.99, 159.99, 249.99, 139.99], start=1):
        client.post(f"/api/v1/assets/{asset['id']}/prices", json={"price": price, "recorded_at": f"2020-01-0{day}T10:00:00Z"}, headers=auth)
    aid = asset["id"]
    over = next(i for i in client.get("/api/v1/analytics/overview").json() if i["id"] == aid)
    assert (over["current_price"], over["direction"], over["change"], over["is_lowest"]) == (139.99, "down", -110.0, True)
    changes = client.get("/api/v1/analytics/changes", params={"asset_id": aid}).json()
    assert [c["change_percent"] for c in changes] == [-44.0018, 56.2535, -15.7903]
    vol = client.get("/api/v1/analytics/volatility", params={"asset_id": aid}).json()[0]
    assert (vol["ups"], vol["downs"]) == (1, 2)
    candles = client.get(f"/api/v1/assets/{aid}/ohlc").json()
    assert len(candles) == 4 and candles[0]["bucket"] == "2020-01-04T00:00:00Z"
    sma = client.get(f"/api/v1/assets/{aid}/moving-average", params={"window": 3}).json()
    assert [p["sma"] for p in sma] == [None, None, 199.99, 183.323333]
    assert client.get("/api/v1/analytics/summary").json()[0]["avg_price"] == 184.99
    assert client.get("/api/v1/assets/999/ohlc").status_code == 404
    assert client.get(f"/api/v1/assets/{aid}/moving-average", params={"window": 1}).status_code == 422
    assert client.get(f"/api/v1/assets/{aid}/ohlc", params={"bucket": "week"}).status_code == 422


def test_problem_documents_and_request_ids(client):
    missing = client.get("/api/v1/assets/12345")
    assert missing.status_code == 404
    assert missing.headers["content-type"].startswith("application/problem+json")
    assert missing.json()["instance"] == "/api/v1/assets/12345"
    assert missing.json()["request_id"] == missing.headers["x-request-id"]
    assert float(missing.headers["x-process-time-ms"]) >= 0
    mine = client.get("/health", headers={"X-Request-ID": "trace-abc.123"})
    assert mine.headers["x-request-id"] == "trace-abc.123"
    hostile = client.get("/health", headers={"X-Request-ID": "bad id\twith spaces"})
    assert hostile.headers["x-request-id"] != "bad id\twith spaces" and len(hostile.headers["x-request-id"]) == 32


def test_etag_and_conditional_get(client, auth, new_asset):
    new_asset(name="A")
    first = client.get("/api/v1/assets")
    etag = first.headers["etag"]
    assert etag.startswith('W/"') and first.headers["cache-control"] == "no-cache"
    cached = client.get("/api/v1/assets", headers={"If-None-Match": etag})
    assert cached.status_code == 304 and cached.content == b"" and cached.headers["etag"] == etag
    assert client.get("/api/v1/assets", headers={"If-None-Match": '"other", ' + etag}).status_code == 304
    assert client.get("/api/v1/assets", headers={"If-None-Match": "*"}).status_code == 304
    new_asset(name="B")
    changed = client.get("/api/v1/assets", headers={"If-None-Match": etag})
    assert changed.status_code == 200 and changed.headers["etag"] != etag
    assert client.get("/health", headers={"If-None-Match": "*"}).status_code == 200
    assert client.post("/api/v1/assets", json={"name": "z"}, headers={**auth, "If-None-Match": "*"}).status_code == 201


def test_large_responses_are_gzipped(client, auth, new_asset):
    asset = new_asset()
    client.post(f"/api/v1/assets/{asset['id']}/prices/import", headers={**auth, "Content-Type": "text/csv"},
                content="recorded_at,price\n" + "".join(f"2020-01-01T{h:02d}:{m:02d}:00,{h + 1}.{m}\n" for h in range(24) for m in range(0, 60, 5)))
    r = client.get(f"/api/v1/assets/{asset['id']}/prices", params={"limit": 1000}, headers={"Accept-Encoding": "gzip"})
    assert r.headers["content-encoding"] == "gzip" and r.json()["total"] == 288
    raw = client.get(f"/api/v1/assets/{asset['id']}/prices", params={"limit": 1000}, headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in raw.headers


def test_rate_limit_returns_429_with_retry_after(tmp_path):
    app = create_app(make_settings(tmp_path, rate_limit_enabled=True, rate_limit_per_minute=3))
    with TestClient(app) as client:
        codes = [client.get("/api/v1/assets").status_code for _ in range(5)]
        assert codes == [200, 200, 200, 429, 429]
        limited = client.get("/api/v1/assets")
        assert limited.headers["content-type"].startswith("application/problem+json")
        assert int(limited.headers["retry-after"]) >= 1 and limited.headers["x-ratelimit-remaining"] == "0"
        assert client.get("/health").status_code == 200
        assert client.get("/api/v1/assets", headers={"X-API-Key": "someone-else"}).status_code == 200


def test_unhandled_errors_become_clean_500s_and_are_logged(app, auth):
    @app.get("/boom")
    def boom():
        raise RuntimeError("kaboom secret detail")

    with TestClient(app, raise_server_exceptions=False) as client:
        r = client.get("/boom", headers={"X-Request-ID": "req-500"})
    assert r.status_code == 500 and r.json()["request_id"] == "req-500"
    assert "kaboom" not in r.text and "Traceback" not in r.text
    with TestClient(app) as client:
        logged = client.get("/api/v1/diagnostics/errors", headers=auth).json()
    assert logged[0]["endpoint"] == "/boom" and logged[0]["status_code"] == 500 and logged[0]["request_id"] == "req-500"
    assert "kaboom" in logged[0]["error_message"]


def test_diagnostics_errors_require_a_key(client):
    assert client.get("/api/v1/diagnostics/errors").status_code == 401


def test_metrics_use_route_templates(client, new_asset):
    asset = new_asset()
    client.get(f"/api/v1/assets/{asset['id']}")
    client.get("/api/v1/assets/9999")
    text = client.get("/metrics").text
    assert 'http_requests_total{method="GET",route="/api/v1/assets/{asset_id}",status="200"} 1' in text
    assert 'route="/api/v1/assets/{asset_id}",status="404"} 1' in text
    assert "http_request_duration_seconds_count" in text and "pricehawk_uptime_seconds" in text


def test_health_reports_database_state(client, monkeypatch):
    ok = client.get("/health")
    assert ok.status_code == 200 and ok.json()["status"] == "ok" and ok.json()["database"] == "up"
    monkeypatch.setattr("app.api.routes.system.diagnostics.database_is_up", lambda db: False)
    down = client.get("/health")
    assert down.status_code == 503 and down.json()["status"] == "degraded"


def test_openapi_documents_the_api(client):
    spec = client.get("/openapi.json").json()
    assert spec["info"]["title"] == "PriceHawk"
    for path in ("/api/v1/assets", "/api/v1/assets/{asset_id}/prices", "/api/v1/analytics/overview", "/health"):
        assert path in spec["paths"]
    assert sum(len(methods) for methods in spec["paths"].values()) >= 25


def test_basic_security_headers_on_every_response(client):
    for path in ("/health", "/api/v1/assets", "/api/v1/assets/9999", "/"):
        headers = client.get(path).headers
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["x-frame-options"] == "DENY" and headers["referrer-policy"] == "no-referrer"


def test_web_ui_is_served_and_wired_to_the_api(client):
    page = client.get("/")
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
    for fragment in ('const API = "/api/v1"', "/ws/prices", "/analytics/overview", "Idempotency-Key", "X-API-Key"):
        assert fragment in page.text


def test_openapi_marks_protected_operations_and_leaves_reads_public(client):
    spec = client.get("/openapi.json").json()
    assert set(spec["components"]["securitySchemes"]) == {"APIKeyHeader", "HTTPBearer"}
    assert spec["paths"]["/api/v1/assets"]["post"]["security"]
    assert "security" not in spec["paths"]["/api/v1/assets"]["get"]
    assert "security" not in spec["paths"]["/health"]["get"]
