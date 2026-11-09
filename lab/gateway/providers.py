"""Calls to model providers.

The provider API key is read from the gateway's environment at call time and sent
only to the provider. It never appears in a response to the agent or in an event.
"""

import time
from dataclasses import dataclass
from typing import Any

import httpx

from lab import provider_keys
from lab.gateway.config import Provider

PROVIDER_TIMEOUT_S = 120.0


@dataclass
class ProviderResult:
    status_code: int
    body: dict[str, Any] | None
    latency_ms: int
    error: str | None = None  # set when the provider could not be reached or misbehaved

    @property
    def ok(self) -> bool:
        return self.error is None and self.status_code == 200 and self.body is not None


class ProviderUnavailable(Exception):
    pass


def call_provider(
    client: httpx.Client, provider: Provider, provider_name: str, body: dict[str, Any]
) -> ProviderResult:
    if provider.kind == "mock":
        return _mock_completion(body)
    key = provider_keys.provider_key(provider_name, provider.key_env)
    if not key:
        raise ProviderUnavailable(f"no API key configured for provider {provider_name!r}")
    url = provider.base_url.rstrip("/") + "/chat/completions"
    started = time.monotonic()
    try:
        response = client.post(
            url,
            json=body,
            headers={"Authorization": f"Bearer {key}"},
            timeout=PROVIDER_TIMEOUT_S,
        )
    except httpx.HTTPError as exc:
        return ProviderResult(
            status_code=0,
            body=None,
            latency_ms=_ms_since(started),
            error=f"{type(exc).__name__} contacting {provider_name}",
        )
    latency = _ms_since(started)
    try:
        parsed = response.json()
    except ValueError:
        return ProviderResult(
            status_code=response.status_code,
            body=None,
            latency_ms=latency,
            error=f"{provider_name} returned a non-JSON response",
        )
    if not isinstance(parsed, dict):
        return ProviderResult(response.status_code, None, latency, "response is not an object")
    return ProviderResult(status_code=response.status_code, body=parsed, latency_ms=latency)


def _ms_since(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _mock_completion(body: dict[str, Any]) -> ProviderResult:
    """A deterministic fake completion that reports the maximum possible output usage.

    Reporting `max_tokens` completion tokens makes budget tests worst-case: actual cost
    is as close to the reservation as a real call could get.
    """
    messages = body.get("messages") or []
    last = messages[-1].get("content", "") if messages and isinstance(messages[-1], dict) else ""
    max_tokens = int(body.get("max_tokens") or 1)
    prompt_tokens = sum(len(str(m.get("content", ""))) for m in messages if isinstance(m, dict))
    text = f"mock reply to: {str(last)[:200]}"
    return ProviderResult(
        status_code=200,
        latency_ms=0,
        body={
            "id": "mock-completion",
            "object": "chat.completion",
            "model": body.get("model", "mock"),
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": text},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": max_tokens,
                "total_tokens": prompt_tokens + max_tokens,
                "prompt_cache_hit_tokens": 0,
                "prompt_cache_miss_tokens": prompt_tokens,
            },
        },
    )
