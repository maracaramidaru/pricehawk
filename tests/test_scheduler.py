import asyncio
from datetime import datetime, timedelta

from fastapi.testclient import TestClient

from app.events import EventBus
from app.factory import create_app
from app.models import Asset, ErrorLog, PricePoint
from app.scheduler import Scheduler
from app.sources import Quote, SourceError, SourceRegistry
from app.timeutil import utcnow
from tests.conftest import make_asset, make_settings, wait_for


class FakeSource:
    name = "simulator"

    def __init__(self, prices=None, fail=False):
        self.prices, self.fail, self.calls = list(prices or []), fail, []

    async def fetch(self, ref, last_price):
        self.calls.append((ref, last_price))
        if self.fail:
            raise SourceError("upstream down")
        return Quote(price=self.prices.pop(0), as_of=datetime(2020, 5, 1) + timedelta(minutes=len(self.calls)))


def build(engine, source, settings, clock):
    from app.db import make_session_factory
    return Scheduler(make_session_factory(engine), SourceRegistry({"simulator": source}), EventBus(), settings, clock)


class Clock:
    def __init__(self):
        self.now = datetime(2020, 5, 1, 12, 0, 0)

    def __call__(self):
        return self.now


def test_due_assets_are_polled_then_wait_for_their_refresh_interval(engine, db, tmp_path):
    asset = make_asset(db, source="simulator", source_ref="100@0.01")
    asset.refresh_seconds = 30
    manual = make_asset(db, name="manual one")
    db.commit()
    clock, source = Clock(), FakeSource([101.0, 102.0])
    scheduler = build(engine, source, make_settings(tmp_path), clock)

    assert asyncio.run(scheduler.tick()) == 1
    assert source.calls == [("100@0.01", None)]
    db.expire_all()
    assert db.get(Asset, asset.id).next_poll_at == clock.now + timedelta(seconds=30)
    assert asyncio.run(scheduler.tick()) == 0

    clock.now += timedelta(seconds=31)
    assert asyncio.run(scheduler.tick()) == 1
    assert source.calls[1] == ("100@0.01", 101.0)
    prices = [p.price for p in db.query(PricePoint).filter_by(asset_id=asset.id).order_by(PricePoint.recorded_at)]
    assert prices == [101.0, 102.0] and db.query(PricePoint).filter_by(asset_id=manual.id).count() == 0
    assert scheduler.polled_total == 2 and scheduler.last_tick_at == clock.now


def test_failures_back_off_exponentially_and_are_logged_for_support(engine, db, tmp_path):
    asset = make_asset(db, source="simulator", source_ref="100@0.01")
    asset.refresh_seconds = 10
    db.commit()
    clock = Clock()
    scheduler = build(engine, FakeSource(fail=True), make_settings(tmp_path), clock)

    asyncio.run(scheduler.tick())
    db.expire_all()
    first = db.get(Asset, asset.id)
    assert first.failure_count == 1 and first.next_poll_at == clock.now + timedelta(seconds=20)
    clock.now += timedelta(seconds=21)
    asyncio.run(scheduler.tick())
    db.expire_all()
    assert db.get(Asset, asset.id).failure_count == 2 and db.get(Asset, asset.id).next_poll_at == clock.now + timedelta(seconds=40)
    assert db.query(PricePoint).count() == 0
    logs = db.query(ErrorLog).all()
    assert len(logs) == 2 and logs[0].endpoint == f"scheduler/assets/{asset.id}" and "upstream down" in logs[0].error_message
    assert logs[0].status_code == 502


def test_success_after_failures_resets_the_counter(engine, db, tmp_path):
    asset = make_asset(db, source="simulator", source_ref="100@0.01")
    asset.refresh_seconds, asset.failure_count = 10, 3
    db.commit()
    scheduler = build(engine, FakeSource([55.0]), make_settings(tmp_path), Clock())
    asyncio.run(scheduler.tick())
    db.expire_all()
    assert db.get(Asset, asset.id).failure_count == 0


