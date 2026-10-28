"""
Automatic price sources (Strategy pattern). The scheduler only knows the `PriceSource` protocol, so a new
source (a file, an HTTP API, ...) is one class plus one line in `build_sources`.
Only an offline, deterministic-when-seeded market simulator ships: it needs no network and cannot be blocked.
"""
import random
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from app.errors import UnprocessableError
from app.timeutil import utcnow

DEFAULT_SIM_REF = "100@0.01"
_SIM_REF = re.compile(r"^(\d+(?:\.\d+)?)@(\d*\.?\d+)$")


@dataclass(frozen=True)
class Quote:
    price: float
    as_of: datetime


class SourceError(Exception):
    """A source could not produce a price. The scheduler records it and retries with backoff."""


class PriceSource(Protocol):
    name: str

    async def fetch(self, ref: str | None, last_price: float | None) -> Quote: ...


def parse_sim_ref(ref: str | None) -> tuple[float, float]:
    """'start@volatility', e.g. '120.5@0.02' = starts at 120.5, moves ~2% per tick."""
    match = _SIM_REF.match(ref or DEFAULT_SIM_REF)
    if not match:
        raise UnprocessableError("simulator source_ref must look like '<start_price>@<volatility>', e.g. '100@0.01'")
    start, volatility = float(match.group(1)), float(match.group(2))
    if start <= 0:
        raise UnprocessableError("simulator start price must be > 0")
    if not 0.0001 <= volatility <= 0.5:
        raise UnprocessableError("simulator volatility must be between 0.0001 and 0.5")
    return start, volatility


class SimulatorSource:
    """Random walk: next = last * (1 + N(0, volatility)), floored at 20% of the start price so it never hits 0."""
    name = "simulator"

    def __init__(self, rng: random.Random | None = None):
        self._rng = rng or random.Random()

    async def fetch(self, ref: str | None, last_price: float | None) -> Quote:
        start, volatility = parse_sim_ref(ref)
        base = last_price if last_price else start
        price = max(start * 0.2, base * (1 + self._rng.gauss(0, volatility)))
        return Quote(price=round(price, 4), as_of=utcnow())


class SourceRegistry:
    def __init__(self, sources: dict[str, PriceSource]):
        self._sources = sources

    def get(self, name: str) -> PriceSource:
        try:
            return self._sources[name]
        except KeyError:
            raise SourceError(f"no price source named '{name}'") from None

    def names(self) -> list[str]:
        return sorted(self._sources)


def build_sources() -> SourceRegistry:
    return SourceRegistry({"simulator": SimulatorSource()})
