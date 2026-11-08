import pytest

from lab.gateway.config import Model, load_providers
from lab.gateway.pricing import actual_nusd, input_tokens_upper_bound, reservation_nusd

MODEL = Model(
    provider="x",
    upstream="x",
    price_in_per_m=0.14,
    price_in_cached_per_m=0.0028,
    price_out_per_m=0.28,
    max_output=8192,
)


def test_repo_providers_file_is_valid():
    config = load_providers()
    assert "deepseek-flash" in config.models
    assert config.providers[config.models["deepseek-flash"].provider].kind == "openai"


def test_prices_in_nano_dollars():
    # 1M input tokens at $0.14 = 140,000,000 nUSD; 1M output at $0.28 = 280,000,000 nUSD
    usage = {"prompt_tokens": 1_000_000, "completion_tokens": 1_000_000}
    assert actual_nusd(MODEL, usage) == 420_000_000


def test_cache_hits_are_cheaper():
    usage = {
        "prompt_tokens": 1000,
        "completion_tokens": 0,
        "prompt_cache_hit_tokens": 1000,
        "prompt_cache_miss_tokens": 0,
    }
    assert actual_nusd(MODEL, usage) == 2800  # 1000 * 0.0028 * 1000
    assert actual_nusd(MODEL, {"prompt_tokens": 1000, "completion_tokens": 0}) == 140_000


@pytest.mark.parametrize(
    "usage",
    [
        {},
        {"prompt_tokens": 1},
        {"prompt_tokens": "x", "completion_tokens": 1},
        {"prompt_tokens": -1, "completion_tokens": 0},
    ],
)
def test_unknown_usage_returns_none(usage):
    assert actual_nusd(MODEL, usage) is None


@pytest.mark.parametrize(
    "text", ["hello world " * 50, "שלום עולם " * 50, "你好世界" * 50, "🙂" * 50]
)
def test_input_bound_is_at_least_one_token_per_byte(text):
    body = {"messages": [{"role": "user", "content": text}]}
    assert input_tokens_upper_bound(body) >= len(text.encode("utf-8"))


def test_reservation_covers_worst_case_actual():
    body = {"messages": [{"role": "user", "content": "x" * 1000}]}
    bound = input_tokens_upper_bound(body)
    reserved = reservation_nusd(MODEL, bound, 500)
    worst = actual_nusd(MODEL, {"prompt_tokens": bound, "completion_tokens": 500})
    assert reserved >= worst
    assert reserved == pytest.approx(worst * 1.2, rel=0.001)
