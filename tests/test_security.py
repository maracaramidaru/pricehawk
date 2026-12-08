"""Security tests: each one demonstrates an attack (or a misconfiguration) and checks that it is blocked."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.factory import create_app
from tests.conftest import make_settings

PROD_SECRET = "p" * 40
BOOTSTRAP_KEY = "phk_" + "k" * 40


def prod_settings(tmp_path, **overrides):
    return make_settings(tmp_path, environment="production", secret_key=PROD_SECRET, **overrides)


# --- first-key bootstrap -------------------------------------------------------------------------------

def test_in_production_nobody_can_create_the_first_key_over_http(tmp_path):
    with TestClient(create_app(prod_settings(tmp_path))) as client:
        response = client.post("/auth/keys", json={"name": "attacker"})
        assert response.status_code == 401
        assert "disabled in production" in response.json()["detail"]


def test_in_development_the_first_key_can_still_be_created_over_http(client):
    assert client.post("/auth/keys", json={"name": "first"}).status_code == 201
    assert client.post("/auth/keys", json={"name": "second"}).status_code == 401


def test_bootstrap_key_from_the_environment_works_and_is_stored_hashed(tmp_path):
    settings = prod_settings(tmp_path, bootstrap_api_key=BOOTSTRAP_KEY)
    app = create_app(settings)
    with TestClient(app) as client:
        assert client.get("/auth/keys", headers={"X-API-Key": BOOTSTRAP_KEY}).status_code == 200
        assert client.get("/auth/keys", headers={"X-API-Key": BOOTSTRAP_KEY + "x"}).status_code == 401
        with app.state.engine.connect() as connection:
            stored = connection.execute(text("SELECT key_hash, key_prefix FROM api_keys")).all()
        assert len(stored) == 1
        assert BOOTSTRAP_KEY not in stored[0][0]          # only the keyed hash is stored, never the key
        assert stored[0][1] == BOOTSTRAP_KEY[:8]


def test_bootstrap_key_is_idempotent_across_restarts(tmp_path):
    settings = prod_settings(tmp_path, bootstrap_api_key=BOOTSTRAP_KEY)
    for _ in range(2):
        app = create_app(settings)
        with TestClient(app):
            pass
    with TestClient(create_app(settings)) as client:
        keys = client.get("/auth/keys", headers={"X-API-Key": BOOTSTRAP_KEY}).json()
        assert len(keys) == 1


def test_a_short_bootstrap_key_stops_the_app_from_starting(tmp_path):
    app = create_app(prod_settings(tmp_path, bootstrap_api_key="too-short"))
    with pytest.raises(ValueError, match="at least 32"):
        with TestClient(app):
            pass


# --- configuration safety ------------------------------------------------------------------------------

@pytest.mark.parametrize("secret", ["change-me-in-.env", "short"])
def test_production_refuses_a_weak_secret_key(tmp_path, secret):
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        create_app(make_settings(tmp_path, environment="production", secret_key=secret))


def test_development_accepts_a_weak_secret_key(tmp_path):
    create_app(make_settings(tmp_path, environment="development", secret_key="short"))
