"""Provider and model configuration (providers.yaml)."""

import json
import os
import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

DEFAULT_PROVIDERS_PATH = Path(__file__).resolve().parents[2] / "providers.yaml"


PEAK_WINDOW = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)$")


class Provider(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["openai", "mock"]
    base_url: str = ""
    key_env: str = ""
    # Daily windows (UTC, "HH:MM-HH:MM") when the provider charges its peak prices.
    # Outside them a model's `off_peak` prices apply. Empty: always peak prices.
    peak_hours_utc: list[str] = Field(default_factory=list)
    # Where the gateway reads the account balance, and in which provider's format.
    balance_url: str = ""
    balance_format: Literal["deepseek", "openrouter"] = "deepseek"
    # A public list of the provider's models and prices (OpenRouter's format), from which
    # models can be added in the UI.
    catalog_url: str = ""
    # The provider reports what it charged for each call in `usage.cost` (USD; OpenRouter
    # does). Calls are then settled at that cost, not at the model's per-token prices,
    # which can be above what is charged (OpenRouter's prices vary with the upstream it
    # routes to and the hour). Reservations still use the model's prices.
    cost_in_usage: bool = False

    @model_validator(mode="after")
    def _check_windows(self) -> "Provider":
        for window in self.peak_hours_utc:
            if not PEAK_WINDOW.match(window):
                raise ValueError(f"peak window {window!r} must look like 01:00-04:00 (UTC)")
        return self


class OffPeakPrices(BaseModel):
    model_config = ConfigDict(extra="forbid")
    price_in_per_m: float = Field(ge=0)
    price_in_cached_per_m: float = Field(ge=0)
    price_out_per_m: float = Field(ge=0)


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: str
    upstream: str
    price_in_per_m: float = Field(ge=0)
    price_in_cached_per_m: float = Field(ge=0)
    price_out_per_m: float = Field(ge=0)
    max_output: int = Field(gt=0)
    prices_checked: str = ""
    # Sampling parameters the lab may send for this model (see lab/gateway/sampling.py).
    sampling_params: list[str] = Field(default_factory=list)
    # Prices outside the provider's peak hours (the prices above are the peak ones).
    off_peak: OffPeakPrices | None = None


class ProvidersConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    providers: dict[str, Provider]
    models: dict[str, Model]

    @model_validator(mode="after")
    def _check_references(self) -> "ProvidersConfig":
        for name, model in self.models.items():
            if model.provider not in self.providers:
                raise ValueError(f"model {name!r} uses unknown provider {model.provider!r}")
            if model.price_in_cached_per_m > model.price_in_per_m:
                raise ValueError(f"model {name!r}: cached input price exceeds input price")
            off = model.off_peak
            if off and (
                off.price_in_per_m > model.price_in_per_m
                or off.price_in_cached_per_m > model.price_in_cached_per_m
                or off.price_out_per_m > model.price_out_per_m
            ):
                # The reservation is priced at peak: off-peak must never cost more.
                raise ValueError(f"model {name!r}: an off-peak price exceeds its peak price")
        for name, provider in self.providers.items():
            if provider.kind == "openai" and not (provider.base_url and provider.key_env):
                raise ValueError(f"provider {name!r} needs base_url and key_env")
        return self


def extra_models_path() -> Path:
    """Models added from the UI: on the lab's data disk, merged into providers.yaml."""
    return Path(os.environ.get("FISHBOWL_EXTRA_MODELS", "/data/models.json"))


def extra_models() -> dict:
    try:
        data = json.loads(extra_models_path().read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def load_providers(path: str | os.PathLike[str] | None = None) -> ProvidersConfig:
    target = path or os.environ.get("FISHBOWL_PROVIDERS") or DEFAULT_PROVIDERS_PATH
    with open(target, encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    extras = extra_models() if path is None else {}
    for name, model in extras.items():
        data["models"].setdefault(name, model)  # providers.yaml wins on a clash
    try:
        return ProvidersConfig.model_validate(data)
    except ValueError:
        if not extras:
            raise
        for name in extras:  # a bad added model must not take the lab down
            if data["models"].get(name) is extras[name]:
                del data["models"][name]
        return ProvidersConfig.model_validate(data)
