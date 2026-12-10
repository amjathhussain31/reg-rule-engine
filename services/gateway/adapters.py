"""Provider adapters. Everything OpenAI-compatible (vLLM, Ollama, most clouds) uses one adapter."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

import httpx


class ProviderError(Exception):
    def __init__(self, message: str, retryable: bool = True):
        super().__init__(message)
        self.retryable = retryable


@dataclass
class ProviderResult:
    content: str
    usage: dict = field(default_factory=dict)


class ProviderAdapter(ABC):
    id: str

    @abstractmethod
    async def complete(self, model_name: str, messages: list[dict], temperature: float,
                       max_tokens: int | None) -> ProviderResult: ...


class OpenAICompatibleAdapter(ProviderAdapter):
    def __init__(self, id: str, base_url: str, api_key: str | None = None, timeout_s: float = 60.0,
                 client: httpx.AsyncClient | None = None):
        self.id, self.base_url, self.api_key = id, base_url.rstrip("/"), api_key
        self._client = client or httpx.AsyncClient(timeout=timeout_s)

    async def complete(self, model_name, messages, temperature, max_tokens):
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        body = {"model": model_name, "messages": messages, "temperature": temperature}
        if max_tokens:
            body["max_tokens"] = max_tokens
        try:
            resp = await self._client.post(f"{self.base_url}/v1/chat/completions", json=body, headers=headers)
        except httpx.HTTPError as e:
            raise ProviderError(f"{self.id}: transport error: {e!r}") from e
        if resp.status_code == 429 or resp.status_code >= 500:
            raise ProviderError(f"{self.id}: HTTP {resp.status_code}")
        if resp.status_code >= 400:
            raise ProviderError(f"{self.id}: HTTP {resp.status_code}", retryable=False)
        try:
            data = resp.json()
            return ProviderResult(data["choices"][0]["message"]["content"], data.get("usage", {}))
        except (KeyError, IndexError, ValueError, TypeError, AttributeError) as e:
            raise ProviderError(f"{self.id}: malformed response", retryable=False) from e


class FakeAdapter(ProviderAdapter):
    """Deterministic adapter for tests and local demos."""

    def __init__(self, id: str, reply: str = "ok", fail: bool = False, tokens: int = 10):
        self.id, self.reply, self.fail, self.tokens = id, reply, fail, tokens
        self.calls: list[dict] = []

    async def complete(self, model_name, messages, temperature, max_tokens):
        self.calls.append({"model": model_name, "messages": messages, "temperature": temperature})
        if self.fail:
            raise ProviderError(f"{self.id}: simulated outage")
        return ProviderResult(f"{self.reply}:{model_name}", {"total_tokens": self.tokens})
