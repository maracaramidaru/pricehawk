"""Failure handling for calls to other systems: retry with exponential backoff and a circuit breaker."""
import asyncio
import time
from typing import Awaitable, Callable, TypeVar

T = TypeVar("T")


class CircuitBreaker:
    """
    closed    -> calls flow; `failure_threshold` consecutive failures open the circuit
    open      -> calls are refused immediately for `cooldown_seconds`
    half-open -> after the cooldown ONE trial call is allowed; success closes, failure re-opens
    It protects both sides: we stop hammering a dead endpoint, and we stop waiting on timeouts.
    """

    def __init__(self, failure_threshold: int = 5, cooldown_seconds: float = 60.0, clock: Callable[[], float] = time.monotonic):
        self.failure_threshold = failure_threshold
        self.cooldown_seconds = cooldown_seconds
        self._clock = clock
        self._failures = 0
        self._opened_at: float | None = None
        self._trial_in_flight = False

    @property
    def state(self) -> str:
        if self._opened_at is None:
            return "closed"
        if self._clock() - self._opened_at >= self.cooldown_seconds:
            return "half-open"
        return "open"

    def allow(self) -> bool:
        state = self.state
        if state == "closed":
            return True
        if state == "half-open" and not self._trial_in_flight:
            self._trial_in_flight = True
            return True
        return False

    def record_success(self) -> None:
        self._failures = 0
        self._opened_at = None
        self._trial_in_flight = False

    def record_failure(self) -> None:
        self._failures += 1
        self._trial_in_flight = False
        if self._failures >= self.failure_threshold or self._opened_at is not None:
            self._opened_at = self._clock()


async def retry_async(
    operation: Callable[[], Awaitable[T]],
    *,
    attempts: int,
    base_delay: float,
    should_retry: Callable[[Exception], bool] = lambda exc: True,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> T:
    """Run `operation` up to `attempts` times, waiting base_delay, 2*base_delay, 4*base_delay... between tries."""
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            return await operation()
        except Exception as exc:
            last_error = exc
            if attempt == attempts or not should_retry(exc):
                break
            await sleep(base_delay * 2 ** (attempt - 1))
    assert last_error is not None
    raise last_error
