"""Real exchange rates (Frankfurter). No test here touches the network: a fake HTTP server answers instead."""
import asyncio
from datetime import date, datetime

import httpx
import pytest

from app.cli import add_fx_demo_alerts, backfill_fx_session
from app.config import Settings
from app.models import Asset, PricePoint
from app.scheduler import Scheduler
from app.sources import (
    FrankfurterSource, SourceError, SourceRegistry, parse_fx_ref, parse_rate, parse_rates,
)
from app.errors import UnprocessableError


def fake_api(payload=None, status=200, calls=None):
    """An httpx client whose 'server' is this function, so the source is tested exactly as it would run."""
    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(str(request.url))
        return httpx.Response(status, json=payload if payload is not None else {})
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


RATE = {"date": "2026-12-04", "base": "EUR", "quote": "RON", "rate": 5.0921}


def test_pair_must_look_like_two_different_currency_codes():
    assert parse_fx_ref("EUR/RON") == ("EUR", "RON")
    for bad in (None, "EURRON", "eur/ron", "EUR/EUR", "EUR/RO"):
        with pytest.raises(UnprocessableError):
            parse_fx_ref(bad)


def test_answers_that_are_not_a_valid_rate_are_refused():
    assert parse_rate(RATE) == (date(2026, 12, 4), 5.0921)
    for bad in ({}, [], {"date": "2026-12-04", "rate": 0}, {"date": "2026-12-04", "rate": -1},
                {"date": "2026-12-04", "rate": "5.1"}, {"date": "2026-12-04", "rate": True},
                {"date": "yesterday", "rate": 5.1}, {"date": "2026-12-04", "rate": float("inf")}):
        with pytest.raises(SourceError):
            parse_rate(bad)
    with pytest.raises(SourceError):
        parse_rates({"rate": 5.1})          # a list was expected


def test_source_returns_the_rate_stamped_with_the_day_of_the_rate():
    async def scenario():
        calls = []
        source = FrankfurterSource(base_url="https://example.test/v2", client=fake_api(RATE, calls=calls))
        quote = await source.fetch("EUR/RON", None)
        await source.aclose()
        return quote, calls

    quote, calls = asyncio.run(scenario())
    assert quote.price == 5.0921 and quote.as_of == datetime(2026, 12, 4)     # the day, not "now"
    assert calls == ["https://example.test/v2/rate/EUR/RON"]


def test_api_failures_become_source_errors_and_open_the_breaker():
    async def scenario():
        source = FrankfurterSource(client=fake_api(status=503))
        for _ in range(3):
            with pytest.raises(SourceError, match="HTTP 503"):
                await source.fetch("EUR/RON", None)
        assert source.breaker_state == "open"
        with pytest.raises(SourceError, match="circuit open"):      # now it does not even try
            await source.fetch("EUR/RON", None)
        await source.aclose()

    asyncio.run(scenario())


def test_polling_twice_for_the_same_day_is_not_a_failure(tmp_path):
    """The daily rate is the same all day, and on a weekend Friday's rate is returned again."""
    from app.db import init_db, make_engine, make_session_factory
    from app.events import EventBus
    engine = make_engine(f"sqlite:///{tmp_path / 'fx.db'}")
    init_db(engine)
    factory = make_session_factory(engine)
    with factory() as db:
        db.add(Asset(name="EUR/RON", source="frankfurter", source_ref="EUR/RON", quote_currency="RON", refresh_seconds=3600))
        db.commit()
    registry = SourceRegistry({"frankfurter": FrankfurterSource(client=fake_api(RATE))})
    now = [datetime(2026, 12, 5, 10)]
    scheduler = Scheduler(factory, registry, EventBus(), Settings(_env_file=None), clock=lambda: now[0])

    async def three_polls():
        await scheduler.tick()
        now[0] = datetime(2026, 12, 5, 12)            # two hours later: the same rate comes back
        await scheduler.tick()
        now[0] = datetime(2026, 12, 6, 12)            # Sunday: still Friday's rate
        await scheduler.tick()

    asyncio.run(three_polls())

    with factory() as db:
        asset = db.query(Asset).one()
        assert db.query(PricePoint).count() == 1 and asset.failure_count == 0
    engine.dispose()


def test_a_currency_pair_can_be_created_over_the_api(client, auth):
    response = client.post("/api/v1/assets", headers=auth, json={"name": "Euro", "source": "frankfurter", "source_ref": "EUR/RON"})
    assert response.status_code == 201
    asset = response.json()
    assert asset["quote_currency"] == "RON" and asset["refresh_seconds"] == 3600
    wrong = client.post("/api/v1/assets", headers=auth, json={"name": "x", "source": "frankfurter", "source_ref": "euro"})
    assert wrong.status_code == 422


def test_backfill_loads_history_once_and_the_demo_alerts_sit_around_the_latest_rate(db):
    history = [(date(2026, 12, 1), 5.00), (date(2026, 12, 2), 5.02), (date(2026, 12, 3), 5.04)]
    fetch = lambda base, quote, start, **kwargs: history          # noqa: E731  (a stand-in for the real HTTP call)
    settings = Settings(_env_file=None)

    first = backfill_fx_session(db, settings, "EUR/RON", fetch=fetch)
    again = backfill_fx_session(db, settings, "EUR/RON", fetch=fetch)
    assert (first["created"], first["imported"], first["skipped"]) == (True, 3, 0)
    assert (again["created"], again["imported"], again["skipped"]) == (False, 0, 3)

    add_fx_demo_alerts(db, "EUR/RON")
    add_fx_demo_alerts(db, "EUR/RON")                              # a second call adds nothing
    asset = db.query(Asset).one()
    from app.models import AlertRule
    thresholds = sorted(rule.threshold for rule in db.query(AlertRule).filter_by(asset_id=asset.id))
    assert thresholds == [round(5.04 * 0.995, 4), round(5.04 * 1.005, 4)]


def test_history_request_asks_for_one_pair_and_returns_sorted_days():
    from app.sources import fetch_fx_history
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(dict(request.url.params))
        return httpx.Response(200, json=[
            {"date": "2026-12-02", "base": "EUR", "quote": "RON", "rate": 5.02},
            {"date": "2026-12-01", "base": "EUR", "quote": "RON", "rate": 5.00},
        ])

    client = httpx.Client(transport=httpx.MockTransport(handler))
    rates = fetch_fx_history("EUR", "RON", date(2026, 12, 1), client=client)
    assert rates == [(date(2026, 12, 1), 5.00), (date(2026, 12, 2), 5.02)]
    assert seen == [{"from": "2026-12-01", "base": "EUR", "quotes": "RON"}]
