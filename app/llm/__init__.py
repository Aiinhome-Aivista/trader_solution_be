"""LLM access. Code computes the numbers; the model only interprets or narrates them."""
from app.llm.errors import LLMError, LLMUnavailable
from app.llm.router import get_llm
from app.llm.types import LLMResult, ToolCall

__all__ = ["LLMError", "LLMResult", "LLMUnavailable", "ToolCall", "get_llm"]