def test_unknown_source_is_a_logged_failure_not_a_crash(engine, db, tmp_path):
    from app.db import make_session_factory
    make_asset(db, source="simulator", source_ref="100@0.01")
    scheduler = Scheduler(make_session_factory(engine), SourceRegistry({}), EventBus(), make_settings(tmp_path), Clock())
    assert asyncio.run(scheduler.tick()) == 1
    assert "no price source" in db.query(ErrorLog).one().error_message


def test_deleted_asset_during_polling_is_ignored(engine, db, tmp_path):
    asset = make_asset(db, source="simulator", source_ref="100@0.01")
    scheduler = build(engine, FakeSource([5.0]), make_settings(tmp_path), Clock())
    scheduler._record_success(asset.id + 99, 5.0, datetime(2020, 1, 1), datetime(2020, 1, 1))


def test_scheduler_runs_inside_the_app_and_the_simulator_really_moves(tmp_path):
    """End to end: lifespan starts the background task and the real simulator keeps producing new prices."""
    app = create_app(make_settings(tmp_path, scheduler_enabled=True, scheduler_tick_seconds=0.05))
    with TestClient(app) as client:
        key = {"X-API-Key": client.post("/auth/keys", json={"name": "t"}).json()["key"]}
        asset = client.post("/api/v1/assets", json={"name": "Sim", "source": "simulator", "source_ref": "100@0.05", "refresh_seconds": 1}, headers=key).json()
        wait_for(lambda: client.get(f"/api/v1/assets/{asset['id']}/prices").json()["total"] >= 2, timeout=10)
        prices = [p["price"] for p in client.get(f"/api/v1/assets/{asset['id']}/prices").json()["items"]]
        assert all(p > 0 for p in prices) and len(set(prices)) > 1
        info = wait_for(lambda: (i := client.get("/api/v1/diagnostics/info").json())["scheduler_polled_total"] >= 2 and i)
        assert info["scheduler_enabled"] and info["sources"] == ["simulator"] and info["scheduler_last_tick_at"].endswith("Z")


class ScriptedSource:
    name = "simulator"

    def __init__(self, prices):
        self.prices = list(prices)

    async def fetch(self, ref, last_price):
        if not self.prices:
            raise SourceError("script exhausted")
        return Quote(price=self.prices.pop(0), as_of=utcnow())


def test_scheduler_prices_flow_through_alerts_and_live_events(tmp_path):
    """Scripted prices 100, 100, 80, 70 with an alert 'below 90': it must fire exactly once, at 80 (the crossing)."""
    app = create_app(
        make_settings(tmp_path, scheduler_enabled=True, scheduler_tick_seconds=0.05),
        sources=SourceRegistry({"simulator": ScriptedSource([100, 100, 80, 70])}),
    )
    with TestClient(app) as client:
        key = {"X-API-Key": client.post("/auth/keys", json={"name": "t"}).json()["key"]}
        asset = client.post("/api/v1/assets", json={"name": "Scripted", "source": "simulator", "refresh_seconds": 1}, headers=key).json()
        client.post("/api/v1/alerts", json={"asset_id": asset["id"], "direction": "below", "threshold": 90}, headers=key)
        with client.websocket_connect(f"/ws/prices?asset_id={asset['id']}") as ws:
            wait_for(lambda: client.get(f"/api/v1/assets/{asset['id']}/prices").json()["total"] >= 4, timeout=15)
            messages = []
            while True:
                messages.append(ws.receive_json())
                if messages[-1]["type"] == "alert.triggered":
                    break
        assert messages[-1]["data"]["price"] == 80 and messages[-1]["data"]["threshold"] == 90
        prices = [p["price"] for p in reversed(client.get(f"/api/v1/assets/{asset['id']}/prices").json()["items"])]
        assert prices == [100, 100, 80, 70]
        rule = client.get("/api/v1/alerts", params={"asset_id": asset["id"]}).json()[0]
        assert rule["trigger_count"] == 1
        overview = next(i for i in client.get("/api/v1/analytics/overview").json() if i["id"] == asset["id"])
        assert (overview["current_price"], overview["alerts_met"]) == (70, 1)
