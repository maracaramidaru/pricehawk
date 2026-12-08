"""Pydantic v2 models = the API contract. Input is validated strictly; output timestamps are always ISO-8601 UTC ('...Z')."""
from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, PlainSerializer, field_validator, model_validator

from app.errors import UnprocessableError
from app.sources import DEFAULT_SIM_REF, parse_fx_ref, parse_sim_ref
from app.timeutil import iso_z, to_utc_naive

UtcDatetime = Annotated[
    datetime,
    AfterValidator(to_utc_naive),
    PlainSerializer(iso_z, return_type=str, when_used="json"),
]
Price = Annotated[float, Field(gt=0, lt=1_000_000_000)]
Direction = Literal["below", "above"]
WebhookEvent = Literal["alert.triggered", "price.recorded"]


def _check_http_url(value: str) -> str:
    value = value.strip()
    if not value.lower().startswith(("http://", "https://")) or len(value) > 2048 or " " in value:
        raise ValueError("must be a valid http(s) URL")
    return value


HttpUrlStr = Annotated[str, AfterValidator(_check_http_url)]


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class AssetCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    url: HttpUrlStr | None = None
    source: Literal["manual", "simulator", "frankfurter"] = "manual"
    source_ref: str | None = Field(default=None, max_length=60)
    quote_currency: str = Field(default="RON", pattern=r"^[A-Z]{3}$")
    refresh_seconds: int | None = Field(default=None, ge=1, le=86_400)
    initial_price: Price | None = None

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("name must not be blank")
        return value

    @model_validator(mode="after")
    def _source_rules(self):
        if self.source == "simulator":
            self.source_ref = self.source_ref or DEFAULT_SIM_REF
            try:
                parse_sim_ref(self.source_ref)
            except UnprocessableError as exc:
                raise ValueError(exc.detail) from None
            self.refresh_seconds = self.refresh_seconds or 30
        elif self.source == "frankfurter":
            try:
                _, quote = parse_fx_ref(self.source_ref)
            except UnprocessableError as exc:
                raise ValueError(exc.detail) from None
            self.quote_currency = quote           # the price of EUR/RON is in RON, whatever the client sent
            self.refresh_seconds = self.refresh_seconds or 3600
        else:
            if self.source_ref is not None or self.refresh_seconds is not None:
                raise ValueError("source_ref and refresh_seconds only apply to automatic sources")
        return self


class AssetUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    url: HttpUrlStr | None = None
    refresh_seconds: int | None = Field(default=None, ge=1, le=86_400)


class AssetOut(ORM):
    id: int
    name: str
    url: str | None
    source: str
    source_ref: str | None
    quote_currency: str
    refresh_seconds: int | None
    next_poll_at: UtcDatetime | None
    created_at: UtcDatetime


class Page(BaseModel):
    total: int
    limit: int
    offset: int


class AssetPage(Page):
    items: list[AssetOut]


class PriceCreate(BaseModel):
    price: Price
    recorded_at: UtcDatetime | None = None


class PricePointOut(ORM):
    id: int
    asset_id: int
    price: float
    recorded_at: UtcDatetime


class PricePage(Page):
    items: list[PricePointOut]


class TriggeredAlertOut(BaseModel):
    rule_id: int
    direction: Direction
    threshold: float


class PriceRecordedOut(BaseModel):
    price_point: PricePointOut
    previous_price: float | None
    change: float | None
    change_percent: float | None
    is_latest: bool
    alerts_triggered: list[TriggeredAlertOut]


class ImportErrorOut(BaseModel):
    line: int
    error: str


class ImportResultOut(BaseModel):
    imported: int
    skipped_duplicates: int
    errors: list[ImportErrorOut]


class AlertCreate(BaseModel):
    asset_id: int
    direction: Direction
    threshold: Price


class AlertOut(ORM):
    id: int
    asset_id: int
    direction: str
    threshold: float
    is_active: bool
    last_triggered_at: UtcDatetime | None
    trigger_count: int
    created_at: UtcDatetime


class WebhookCreate(BaseModel):
    url: HttpUrlStr
    events: list[WebhookEvent] = Field(default=["alert.triggered"], min_length=1)

    @field_validator("events")
    @classmethod
    def _unique(cls, value: list[str]) -> list[str]:
        return sorted(set(value))


class WebhookOut(BaseModel):
    id: int
    url: str
    events: list[str]
    is_active: bool
    created_at: UtcDatetime


class WebhookCreated(WebhookOut):
    secret: str = Field(description="Shown ONCE. Use it to verify the X-PriceHawk-Signature header.")


class DeliveryOut(ORM):
    id: int
    webhook_id: int
    delivery_uuid: str
    event_type: str
    success: bool
    attempts: int
    status_code: int | None
    error: str | None
    duration_ms: int
    created_at: UtcDatetime


class ApiKeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class ApiKeyOut(ORM):
    id: int
    name: str
    key_prefix: str
    is_active: bool
    created_at: UtcDatetime
    last_used_at: UtcDatetime | None


class ApiKeyCreated(ApiKeyOut):
    key: str = Field(description="Shown ONCE. Send it in the X-API-Key header.")


class OverviewItem(BaseModel):
    id: int
    name: str
    url: str | None
    source: str
    quote_currency: str
    refresh_seconds: int | None
    current_price: float | None
    previous_price: float | None
    change: float | None
    change_percent: float | None
    direction: Literal["up", "down", "same", "new", "none"]
    min_price: float | None
    max_price: float | None
    points: int
    last_price_at: UtcDatetime | None
    is_lowest: bool
    alerts_active: int
    alerts_met: int


class PriceChangeOut(BaseModel):
    asset_id: int
    asset_name: str
    recorded_at: UtcDatetime
    price: float
    previous_price: float
    difference: float
    change_percent: float | None


class VolatilityOut(BaseModel):
    asset_id: int
    asset_name: str
    moves: int
    ups: int
    downs: int
    flat: int
    avg_abs_change_percent: float | None
    biggest_rise_percent: float | None
    biggest_drop_percent: float | None


class OhlcOut(BaseModel):
    bucket: UtcDatetime
    open: float
    high: float
    low: float
    close: float
    points: int


class MovingAveragePoint(BaseModel):
    recorded_at: UtcDatetime
    price: float
    sma: float | None


class AssetSummaryOut(BaseModel):
    asset_id: int
    asset_name: str
    source: str
    quote_currency: str
    min_price: float | None
    max_price: float | None
    avg_price: float | None
    points: int
    last_recorded_at: UtcDatetime | None


class ErrorLogOut(ORM):
    id: int
    request_id: str | None
    method: str | None
    endpoint: str
    status_code: int
    error_message: str
    created_at: UtcDatetime


class HealthOut(BaseModel):
    status: Literal["ok", "degraded"]
    database: Literal["up", "down"]
    version: str
    environment: str
    uptime_seconds: float


class InfoOut(BaseModel):
    app: str
    version: str
    environment: str
    scheduler_enabled: bool
    scheduler_last_tick_at: UtcDatetime | None
    scheduler_polled_total: int
    sources: list[str]
    websocket_clients: int
    rate_limit_per_minute: int | None
