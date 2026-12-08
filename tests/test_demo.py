"""Demo mode: a hosting plan with an ephemeral disk starts from an empty database after every restart."""
from datetime import date, timedelta

from fastapi.testclient import TestClient

from app import cli
from app.factory import create_app
from tests.conftest import make_settings, wait_for


def _fake_history(base, quote, start, **kwargs):
    return [(date(2026, 11, 1) + timedelta(days=i), 4.9 + i / 100) for i in range(30)]


def _names(client):
    return sorted(item["name"] for item in client.get("/api/v1/assets?limit=200").json()["items"])


def test_demo_mode_loads_the_configured_pairs_in_the_background(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "fetch_fx_history", _fake_history)
    settings = make_settings(tmp_path, demo_mode=True, demo_fx_pairs="EUR/RON, usd/ron")
    with TestClient(create_app(settings)) as client:
        wait_for(lambda: len(_names(client)) == 2)
        assert _names(client) == ["EUR/RON", "USD/RON"]
        overview = wait_for(lambda: [i for i in client.get("/api/v1/analytics/overview").json() if i["points"] == 30] or None)
        assert overview[0]["alerts_active"] == 2 and overview[0]["quote_currency"] == "RON"


def test_demo_seed_is_idempotent_across_restarts(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "fetch_fx_history", _fake_history)
    settings = make_settings(tmp_path, demo_mode=True, demo_fx_pairs="EUR/RON")
    for _ in range(2):
        with TestClient(create_app(settings)) as client:
            wait_for(lambda: client.get("/api/v1/analytics/overview").json() and client.get("/api/v1/analytics/overview").json()[0]["points"] == 30)
            assert _names(client) == ["EUR/RON"]
            assert client.get("/api/v1/alerts").json().__len__() == 2


def test_the_demo_still_starts_when_the_rates_api_is_down(tmp_path, monkeypatch):
    def down(*args, **kwargs):
        raise RuntimeError("network unreachable")
    monkeypatch.setattr(cli, "fetch_fx_history", down)
    with TestClient(create_app(make_settings(tmp_path, demo_mode=True, demo_fx_pairs="EUR/RON"))) as client:
        assert client.get("/health").status_code == 200
