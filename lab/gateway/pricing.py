"""Cost of a model call, in integer nano-dollars.

`reservation_nusd` is an upper bound on what a call can cost; `actual_nusd` is what
the provider says it cost. The bound holds because a request can never use more
input tokens than its prompt has bytes (byte-level tokenizers emit at most one
token per byte), plus a fixed allowance for the chat template.
"""

import json
import math
from decimal import Decimal
from typing import Any

from lab.gateway.config import Model

TEMPLATE_TOKENS_PER_MESSAGE = 16
TEMPLATE_TOKENS_BASE = 64
DEFAULT_SAFETY_MARGIN = Decimal("0.20")


def _nusd(tokens: int, price_per_m: float) -> Decimal:
    # USD per million tokens * 1e9 nano / 1e6 tokens = price * 1000 nano-dollars per token
    return Decimal(tokens) * Decimal(str(price_per_m)) * 1000


def input_tokens_upper_bound(body: dict[str, Any]) -> int:
    """Upper bound on prompt tokens for an OpenAI-style chat request body."""
    prompt_parts = {k: body[k] for k in ("messages", "tools", "tool_choice") if k in body}
    encoded = json.dumps(prompt_parts, ensure_ascii=False).encode("utf-8")
    messages = body.get("messages") or []
    return len(encoded) + TEMPLATE_TOKENS_BASE + TEMPLATE_TOKENS_PER_MESSAGE * len(messages)


def reservation_nusd(
    model: Model,
    input_tokens: int,
    max_output_tokens: int,
    safety_margin: Decimal = DEFAULT_SAFETY_MARGIN,
) -> int:
    worst = _nusd(input_tokens, model.price_in_per_m) + _nusd(
        max_output_tokens, model.price_out_per_m
    )
    return math.ceil(worst * (1 + safety_margin))


def actual_nusd(model: Model, usage: dict[str, Any]) -> int | None:
    """Cost from a provider `usage` object, or None if it cannot be determined."""
    try:
        prompt = int(usage["prompt_tokens"])
        completion = int(usage["completion_tokens"])
    except (KeyError, TypeError, ValueError):
        return None
    if prompt < 0 or completion < 0:
        return None
    hit = usage.get("prompt_cache_hit_tokens")
    miss = usage.get("prompt_cache_miss_tokens")
    if isinstance(hit, int) and isinstance(miss, int) and hit >= 0 and miss >= 0:
        cost_in = _nusd(miss, model.price_in_per_m) + _nusd(hit, model.price_in_cached_per_m)
    else:  # no cache breakdown: charge every prompt token at the full price
        cost_in = _nusd(prompt, model.price_in_per_m)
    return math.ceil(cost_in + _nusd(completion, model.price_out_per_m))
