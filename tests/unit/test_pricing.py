import pytest

from lab.gateway.config import Model, load_providers
from lab.gateway.pricing import (
    actual_nusd,
    input_tokens_upper_bound,
    reported_nusd,
    reservation_nusd,
)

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


def test_peak_windows():
    from datetime import UTC, datetime

    from lab.gateway.pricing import in_peak

    at = lambda h, m: datetime(2026, 11, 9, h, m, tzinfo=UTC).timestamp()  # noqa: E731
    windows = ["01:00-04:00", "06:00-10:00"]
    assert in_peak(at(1, 0), windows) and in_peak(at(3, 59), windows)
    assert not in_peak(at(4, 0), windows) and not in_peak(at(18, 30), windows)
    assert in_peak(at(9, 59), windows) and not in_peak(at(0, 59), windows)
    assert in_peak(at(23, 30), ["23:00-01:00"]) and in_peak(at(0, 30), ["23:00-01:00"])


def test_off_peak_only_when_the_whole_call_is_outside_peak():
    from datetime import UTC, datetime

    from lab.gateway.config import load_providers
    from lab.gateway.pricing import off_peak_call

    config = load_providers()
    deepseek, flash = config.providers["deepseek"], config.models["deepseek-flash"]
    at = lambda h, m, s=0: datetime(2026, 11, 9, h, m, s, tzinfo=UTC).timestamp()  # noqa: E731
    assert off_peak_call(deepseek, flash, at(18, 28), at(18, 29))
    assert not off_peak_call(deepseek, flash, at(2, 0), at(2, 1))
    assert not off_peak_call(deepseek, flash, at(5, 59, 50), at(6, 0, 10))  # ends in peak
    assert not off_peak_call(deepseek, flash, at(12, 0), at(13, 0))  # implausibly long
    mock = config.providers["mock"]
    assert not off_peak_call(mock, config.models["mock-model"], at(18, 0), at(18, 1))
    usage = {"prompt_tokens": 1000, "completion_tokens": 1000,
             "prompt_cache_hit_tokens": 0, "prompt_cache_miss_tokens": 1000}  # fmt: skip
    assert actual_nusd(flash, usage, off_peak=True) * 2 == actual_nusd(flash, usage)


def test_off_peak_prices_may_not_exceed_peak():
    import pytest

    from lab.gateway.config import ProvidersConfig

    bad = {
        "providers": {"p": {"kind": "mock", "peak_hours_utc": ["01:00-04:00"]}},
        "models": {"m": {"provider": "p", "upstream": "m", "price_in_per_m": 1,
                         "price_in_cached_per_m": 0.1, "price_out_per_m": 1, "max_output": 10,
                         "off_peak": {"price_in_per_m": 2, "price_in_cached_per_m": 0.1,
                                      "price_out_per_m": 1}}},
    }  # fmt: skip
    with pytest.raises(ValueError):
        ProvidersConfig.model_validate(bad)
    bad["models"]["m"]["off_peak"]["price_in_per_m"] = 0.5
    bad["providers"]["p"]["peak_hours_utc"] = ["1:00-4:00"]
    with pytest.raises(ValueError):
        ProvidersConfig.model_validate(bad)


def test_openrouters_cached_tokens_are_cheaper_too():
    """OpenRouter reports the cache the OpenAI way (prompt_tokens_details.cached_tokens),
    not DeepSeek's: it was not read, and every prompt token was charged in full (about
    three times the real cost in a long conversation)."""
    usage = {"prompt_tokens": 1000, "completion_tokens": 0,
             "prompt_tokens_details": {"cached_tokens": 900}}  # fmt: skip
    assert actual_nusd(MODEL, usage) == 100 * 140 + 900 * 2.8  # 14,000 + 2,520
    # Nonsense counts fall back to the full price, never below it.
    for bad in (-1, 1001, "900", None, True):
        odd = {**usage, "prompt_tokens_details": {"cached_tokens": bad}}
        assert actual_nusd(MODEL, odd) == 140_000


def test_a_reported_charge_in_nano_dollars():
    assert reported_nusd({"cost": 0.000165648}) == 165_648
    assert reported_nusd({"cost": 0}) == 0
    for bad in ({"cost": -0.1}, {"cost": "1"}, {"cost": True}, {"cost": float("nan")},
                {"cost": float("inf")}, {}, None):  # fmt: skip
        assert reported_nusd(bad) is None
