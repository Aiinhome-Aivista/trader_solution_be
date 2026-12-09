from functools import lru_cache

from app.core.config import get_settings
from app.llm.client import OpenAICompatClient
from app.llm.errors import LLMError, LLMUnavailable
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
    gemini = None
    if s.gemini_api_key and s.gemini_api_key.get_secret_value():
        gemini = OpenAICompatClient("gemini", s.gemini_base_url, s.gemini_model, s.gemini_api_key.get_secret_value(), s.llm_timeout_seconds)
    local = OpenAICompatClient("local", s.local_llm_base_url, s.local_llm_model, None, s.llm_timeout_seconds)
    mode = s.llm_provider.lower()
    if mode == "gemini":
        order = [gemini] if gemini else []
    elif mode == "local":
        order = [local]
    else:  # auto
        order = [p for p in (gemini, local) if p]
    return LLMRouter(order)


@lru_cache
def get_llm() -> LLMRouter:
    return build_router()
