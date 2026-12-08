"""Application settings, read from environment variables / a .env file (12-factor style)."""
from pydantic_settings import BaseSettings, SettingsConfigDict


DEFAULT_SECRET = "change-me-in-.env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "RateHawk"
    version: str = "2.0.0"
    environment: str = "development"
    log_level: str = "INFO"
    database_url: str = "sqlite:///./pricehawk.db"
    secret_key: str = DEFAULT_SECRET
    cors_origins: list[str] = []

    # An API key you choose yourself; created at startup if missing. This is how a deployment without a
    # shell (e.g. a free hosting plan) gets its first key without exposing an open sign-up endpoint.
    bootstrap_api_key: str | None = None

    # Public demo: at every startup, loads real exchange-rate history for DEMO_FX_PAIRS (hosting plans with an
    # ephemeral disk start from an empty database after each restart).
    demo_mode: bool = False
    # Comma-separated currency pairs added (with a year of real history) in demo mode, e.g. "EUR/RON,USD/RON".
    # Empty = no network access at startup.
    demo_fx_pairs: str = ""

    # Public address of this service (e.g. https://pricehawk-demo.onrender.com). In demo mode the app registers a webhook
    # to its own /hooks/receive so the whole alert -> signed webhook -> receiver chain is visible. Empty = not registered.
    public_url: str = ""

    # Real exchange rates (Frankfurter, no API key). `frankfurter_providers` optionally restricts the data source,
    # e.g. "ecb"; leave empty for the API's default.
    frankfurter_base_url: str = "https://api.frankfurter.dev/v2"
    frankfurter_providers: str = ""

    scheduler_enabled: bool = True
    scheduler_tick_seconds: float = 5.0

    http_timeout_seconds: float = 5.0
    webhook_max_attempts: int = 3
    webhook_backoff_seconds: float = 0.5
    webhook_breaker_threshold: int = 5
    webhook_breaker_cooldown_seconds: float = 60.0
    # SSRF protection: webhooks may only target public internet addresses. Set to true ONLY for local testing
    # (a receiver on 127.0.0.1 or host.docker.internal).
    webhook_allow_private_targets: bool = False

    rate_limit_enabled: bool = True
    rate_limit_per_minute: int = 600
    max_import_rows: int = 10000

    @property
    def is_production(self) -> bool:
        return self.environment.strip().lower() == "production"

    @property
    def demo_fx_pair_list(self) -> list[str]:
        return [pair.strip().upper() for pair in self.demo_fx_pairs.split(",") if pair.strip()]

    @property
    def http_bootstrap_enabled(self) -> bool:
        """POST /auth/keys without a key (first-key bootstrap) is a local-development convenience only."""
        return not self.is_production

    @property
    def webhooks_require_https(self) -> bool:
        return self.is_production
