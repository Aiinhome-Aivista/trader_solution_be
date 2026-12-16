from functools import lru_cache

from app.core.config import get_settings
from app.llm.client import OllamaGenerateClient, OpenAICompatClient
from app.llm.errors import LLMError, LLMUnavailable
from app.llm.providers.openrouter import build_openrouter
from app.llm.types import LLMResult

LLMClient = OpenAICompatClient | OllamaGenerateClient


class LLMRouter:
    """Tries providers in order; moves on only when one is unavailable, not when it rejects the request."""

    def __init__(self, providers: list[LLMClient]):
        self.providers = providers

    def chat(self, messages: list[dict], **kw) -> LLMResult:
        if not self.providers:
            raise LLMUnavailable("no LLM provider configured")
        last: LLMUnavailable | None = None
        for p in self.providers:
            try:
                return p.chat(messages, **kw)
            except LLMUnavailable as e:
                last = e
        raise last or LLMError("no provider answered")


def build_router() -> LLMRouter:
    s = get_settings()
    retries = s.llm_max_retries
    available: dict[str, LLMClient] = {}
    if (c := build_openrouter(s)) is not None:
        available["openrouter"] = c
    if s.gemini_api_key and s.gemini_api_key.get_secret_value():
        available["gemini"] = OpenAICompatClient("gemini", s.gemini_base_url, s.gemini_model, s.gemini_api_key.get_secret_value(),
                                                 s.llm_timeout_seconds, max_retries=retries)

    local_url = (s.llm_api_url or s.local_llm_base_url).strip()
    local_model = (s.llm_model or s.local_llm_model).strip()
    if local_url.rstrip("/").endswith("/api/generate"):
        available["local"] = OllamaGenerateClient("local", local_url, local_model, s.llm_timeout_seconds, max_retries=min(retries, 1))
    else:
        available["local"] = OpenAICompatClient("local", local_url, local_model, None, s.llm_timeout_seconds,
                                                max_retries=min(retries, 1))

    switch = s.llm_mode.lower().strip()
    mode = s.llm_provider.lower().strip()
    fallbacks = [x.strip().lower() for x in s.llm_fallback_providers.split(",") if x.strip()]

    if switch == "local":
        names = ["local"]
    elif switch == "prod":
        if mode in ("gemini", "openrouter") and mode in available:
            prod_primary = mode
        elif "gemini" in available:
            prod_primary = "gemini"
        elif "openrouter" in available:
            prod_primary = "openrouter"
        else:
            prod_primary = mode if mode in ("gemini", "openrouter") else "gemini"
        prod_fallbacks = [f for f in fallbacks if f != "local"]
        names = list(dict.fromkeys([prod_primary, *prod_fallbacks]))
    elif s.llm_api_url and s.llm_api_url.strip():
        names = ["local"]
    elif mode == "auto":  # legacy: everything that is configured, in this order
        names = [n for n in ("openrouter", "gemini", "local") if n in available]
    else:
        names = list(dict.fromkeys([mode, *fallbacks]))
    return LLMRouter([available[n] for n in names if n in available])


@lru_cache
def get_llm() -> LLMRouter:
    return build_router()
