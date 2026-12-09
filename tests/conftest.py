from datetime import datetime

import pytest

from app.db import init_db, make_engine, make_session_factory
from app.models import Asset, PricePoint
from app.services import prices

SERIES = [189.99, 159.99, 249.99, 139.99]


@pytest.fixture
def engine(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path / 'test.db'}")
    init_db(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def db(engine):
    with make_session_factory(engine)() as session:
        yield session


def make_asset(db, name="Test asset", source_ref=None, series=None, hour=10):
    """A currency pair straight in the database (no network). source_ref defaults to the name so it stays unique."""
    asset = Asset(name=name, source="frankfurter", source_ref=source_ref or name, quote_currency="RON")
    db.add(asset)
    db.flush()
    for day, price in enumerate(series or [], start=1):
        db.add(PricePoint(asset_id=asset.id, price=price, recorded_at=datetime(2020, 1, day, hour)))
    db.commit()
    return asset


@pytest.fixture
def asset(db):
    return make_asset(db, series=SERIES)


import http.server
import json
import threading
import time

from fastapi.testclient import TestClient

from app.config import Settings
from app.factory import create_app


def make_settings(tmp_path, **overrides) -> Settings:
    values = dict(
        database_url=f"sqlite:///{tmp_path / 'api.db'}", secret_key="test-secret", scheduler_enabled=False,
        rate_limit_enabled=False, webhook_backoff_seconds=0.0, webhook_max_attempts=3,
        webhook_allow_private_targets=True,       # the tests' receivers live on 127.0.0.1; test_security turns this off
        demo_mode=False, demo_fx_pairs="", public_url="",
    )
    values.update(overrides)
    return Settings(_env_file=None, **values)


@pytest.fixture
def app(tmp_path):
    return create_app(make_settings(tmp_path))


@pytest.fixture
def client(app):
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def auth(client):
    response = client.post("/auth/keys", json={"name": "tests"})
    assert response.status_code == 201
    return {"X-API-Key": response.json()["key"]}


PAIRS = ["EUR/RON", "USD/RON", "GBP/RON", "CHF/RON", "EUR/USD", "EUR/GBP", "USD/CHF", "GBP/USD"]


@pytest.fixture
def new_asset(client, auth):
    """Creates a tracked pair over the API; without arguments each call takes the next pair from PAIRS."""
    counter = iter(PAIRS)

    def _create(pair=None, **fields):
        body = {"pair": pair or next(counter), **fields}
        response = client.post("/api/v1/assets", json=body, headers=auth)
        assert response.status_code == 201, response.text
        return response.json()
    return _create


@pytest.fixture
def record(app):
    """Stores a rate the way the scheduler does (service layer + live events), for tests that need data over time."""
    def _record(asset_id, price, when=None):
        with app.state.session_factory() as db:
            result = prices.record_price(db, db.get(Asset, asset_id), price, when)
            db.commit()
        prices.publish(app.state.bus, result)
        return result
    return _record


class Receiver:
    """A real HTTP server on a random local port that records what it receives (stands in for a webhook consumer)."""

    def __init__(self):
        self.requests: list[dict] = []
        self.status = 200
        receiver = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                receiver.requests.append({"headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})
                self.send_response(receiver.status)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/hook"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def receiver():
    r = Receiver()
    yield r
    r.close()


def wait_for(predicate, timeout=5.0, interval=0.02):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    raise AssertionError("condition not met within %.1fs" % timeout)
