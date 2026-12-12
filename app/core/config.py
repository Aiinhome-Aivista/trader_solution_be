from functools import lru_cache

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: str = "development"
    secret_key: str = Field(min_length=32)

    mysql_host: str = "localhost"
    mysql_port: int = 3306
    mysql_user: str
    mysql_password: str
    mysql_database: str
    mysql_test_database: str | None = None

    redis_url: str = "redis://localhost:6379/0"
    cors_origins: str = "http://localhost:5173"

    # LLM: "gemini" (cloud), "local" (any OpenAI-compatible server: Ollama, LM Studio, llama.cpp) or
    # "auto" (Gemini when a key is set, falling back to the local server if Gemini is unreachable).
    llm_provider: str = "auto"
    gemini_api_key: SecretStr | None = None
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    gemini_model: str = "gemini-2.5-flash"
    local_llm_base_url: str = "http://localhost:11434/v1"  # Ollama default
    local_llm_model: str = "llama3.1:8b"
    llm_timeout_seconds: float = 60.0
    llm_daily_token_budget: int = 200_000  # per user per UTC day; 0 disables the check

    finnhub_api_key: SecretStr | None = None
    fmp_api_key: SecretStr | None = None
    news_timeout_seconds: float = 10.0

    # Per-module News & Events cache TTLs (seconds)
    ttl_market_news_seconds: int = 180
    ttl_company_news_seconds: int = 180
    ttl_economic_calendar_seconds: int = 300
    ttl_earnings_seconds: int = 600
    ttl_dividends_seconds: int = 900
    ttl_ipos_seconds: int = 900
    ttl_corporate_actions_seconds: int = 900
    ttl_fundamentals_seconds: int = 3600

    # Keyless event providers (verified; see docs/event-provider-verification.md). Each can be switched off in .env.
    events_showmytrades_enabled: bool = True
    events_ipos_markets_enabled: bool = True
    events_xflot_enabled: bool = True
    events_fed_calendar_enabled: bool = True
    events_ecb_calendar_enabled: bool = True
    events_ons_calendar_enabled: bool = True
    events_census_calendar_enabled: bool = True
    events_bea_calendar_enabled: bool = True
    sec_user_agent: str = ""  # operator contact required by SEC fair-access; EDGAR provider stays off while unset/invalid
    events_sec_edgar_enabled: bool = True
    # Unlicensed/non-commercial sources (Yahoo) are for local development only unless explicitly enabled.
    events_allow_unlicensed_providers: bool | None = None  # None => allowed outside production only
    events_http_timeout_seconds: float = 8.0
    events_http_max_retries: int = 2  # retries after the first attempt; hard-capped at 3
    events_stale_after_seconds: int = 3600  # data older than this is flagged stale in API responses

    access_token_minutes: int = 15
    refresh_token_days: int = 14

    @property
    def unlicensed_providers_allowed(self) -> bool:
        """Sources whose terms forbid commercial use (e.g. Yahoo) run only in development unless explicitly enabled."""
        v = self.events_allow_unlicensed_providers
        return (not self.is_production) if v is None else v

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    def database_url(self, database: str | None = None) -> URL:
        """Built with URL.create so passwords containing @ : / are escaped correctly."""
        return URL.create(
            "mysql+pymysql",
            username=self.mysql_user,
            password=self.mysql_password,
            host=self.mysql_host,
            port=self.mysql_port,
            database=database or self.mysql_database,
            query={"charset": "utf8mb4"},
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
