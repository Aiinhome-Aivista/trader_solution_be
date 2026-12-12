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

    # Fundamentals (financial statements). Keys stay server-side; providers without a key are skipped.
    fmp_api_key: SecretStr | None = None
    fmp_base_url: str = "https://financialmodelingprep.com/stable"
    finnhub_api_key: SecretStr | None = None
    finnhub_base_url: str = "https://finnhub.io/api/v1"
    fundamentals_provider_order: str = "fmp,finnhub,yahoo"  # first provider with data wins
    fundamentals_cache_ttl_seconds: int = 6 * 3600  # Redis / in-process response cache
    fundamentals_db_fresh_seconds: int = 24 * 3600  # DB rows younger than this are served without calling a provider

    # Fundamentals (financial statements). Keys stay server-side; providers without a key are skipped.
    fmp_api_key: SecretStr | None = None
    fmp_base_url: str = "https://financialmodelingprep.com/stable"
    finnhub_api_key: SecretStr | None = None
    finnhub_base_url: str = "https://finnhub.io/api/v1"
    fundamentals_provider_order: str = "fmp,finnhub,yahoo"  # first provider with data wins
    fundamentals_cache_ttl_seconds: int = 6 * 3600  # Redis / in-process response cache
    fundamentals_db_fresh_seconds: int = 24 * 3600  # DB rows younger than this are served without calling a provider

    access_token_minutes: int = 15
    refresh_token_days: int = 14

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
