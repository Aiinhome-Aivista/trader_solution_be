"""One client for every OpenAI-compatible chat endpoint: Gemini's compatibility endpoint, Ollama, LM Studio, llama.cpp."""
import json

import httpx

from app.llm.errors import LLMError, LLMUnavailable
from app.llm.types import LLMResult, ToolCall


class OpenAICompatClient:
    def __init__(self, name: str, base_url: str, model: str, api_key: str | None = None, timeout: float = 60.0,
                 transport: httpx.BaseTransport | None = None):
        self.name = name
        self.model = model
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._http = httpx.Client(base_url=base_url.rstrip("/"), headers=headers, timeout=timeout, transport=transport)

    def chat(self, messages: list[dict], *, tools: list[dict] | None = None, json_mode: bool = False,
             temperature: float = 0.2, max_tokens: int = 1024, model: str | None = None) -> LLMResult:
        body: dict = {"model": model or self.model, "messages": messages, "temperature": temperature, "max_tokens": max_tokens}
        if tools:
            body["tools"] = tools
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        try:
            r = self._http.post("/chat/completions", json=body)
        except httpx.HTTPError as e:  # connect, timeout, protocol
            raise LLMUnavailable(f"{self.name}: {type(e).__name__}") from None
        if r.status_code == 429 or r.status_code >= 500:
            raise LLMUnavailable(f"{self.name}: HTTP {r.status_code}")
        if r.status_code >= 400:
            # Provider error text can echo request details; keep only a short snippet and never the headers.
            raise LLMError(f"{self.name}: HTTP {r.status_code} {r.text[:200]}")
        return self._parse(r.json())

    def _parse(self, data: dict) -> LLMResult:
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
