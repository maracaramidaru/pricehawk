"""Demo mode: a hosting plan with an ephemeral disk starts from an empty database after every restart."""
from fastapi.testclient import TestClient

from app.factory import create_app
from tests.conftest import make_settings


def _asset_names(client):
    page = client.get("/api/v1/assets?limit=200").json()
    return sorted(item["name"] for item in page["items"])


def test_demo_mode_fills_an_empty_database_at_startup(tmp_path):
    with TestClient(create_app(make_settings(tmp_path, demo_mode=True))) as client:
        names = _asset_names(client)
        assert len(names) == 4 and all(name.startswith("Demo:") for name in names)
        overview = client.get("/api/v1/analytics/overview").json()
        assert len(overview) == 4 and all(item["points"] >= 30 for item in overview)


def test_demo_seed_is_idempotent_across_restarts(tmp_path):
    settings = make_settings(tmp_path, demo_mode=True)
    with TestClient(create_app(settings)) as client:
        first = _asset_names(client)
    with TestClient(create_app(settings)) as client:
        assert _asset_names(client) == first


def test_without_demo_mode_the_database_stays_empty(client):
    assert _asset_names(client) == []
