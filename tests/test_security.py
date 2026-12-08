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


# --- SSRF: webhook URLs must not reach internal addresses -------------------------------------------------

import http.server
import socket
import threading



PUBLIC_IP = "93.184.216.34"          # a public address; an IP literal needs no DNS lookup, so the test is offline


@pytest.fixture
def strict_client(tmp_path):
    """Development settings, but with the SSRF protection ON (the default for real use)."""
    app = create_app(make_settings(tmp_path, webhook_allow_private_targets=False))
    with TestClient(app) as test_client:
        key = test_client.post("/auth/keys", json={"name": "t"}).json()["key"]
        test_client.headers.update({"X-API-Key": key})
        yield test_client


INTERNAL_URLS = [
    "http://127.0.0.1:8000/hook",
    "http://localhost/hook",
    "http://[::1]/hook",
    "http://[::ffff:127.0.0.1]/hook",          # IPv4 loopback disguised as IPv6
    "http://10.0.0.5/hook",
    "http://172.16.0.1/hook",
    "http://192.168.1.10/hook",
    "http://169.254.169.254/latest/meta-data/",  # cloud metadata service (steals cloud credentials)
    "http://100.64.0.1/hook",                  # carrier-grade NAT range
    "http://0.0.0.0/hook",
    "http://2130706433/hook",                  # 127.0.0.1 written as one decimal number
    "http://0x7f.0.0.1/hook",                  # 127.0.0.1 written in hexadecimal
]


@pytest.mark.parametrize("url", INTERNAL_URLS)
def test_webhook_to_an_internal_address_is_rejected(strict_client, url):
    response = strict_client.post("/api/v1/webhooks", json={"url": url})
    assert response.status_code == 422, url
    assert "rejected" in response.json()["detail"]


def test_credentials_inside_a_webhook_url_are_rejected(strict_client):
    response = strict_client.post("/api/v1/webhooks", json={"url": f"https://user:pass@{PUBLIC_IP}/hook"})
    assert response.status_code == 422


def test_webhook_to_a_public_address_is_accepted(strict_client):
    assert strict_client.post("/api/v1/webhooks", json={"url": f"https://{PUBLIC_IP}/hook"}).status_code == 201


def test_a_host_name_that_resolves_to_a_private_address_is_rejected(strict_client, monkeypatch):
    monkeypatch.setattr("app.netsafety.socket.getaddrinfo", lambda host, port, *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", port))])
    assert strict_client.post("/api/v1/webhooks", json={"url": "https://innocent.example/hook"}).status_code == 422


def test_if_a_name_resolves_to_both_public_and_private_addresses_it_is_rejected(strict_client, monkeypatch):
    answers = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC_IP, 443)), (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]
    monkeypatch.setattr("app.netsafety.socket.getaddrinfo", lambda *a, **k: answers)
    assert strict_client.post("/api/v1/webhooks", json={"url": "https://mixed.example/hook"}).status_code == 422


def test_dns_rebinding_is_stopped_at_delivery_time(strict_client, monkeypatch, receiver):
    """The attacker registers a harmless name, then repoints its DNS record at an internal address."""
    public = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC_IP, 443))]
    internal = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]
    monkeypatch.setattr("app.netsafety.socket.getaddrinfo", lambda *a, **k: public)
    hook = strict_client.post("/api/v1/webhooks", json={"url": "https://rebind.example/hook"}).json()
    monkeypatch.setattr("app.netsafety.socket.getaddrinfo", lambda *a, **k: internal)
    ping = strict_client.post(f"/api/v1/webhooks/{hook['id']}/test").json()
    assert ping["success"] is False and ping["attempts"] == 0
    assert ping["error"].startswith("blocked target")


def test_production_requires_https_for_webhooks(tmp_path):
    settings = prod_settings(tmp_path, bootstrap_api_key=BOOTSTRAP_KEY)
    with TestClient(create_app(settings)) as client:
        headers = {"X-API-Key": BOOTSTRAP_KEY}
        assert client.post("/api/v1/webhooks", json={"url": f"http://{PUBLIC_IP}/hook"}, headers=headers).status_code == 422
        assert client.post("/api/v1/webhooks", json={"url": f"https://{PUBLIC_IP}/hook"}, headers=headers).status_code == 201


def test_local_targets_are_allowed_only_when_explicitly_enabled(client, auth, receiver):
    """tests/conftest.py enables it, as a developer would in .env to test against a local receiver."""
    assert client.post("/api/v1/webhooks", json={"url": receiver.url}, headers=auth).status_code == 201


def test_redirects_are_not_followed(tmp_path, receiver):
    """A public server could answer 302 -> http://internal/...; following it would bypass the check above."""
    class Redirector(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.send_response(302)
            self.send_header("Location", receiver.url)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Redirector)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        app = create_app(make_settings(tmp_path, webhook_max_attempts=1))
        with TestClient(app) as client:
            key = client.post("/auth/keys", json={"name": "t"}).json()["key"]
            url = f"http://127.0.0.1:{server.server_address[1]}/hook"
            hook = client.post("/api/v1/webhooks", json={"url": url}, headers={"X-API-Key": key}).json()
            ping = client.post(f"/api/v1/webhooks/{hook['id']}/test", headers={"X-API-Key": key}).json()
        assert ping["status_code"] == 302 and ping["success"] is False
        assert receiver.requests == []
    finally:
        server.shutdown()
        server.server_close()
