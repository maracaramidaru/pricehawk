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

    # first API key, chosen by you (needed on hosting without a shell)
    bootstrap_api_key: str | None = None

    # demo: at startup, load a year of real rates for DEMO_FX_PAIRS (the free host wipes the disk on restart)
    demo_mode: bool = False
    demo_fx_pairs: str = ""

    # address of this service; in demo mode the app registers its own /hooks/receive as a webhook
    public_url: str = ""

    frankfurter_base_url: str = "https://api.frankfurter.dev/v2"
    frankfurter_providers: str = ""

    scheduler_enabled: bool = True
    scheduler_tick_seconds: float = 5.0

    http_timeout_seconds: float = 5.0
    webhook_max_attempts: int = 3
    webhook_backoff_seconds: float = 0.5
    webhook_breaker_threshold: int = 5
    webhook_breaker_cooldown_seconds: float = 60.0
    # local testing only: lets webhooks point to 127.0.0.1
    webhook_allow_private_targets: bool = False

    rate_limit_enabled: bool = True
    rate_limit_per_minute: int = 600

    @property
    def is_production(self) -> bool:
        return self.environment.strip().lower() == "production"

    @property
    def demo_fx_pair_list(self) -> list[str]:
        return [pair.strip().upper() for pair in self.demo_fx_pairs.split(",") if pair.strip()]

    @property
    def http_bootstrap_enabled(self) -> bool:
        return not self.is_production

    @property
    def webhooks_require_https(self) -> bool:
        return self.is_production
