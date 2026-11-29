"""List prices for estimating what a chat call would cost. The free tier itself bills nothing."""

from dataclasses import dataclass

from app.services.providers.base import TokenUsage

_TOKENS_PER_UNIT = 1_000_000


@dataclass(frozen=True, slots=True)
class ModelPrice:
    """US dollars per million tokens."""

    input: float
    output: float


# Read from https://console.groq.com/docs/model/qwen/qwen3.8-27b on 2026-11-29.
# A model that isn't listed gets no estimate; never guess a price.
_PRICES = {"qwen/qwen3.8-27b": ModelPrice(input=0.80, output=4.00)}


def estimate_cost(model: str | None, usage: TokenUsage) -> dict[str, float] | None:
    price = _PRICES.get(model) if model is not None else None
    if price is None:
        return None
    return {
        "input": usage.prompt_tokens * price.input / _TOKENS_PER_UNIT,
        "output": usage.completion_tokens * price.output / _TOKENS_PER_UNIT,
    }
