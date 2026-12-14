from functools import lru_cache

from app.core.config import get_settings
from app.llm.client import OpenAICompatClient
from app.llm.errors import LLMError, LLMUnavailable
from app.llm.providers.openrouter import build_openrouter
from app.llm.types import LLMResult


class LLMRouter:
    """Tries providers in order; moves on only when one is unavailable, not when it rejects the request."""

    def __init__(self, providers: list[OpenAICompatClient]):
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
    available: dict[str, OpenAICompatClient] = {}
    if (c := build_openrouter(s)) is not None:
        available["openrouter"] = c
    if s.gemini_api_key and s.gemini_api_key.get_secret_value():
        available["gemini"] = OpenAICompatClient("gemini", s.gemini_base_url, s.gemini_model, s.gemini_api_key.get_secret_value(),
                                                 s.llm_timeout_seconds, max_retries=retries)
    available["local"] = OpenAICompatClient("local", s.local_llm_base_url, s.local_llm_model, None, s.llm_timeout_seconds,
                                            max_retries=min(retries, 1))
    mode = s.llm_provider.lower().strip()
    if mode == "auto":  # legacy: everything that is configured, in this order
        names = [n for n in ("openrouter", "gemini", "local") if n in available]
    else:
        fallbacks = [x.strip().lower() for x in s.llm_fallback_providers.split(",") if x.strip()]
        names = list(dict.fromkeys([mode, *fallbacks]))
    return LLMRouter([available[n] for n in names if n in available])


@lru_cache
def get_llm() -> LLMRouter:
    return build_router()
