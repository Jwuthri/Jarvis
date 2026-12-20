"""List prices of the Claude models the brain calls, shared by worker jobs, control jobs, look_closely and summaries.

The cost is a list-price estimate from the token counts of one Messages API response, not a bill. A
model that is not in ``PRICES`` is unpriced: ``estimate_cost`` returns None for it.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Usage:
    """The token counts of a Messages API response, or a sum of them."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
            self.cache_creation_input_tokens + other.cache_creation_input_tokens,
            self.cache_read_input_tokens + other.cache_read_input_tokens,
        )

    @property
    def total_input(self) -> int:
        """The prompt length: uncached input, cache writes and cache reads."""
        return self.input_tokens + self.cache_creation_input_tokens + self.cache_read_input_tokens

    def as_dict(self) -> dict[str, int]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_creation_input_tokens": self.cache_creation_input_tokens,
            "cache_read_input_tokens": self.cache_read_input_tokens,
        }


@dataclass(frozen=True, slots=True)
class Price:
    """USD per million tokens. ``cache_write`` is the 5-minute cache write, the only cache the brain uses.

    A model priced by prompt length has ``long_prompt``: the prices of a request whose prompt (input,
    cache writes and cache reads) is over ``long_prompt_over`` tokens.
    """

    input: float
    output: float
    cache_write: float
    cache_read: float
    long_prompt_over: int | None = None
    long_prompt: Price | None = None

    def __post_init__(self) -> None:
        if (self.long_prompt_over is None) != (self.long_prompt is None):
            raise ValueError("long_prompt_over and long_prompt are given together or not at all")

    def for_prompt(self, prompt_tokens: int) -> Price:
        if self.long_prompt is not None and self.long_prompt_over is not None and prompt_tokens > self.long_prompt_over:
            return self.long_prompt
        return self


# Read on 2026-12-19 from https://platform.claude.com/docs/en/about-claude/pricing.md (first-party
# Claude API, global routing). claude-sonnet-5 is the server-side refusal fallback of claude-sonnet-5-5.
PRICES: dict[str, Price] = {
    "claude-opus-5-5": Price(input=4.00, output=20.00, cache_write=5.00, cache_read=0.20),
    "claude-sonnet-5-5": Price(input=2.00, output=10.00, cache_write=2.50, cache_read=0.10),
    "claude-sonnet-5": Price(input=2.00, output=10.00, cache_write=2.50, cache_read=0.20),
    "claude-haiku-5-5": Price(
        input=0.10, output=0.50, cache_write=0.125, cache_read=0.01,
        long_prompt_over=100_000,
        long_prompt=Price(input=0.50, output=2.50, cache_write=0.625, cache_read=0.05),
    ),
}


def estimate_cost(model: str, usage: Usage) -> float | None:
    """The list-price cost in USD of one response's ``usage`` on ``model``, or None when the model is unpriced.

    A model priced by prompt length is priced on this response's own prompt, so ``usage`` must be the
    usage of one response, not a sum over several.
    """
    price = PRICES.get(model)
    if price is None:
        return None
    price = price.for_prompt(usage.total_input)
    return (
        usage.input_tokens * price.input
        + usage.cache_creation_input_tokens * price.cache_write
        + usage.cache_read_input_tokens * price.cache_read
        + usage.output_tokens * price.output
    ) / 1_000_000
