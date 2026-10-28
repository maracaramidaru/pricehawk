"""Pure-logic units: circuit breaker, retry, simulator, event bus, API keys, webhook signatures."""
import asyncio
import random
import threading

import pytest

from app.errors import ConflictError, UnprocessableError
from app.events import EventBus, PriceRecorded
from app.resilience import CircuitBreaker, retry_async
from app.services import auth
from app.services.webhooks import sign, verify_signature
from app.sources import SimulatorSource, parse_sim_ref
from app.timeutil import utcnow


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def test_breaker_opens_after_threshold_then_half_opens_then_recovers():
    clock = FakeClock()
    breaker = CircuitBreaker(failure_threshold=3, cooldown_seconds=10, clock=clock)
    assert breaker.state == "closed" and breaker.allow()
    for _ in range(3):
        breaker.record_failure()
    assert breaker.state == "open" and not breaker.allow()
    clock.now = 9.9
    assert not breaker.allow()
    clock.now = 10.0
    assert breaker.state == "half-open"
    assert breaker.allow()
    assert not breaker.allow()
    breaker.record_success()
    assert breaker.state == "closed" and breaker.allow()


def test_breaker_failed_trial_reopens():
    clock = FakeClock()
    breaker = CircuitBreaker(failure_threshold=1, cooldown_seconds=5, clock=clock)
    breaker.record_failure()
    clock.now = 5
    assert breaker.allow()
    breaker.record_failure()
    assert breaker.state == "open" and not breaker.allow()
    clock.now = 10
    assert breaker.state == "half-open"


def test_success_resets_the_failure_count():
    breaker = CircuitBreaker(failure_threshold=3, cooldown_seconds=5, clock=FakeClock())
    breaker.record_failure(); breaker.record_failure(); breaker.record_success(); breaker.record_failure()
    assert breaker.state == "closed"


def test_retry_uses_exponential_backoff_and_stops_on_success():
    delays, calls = [], []

    async def sleep(seconds):
        delays.append(seconds)

    async def operation():
        calls.append(1)
        if len(calls) < 3:
            raise ConnectionError("boom")
        return "ok"

    assert asyncio.run(retry_async(operation, attempts=5, base_delay=0.5, sleep=sleep)) == "ok"
    assert delays == [0.5, 1.0] and len(calls) == 3


def test_retry_gives_up_and_respects_should_retry():
    async def always_fails():
        raise ValueError("nope")

    with pytest.raises(ValueError):
        asyncio.run(retry_async(always_fails, attempts=3, base_delay=0, sleep=lambda s: asyncio.sleep(0)))

    calls = []

    async def not_retryable():
        calls.append(1)
        raise KeyError("x")

    with pytest.raises(KeyError):
        asyncio.run(retry_async(not_retryable, attempts=5, base_delay=0, should_retry=lambda e: False))
    assert len(calls) == 1


def test_simulator_is_deterministic_with_a_seed_and_never_collapses():
    a, b = SimulatorSource(random.Random(7)), SimulatorSource(random.Random(7))
    qa = [asyncio.run(a.fetch("100@0.05", None)).price for _ in range(3)]
    qb = [asyncio.run(b.fetch("100@0.05", None)).price for _ in range(3)]
    assert qa == qb
    price = asyncio.run(SimulatorSource(random.Random(1)).fetch("100@0.5", 1.0)).price
    assert price >= 20.0


@pytest.mark.parametrize("ref", ["abc", "100", "0@0.01", "100@0", "100@0.9", "-5@0.1"])
def test_bad_simulator_refs(ref):
    with pytest.raises(UnprocessableError):
        parse_sim_ref(ref)


def _start_loop():
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    return loop, thread


def _event():
    return PriceRecorded(1, "x", 2.0, 1.0, utcnow(), "RON", "manual")


def test_event_bus_runs_handlers_on_the_loop_and_isolates_failures():
    loop, thread = _start_loop()
    try:
        bus, seen = EventBus(), []

        async def good(event):
            seen.append(event.price)

        async def broken(event):
            raise RuntimeError("subscriber bug")

        bus.subscribe(PriceRecorded, broken)
        bus.subscribe(PriceRecorded, good)
        bus.bind_loop(loop)
        bus.publish(_event())
        assert bus.wait_idle(3)
        assert seen == [2.0]
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(2)


def test_event_bus_without_a_loop_is_a_safe_noop():
    bus = EventBus()
    bus.subscribe(PriceRecorded, lambda e: None)
    bus.publish(_event())


def test_api_keys_are_stored_hashed_and_verifiable(db):
    key, raw = auth.create_key(db, "secret", "laptop")
    db.commit()
    assert raw.startswith("phk_") and key.key_hash != raw and raw not in key.key_hash
    assert auth.verify_key(db, "secret", raw).id == key.id
    assert auth.verify_key(db, "other-secret", raw) is None
    assert auth.verify_key(db, "secret", raw + "x") is None


def test_cannot_revoke_the_last_active_key(db):
    first, _ = auth.create_key(db, "s", "one")
    second, _ = auth.create_key(db, "s", "two")
    db.commit()
    auth.revoke_key(db, first.id)
    with pytest.raises(ConflictError):
        auth.revoke_key(db, second.id)


def test_signature_roundtrip_tamper_and_replay():
    body = b'{"a":1}'
    header = sign("s3cret", 1000, body)
    assert verify_signature("s3cret", "1000", body, header, now=1000)
    assert not verify_signature("s3cret", "1000", b'{"a":2}', header, now=1000)
    assert not verify_signature("wrong", "1000", body, header, now=1000)
    assert not verify_signature("s3cret", "1000", body, header, now=1000 + 301)
    assert not verify_signature("s3cret", "abc", body, header, now=1000)
