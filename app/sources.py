import math
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol

import httpx

from app.errors import UnprocessableError
from app.resilience import CircuitBreaker


@dataclass(frozen=True)
class Quote:
    price: float
    as_of: datetime


class SourceError(Exception):
    pass


class PriceSource(Protocol):
    name: str

    async def fetch(self, ref: str | None) -> Quote: ...


_FX_REF = re.compile(r"^([A-Z]{3})/([A-Z]{3})$")
DEFAULT_FRANKFURTER_URL = "https://api.frankfurter.dev/v2"


def parse_fx_ref(ref: str | None) -> tuple[str, str]:
    match = _FX_REF.match(ref or "")
    if not match:
        raise UnprocessableError("frankfurter source_ref must look like 'EUR/RON' (base/quote, 3-letter codes)")
    base, quote = match.groups()
    if base == quote:
        raise UnprocessableError("base and quote currencies must differ")
    return base, quote


def _valid_rate(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise SourceError(f"Frankfurter returned an invalid rate: {value!r}")
    return float(value)


def _valid_day(value: object) -> date:
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        raise SourceError(f"Frankfurter returned an invalid date: {value!r}") from None


def parse_rate(payload: object) -> tuple[date, float]:
    if not isinstance(payload, dict):
        raise SourceError("Frankfurter returned an unexpected response shape")
    return _valid_day(payload.get("date")), _valid_rate(payload.get("rate"))


def parse_rates(payload: object) -> list[tuple[date, float]]:
    if not isinstance(payload, list):
        raise SourceError("Frankfurter returned an unexpected response shape")
    return sorted(parse_rate(item) for item in payload)


class FrankfurterSource:
    name = "frankfurter"

    def __init__(
        self, base_url: str = DEFAULT_FRANKFURTER_URL, timeout: float = 5.0, providers: str = "",
        client: httpx.AsyncClient | None = None, breaker: CircuitBreaker | None = None,
    ):
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._providers = providers
        self._client = client
        self._breaker = breaker or CircuitBreaker(failure_threshold=3, cooldown_seconds=120.0)

    @property
    def breaker_state(self) -> str:
        return self._breaker.state

    async def fetch(self, ref: str | None) -> Quote:
        base, quote = parse_fx_ref(ref)
        if not self._breaker.allow():
            raise SourceError("Frankfurter is temporarily skipped after repeated failures (circuit open)")
        try:
            day, rate = await self._get_rate(base, quote)
        except SourceError:
            self._breaker.record_failure()
            raise
        self._breaker.record_success()
        # stamped with the day of the rate, not with the current time
        return Quote(price=rate, as_of=datetime(day.year, day.month, day.day))

    async def _get_rate(self, base: str, quote: str) -> tuple[date, float]:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self._timeout, follow_redirects=False)
        params = {"providers": self._providers} if self._providers else None
        try:
            response = await self._client.get(f"{self._base_url}/rate/{base}/{quote}", params=params)
        except httpx.HTTPError as exc:
            raise SourceError(f"Frankfurter request failed: {type(exc).__name__}") from None
        if response.status_code != 200:
            raise SourceError(f"Frankfurter answered HTTP {response.status_code}")
        try:
            payload = response.json()
        except ValueError:
            raise SourceError("Frankfurter did not return JSON") from None
        return parse_rate(payload)

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None


def fetch_fx_history(
    base: str, quote: str, start: date, *, base_url: str = DEFAULT_FRANKFURTER_URL, providers: str = "",
    timeout: float = 20.0, client: httpx.Client | None = None,
) -> list[tuple[date, float]]:
    params = {"from": start.isoformat(), "base": base, "quotes": quote}
    if providers:
        params["providers"] = providers
    owned = client is None
    client = client or httpx.Client(timeout=timeout, follow_redirects=False)
    try:
        response = client.get(f"{base_url.rstrip('/')}/rates", params=params)
        if response.status_code != 200:
            raise SourceError(f"Frankfurter answered HTTP {response.status_code}")
        return parse_rates(response.json())
    except httpx.HTTPError as exc:
        raise SourceError(f"Frankfurter request failed: {type(exc).__name__}") from None
    except ValueError:
        raise SourceError("Frankfurter did not return JSON") from None
    finally:
        if owned:
            client.close()


class SourceRegistry:
    def __init__(self, sources: dict[str, PriceSource]):
        self._sources = sources

    def get(self, name: str) -> PriceSource:
        try:
            return self._sources[name]
        except KeyError:
            raise SourceError(f"no rate source named '{name}'") from None

    def names(self) -> list[str]:
        return sorted(self._sources)

    async def aclose(self) -> None:
        for source in self._sources.values():
            closer = getattr(source, "aclose", None)
            if closer is not None:
                await closer()


def build_sources(settings=None) -> SourceRegistry:
    from app.config import Settings
    settings = settings or Settings(_env_file=None)
    return SourceRegistry({
        "frankfurter": FrankfurterSource(
            base_url=settings.frankfurter_base_url, timeout=settings.http_timeout_seconds,
            providers=settings.frankfurter_providers,
        ),
    })
