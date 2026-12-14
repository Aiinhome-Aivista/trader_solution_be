"""OpenRouter (https://openrouter.ai) through its OpenAI-compatible chat API. The key never leaves the backend."""
from app.core.config import Settings
from app.llm.client import OpenAICompatClient


def build_openrouter(s: Settings) -> OpenAICompatClient | None:
    key = s.openrouter_api_key.get_secret_value() if s.openrouter_api_key else ""
    if not key:
        return None
    headers = {"HTTP-Referer": s.openrouter_site_url, "X-Title": s.openrouter_app_name}  # optional app attribution
    return OpenAICompatClient("openrouter", s.openrouter_base_url, s.openrouter_model, key, s.llm_timeout_seconds,
                              max_retries=s.llm_max_retries, extra_headers=headers)
