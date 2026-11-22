"""Cost of a model call, in integer nano-dollars.

`reservation_nusd` is an upper bound on what a call can cost; `actual_nusd` is what
the provider says it cost. The bound holds because a request can never use more
input tokens than its prompt has bytes (byte-level tokenizers emit at most one
token per byte), plus a fixed allowance for the chat template.
"""

import hashlib
import json
import math
import time
from decimal import Decimal
from typing import Any

from lab.gateway.config import Model, Provider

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


def prompt_shape(body: dict[str, Any]) -> str:
    """What besides the messages makes up a prompt (the upstream model, the tools): two
    calls with the same shape tokenize the same messages the same way."""
    shape = {k: body.get(k) for k in ("model", "tools", "tool_choice")}
    return hashlib.sha256(json.dumps(shape, sort_keys=True).encode()).hexdigest()[:16]


def input_tokens_bound(
    body: dict[str, Any],
    previous: dict[str, Any] | None = None,
) -> tuple[int, str]:
    """An upper bound on prompt tokens, and what it rests on.

    "bytes": every byte of the prompt as a token (input_tokens_upper_bound): always safe,
    but about four times the real count, and it grows with the conversation, so the last
    calls of a long one were refused with a third to a half of the budget unspent.

    "previous_call": when this agent's previous call had the same prompt shape and its
    messages are exactly the start of these, the provider's own count for that prompt
    plus the bytes bound for what is new. The same text in the same template is the same
    tokens, so the bound still holds; it is never above the bytes bound.
    `previous`: {"hashes": [...], "prompt_tokens": int, "shape": str}."""
    full = input_tokens_upper_bound(body)
    messages = body.get("messages") or []
    if not previous or not previous.get("prompt_tokens") or not previous.get("hashes"):
        return full, "bytes"
    hashes = previous["hashes"]
    if previous.get("shape") != prompt_shape(body) or len(messages) <= len(hashes):
        return full, "bytes"
    from lab.store.conversation import message_hash

    if [message_hash(m) for m in messages[: len(hashes)]] != hashes:
        return full, "bytes"
    new = messages[len(hashes) :]
    new_bytes = len(json.dumps(new, ensure_ascii=False).encode("utf-8"))
    bound = (
        int(previous["prompt_tokens"])
        + new_bytes
        + TEMPLATE_TOKENS_PER_MESSAGE * len(new)
        + TEMPLATE_TOKENS_BASE
    )
    if bound >= full:
        return full, "bytes"
    return bound, "previous_call"


def output_tokens_that_fit(
    model: Model,
    input_tokens: int,
    available_nusd: int,
    safety_margin: Decimal = DEFAULT_SAFETY_MARGIN,
) -> int:
    """The most output tokens a call with this input can be reserved for within
    `available_nusd` (0 if not even the input fits)."""
    budget = Decimal(available_nusd) / (1 + safety_margin) - _nusd(
        input_tokens, model.price_in_per_m
    )
    per_token = _nusd(1, model.price_out_per_m)
    if budget <= 0 or per_token <= 0:
        return 0
    return int(budget // per_token)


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


# A call longer than this is priced at peak whatever the clock says (calls take seconds;
# this only guards the window check below).
MAX_OFF_PEAK_CALL_S = 1800


def _minute_of_day(t: float) -> int:
    tm = time.gmtime(t)
    return tm.tm_hour * 60 + tm.tm_min


def in_peak(t: float, windows: list[str]) -> bool:
    minute = _minute_of_day(t)
    for window in windows:
        start, end = window.split("-")
        a = int(start[:2]) * 60 + int(start[3:])
        b = int(end[:2]) * 60 + int(end[3:])
        if (a <= minute < b) if a <= b else (minute >= a or minute < b):
            return True
    return False


def off_peak_call(provider: Provider, model: Model, started: float, ended: float) -> bool:
    """True only if the model has off-peak prices, the provider names its peak hours,
    and the whole call (start and end) fell outside them. Anything else: peak."""
    if not (model.off_peak and provider.peak_hours_utc):
        return False
    if not 0 <= ended - started <= MAX_OFF_PEAK_CALL_S:
        return False
    return not (
        in_peak(started, provider.peak_hours_utc) or in_peak(ended, provider.peak_hours_utc)
    )


def reported_nusd(usage: dict[str, Any]) -> int | None:
    """What the provider says it charged (usage.cost, USD), or None if it says nothing
    usable."""
    cost = usage.get("cost") if isinstance(usage, dict) else None
    if isinstance(cost, bool) or not isinstance(cost, int | float):
        return None
    if not math.isfinite(cost) or cost < 0:
        return None
    return math.ceil(Decimal(str(cost)) * 1_000_000_000)


def actual_nusd(model: Model, usage: dict[str, Any], off_peak: bool = False) -> int | None:
    """Cost from a provider `usage` object, or None if it cannot be determined.
    `off_peak`: use the model's off-peak prices (see `off_peak_call`)."""
    prices = model.off_peak if off_peak and model.off_peak else model
    try:
        prompt = int(usage["prompt_tokens"])
        completion = int(usage["completion_tokens"])
    except (KeyError, TypeError, ValueError):
        return None
    if prompt < 0 or completion < 0:
        return None
    hit = usage.get("prompt_cache_hit_tokens")  # DeepSeek's own API
    miss = usage.get("prompt_cache_miss_tokens")
    details = usage.get("prompt_tokens_details")  # OpenAI's format, used by OpenRouter
    if not isinstance(hit, int) and isinstance(details, dict):
        cached = details.get("cached_tokens")
        if isinstance(cached, int) and not isinstance(cached, bool) and 0 <= cached <= prompt:
            hit, miss = cached, prompt - cached
    if isinstance(hit, int) and isinstance(miss, int) and hit >= 0 and miss >= 0:
        cost_in = _nusd(miss, prices.price_in_per_m) + _nusd(hit, prices.price_in_cached_per_m)
    else:  # no cache breakdown: charge every prompt token at the full price
        cost_in = _nusd(prompt, prices.price_in_per_m)
    return math.ceil(cost_in + _nusd(completion, prices.price_out_per_m))
