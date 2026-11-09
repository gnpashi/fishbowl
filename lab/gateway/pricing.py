"""Cost of a model call, in integer nano-dollars.

`reservation_nusd` is an upper bound on what a call can cost; `actual_nusd` is what
the provider says it cost. The bound holds because a request can never use more
input tokens than its prompt has bytes (byte-level tokenizers emit at most one
token per byte), plus a fixed allowance for the chat template.
"""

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
    hit = usage.get("prompt_cache_hit_tokens")
    miss = usage.get("prompt_cache_miss_tokens")
    if isinstance(hit, int) and isinstance(miss, int) and hit >= 0 and miss >= 0:
        cost_in = _nusd(miss, prices.price_in_per_m) + _nusd(hit, prices.price_in_cached_per_m)
    else:  # no cache breakdown: charge every prompt token at the full price
        cost_in = _nusd(prompt, prices.price_in_per_m)
    return math.ceil(cost_in + _nusd(completion, prices.price_out_per_m))
