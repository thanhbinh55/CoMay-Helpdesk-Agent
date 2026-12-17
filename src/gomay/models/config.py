"""Choose models from the environment or the git-ignored `.env` file."""

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .base import ModelClient, ModelInfo
from .fallback import FallbackModel
from .limiter import RateLimited
from .openai_compat import OpenAICompatModel

ROOT = Path(__file__).resolve().parents[3]


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Provider:
    base_url: str
    key_names: tuple[str, ...]
    info: ModelInfo
    extra_body: dict[str, Any] = field(default_factory=dict)
    per_minute: int | None = None


PROVIDERS = {
    # https://www.fit.hcmus.edu.vn/llm-services/ lists nominal prices, used for the daily quota.
    "fitai": Provider(
        "https://api-fit.hcmus.edu.vn/v1",
        ("FITAI_API_KEY", "API_KEY"),
        ModelInfo("Qwen-27B", 65_536, 4_000, 0.40, 1.00),
        per_minute=110,  # The key allows 120. Retries need some room.
    ),
    "deploy": Provider(
        "https://api-cdn.deploy.com/api/v1",
        ("DEPLOY_API_KEY",),
        ModelInfo(
            "deepseek-ai/deepseek-v4.1-flash-1017", 1_000_000, 4_000, 0.10, 0.35, cached_price=0.003
        ),
        # With reasoning off, 6 of 48 Vietnamese answers had broken words. With "low" none did.
        {"reasoning_effort": "low"},
    ),
    "deploy-1214": Provider(
        "https://api-cdn.deploy.com/api/v1",
        ("DEPLOY_API_KEY",),
        ModelInfo(
            "deepseek-ai/deepseek-v4.1-flash-1214", 1_000_000, 4_000, 0.10, 0.35, cached_price=0.003
        ),
        {"reasoning_effort": "low"},
    ),
}


def load_env(path: Path = ROOT / ".env") -> None:
    """Read KEY=VALUE lines. Real environment variables win."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        key, found, value = line.partition("=")
        key = key.strip()
        if found and key and not key.startswith("#"):
            os.environ.setdefault(key, value.strip().strip("\"'"))


def model_from_env() -> ModelClient:
    """`GOMAY_PROVIDER=fitai,deploy` uses the first and falls back to the second.

    Without it, `MODEL_API_KEY` selects an explicit endpoint, then the first provider with a key is used.
    """
    load_env()
    names = [n.strip() for n in os.environ.get("GOMAY_PROVIDER", "").split(",") if n.strip()]
    if not names:
        found = [name for name, provider in PROVIDERS.items() if _key(provider)]
        names = ["custom"] if os.environ.get("MODEL_API_KEY") else found[:1]
    if not names:
        raise ConfigError("Chưa có khóa model. Sao chép .env.example thành .env rồi điền khóa.")
    models = [_client(name) for name in names]
    return models[0] if len(models) == 1 else FallbackModel(models)


def _key(provider: Provider) -> str | None:
    return next((v for name in provider.key_names if (v := os.environ.get(name))), None)


def _client(name: str) -> ModelClient:
    provider = _custom() if name == "custom" else PROVIDERS.get(name)
    if provider is None:
        known = ", ".join([*PROVIDERS, "custom"])
        raise ConfigError(f"GOMAY_PROVIDER không có {name!r}. Chọn trong: {known}.")
    key = _key(provider)
    if not key:
        raise ConfigError(f"{name} cần {' hoặc '.join(provider.key_names)} trong .env.")
    model = OpenAICompatModel(
        provider.info, api_key=key, base_url=provider.base_url, extra_body=provider.extra_body
    )
    return RateLimited(model, provider.per_minute) if provider.per_minute else model


def _custom() -> Provider:
    """`MODEL_ID`, `MODEL_API_KEY` and `MODEL_BASE_URL`, the names from `.env.example`."""
    fit = PROVIDERS["fitai"]
    url = (os.environ.get("MODEL_BASE_URL") or fit.base_url).rstrip("/")
    model = os.environ.get("MODEL_ID") or fit.info.name
    # The standard FIT-AI endpoint can also be configured through the v1 variables.
    if (
        url == fit.base_url
        and model == fit.info.name
        and not (os.getenv("MODEL_CONTEXT_WINDOW") or os.getenv("MODEL_MAX_OUTPUT_TOKENS"))
    ):
        return Provider(url, ("MODEL_API_KEY",), fit.info, per_minute=fit.per_minute)
    return Provider(
        url,
        ("MODEL_API_KEY",),
        ModelInfo(
            model,
            int(os.environ.get("MODEL_CONTEXT_WINDOW", 64_000)),
            int(os.environ.get("MODEL_MAX_OUTPUT_TOKENS", 4_000)),
        ),
    )
