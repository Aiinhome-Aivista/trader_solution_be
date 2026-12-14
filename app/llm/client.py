"""One client for every OpenAI-compatible chat endpoint: Gemini's compatibility endpoint, Ollama, LM Studio, llama.cpp."""
import json
import logging
import time

import httpx

from app.llm.errors import LLMError, LLMUnavailable
from app.llm.types import LLMResult, ToolCall

log = logging.getLogger("app.llm")


class OpenAICompatClient:
    def __init__(self, name: str, base_url: str, model: str, api_key: str | None = None, timeout: float = 60.0,
                 transport: httpx.BaseTransport | None = None, *, max_retries: int = 0, extra_headers: dict[str, str] | None = None,
                 backoff: float = 0.6):
        self.name = name
        self.model = model
        self.max_retries = max(0, max_retries)
        self.backoff = backoff
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        headers.update({k: v for k, v in (extra_headers or {}).items() if v})
        self._http = httpx.Client(base_url=base_url.rstrip("/"), headers=headers, timeout=timeout, transport=transport)

    def chat(self, messages: list[dict], *, tools: list[dict] | None = None, json_mode: bool = False,
             temperature: float = 0.2, max_tokens: int = 1024, model: str | None = None) -> LLMResult:
        body: dict = {"model": model or self.model, "messages": messages, "temperature": temperature, "max_tokens": max_tokens}
        if tools:
            body["tools"] = tools
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        started = time.monotonic()
        attempt = 0
        while True:
            try:
                result = self._once(body)
                # Metadata only: never the prompt, the completion or any header.
                log.info("llm ok provider=%s model=%s tokens=%d/%d ms=%d attempts=%d", self.name, result.model,
                         result.prompt_tokens, result.completion_tokens, (time.monotonic() - started) * 1000, attempt + 1)
                return result
            except LLMUnavailable as e:
                if attempt >= self.max_retries:
                    log.warning("llm unavailable provider=%s model=%s reason=%s attempts=%d", self.name, body["model"], e, attempt + 1)
                    raise
                attempt += 1
                time.sleep(self.backoff * (2 ** (attempt - 1)))  # transient only: 429, 5xx, timeouts, connection errors

    def _once(self, body: dict) -> LLMResult:
        try:
            r = self._http.post("/chat/completions", json=body)
        except httpx.TimeoutException:
            raise LLMUnavailable(f"{self.name}: timed out") from None
        except httpx.HTTPError as e:  # connect, protocol
            raise LLMUnavailable(f"{self.name}: {type(e).__name__}") from None
        if r.status_code == 429 or r.status_code >= 500:
            raise LLMUnavailable(f"{self.name}: HTTP {r.status_code}")
        if r.status_code in (401, 403):
            raise LLMError(f"{self.name}: the API key was rejected (HTTP {r.status_code})")
        if r.status_code == 404:
            raise LLMError(f"{self.name}: model '{body['model']}' is not available from this provider (HTTP 404)")
        if r.status_code >= 400:
            # Provider error text can echo request details; keep only a short snippet and never the headers.
            raise LLMError(f"{self.name}: HTTP {r.status_code} {r.text[:200]}")
        try:
            data = r.json()
        except ValueError:
            raise LLMError(f"{self.name}: response was not JSON") from None
        return self._parse(data)

    def _parse(self, data: dict) -> LLMResult:
        if isinstance(data, dict) and data.get("error"):  # OpenRouter reports upstream failures as HTTP 200 + {"error": {...}}
            err = data["error"] if isinstance(data["error"], dict) else {}
            code = err.get("code")
            code = int(code) if str(code).isdigit() else 0
            if code == 429 or code >= 500:
                raise LLMUnavailable(f"{self.name}: upstream error {code}")
            raise LLMError(f"{self.name}: {str(err.get('message', 'provider error'))[:160]}")
        try:
            msg = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError):
            raise LLMError(f"{self.name}: unexpected response shape") from None
        calls = []
        for i, tc in enumerate(msg.get("tool_calls") or []):
            fn = tc.get("function") or {}
            raw = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw) if isinstance(raw, str) else dict(raw)
            except (ValueError, TypeError):
                args = {}
            calls.append(ToolCall(id=tc.get("id") or f"call_{i}", name=fn.get("name", ""), arguments=args))
        u = data.get("usage") or {}
        return LLMResult(text=msg.get("content") or "", tool_calls=calls, provider=self.name, model=data.get("model") or self.model,
                         prompt_tokens=int(u.get("prompt_tokens") or 0), completion_tokens=int(u.get("completion_tokens") or 0))

    def available(self) -> bool:
        """Cheap reachability probe (lists models); used by the status endpoint, never by request paths."""
        try:
            return self._http.get("/models", timeout=3).status_code < 500
        except httpx.HTTPError:
            return False
