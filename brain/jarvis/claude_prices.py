"""List prices of every chat model the brain calls (every model but the voice): worker jobs, control jobs,
look_closely and summaries, on Anthropic, OpenAI, Google and xAI.

The cost is a list-price estimate from the token counts of one response, not a bill. A model that is
not in ``PRICES`` is unpriced: ``estimate_cost`` returns None for it. The one exception is a response
whose provider reported its own cost (``Usage.cost_usd``, set only for OpenRouter, whose model ids are
free text that no price table can cover): that figure is the cost.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Usage:
    """The token counts of one model response, or a sum of them.

    ``cost_usd`` is the cost in USD the provider reported for this one response, or None. A sum has
    None: ``estimate_cost`` takes the usage of one response.
    """

    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    cost_usd: float | None = None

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
    """USD per million tokens. ``cache_write`` is the cache write: the 5-minute write on Claude, the only one
    the brain uses there, and the 30-minute retention on OpenAI.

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
    # Read on 2026-12-20 from the same page.
    "claude-fable-5-2": Price(input=8.00, output=40.00, cache_write=10.00, cache_read=0.20),
    # Read on 2026-12-20 from https://developers.openai.com/api/docs/pricing and each model's page
    # (https://developers.openai.com/api/docs/models/<id>): above 272,000 input tokens a request pays
    # the long-context prices.
    "gpt-6.3-astra": Price(
        input=8.00, output=40.00, cache_write=10.00, cache_read=0.40,
        long_prompt_over=272_000,
        long_prompt=Price(input=16.00, output=60.00, cache_write=20.00, cache_read=0.80),
    ),
    "gpt-6.2-sol": Price(
        input=2.00, output=10.00, cache_write=2.50, cache_read=0.10,
        long_prompt_over=272_000,
        long_prompt=Price(input=4.00, output=15.00, cache_write=5.00, cache_read=0.20),
    ),
    "gpt-6.1-terra": Price(
        input=1.00, output=5.00, cache_write=1.25, cache_read=0.05,
        long_prompt_over=272_000,
        long_prompt=Price(input=2.00, output=7.50, cache_write=2.50, cache_read=0.10),
    ),
    "gpt-6-luna": Price(
        input=0.10, output=0.50, cache_write=0.125, cache_read=0.01,
        long_prompt_over=272_000,
        long_prompt=Price(input=0.20, output=0.75, cache_write=0.25, cache_read=0.02),
    ),
    # Read on 2026-12-20 from https://aistudio.google.com/docs/pricing (input, output, cached input).
    # No cache-write charge is listed; usage reports no cache writes.
    "gemini-4-carbon": Price(input=4.00, output=20.00, cache_write=4.00, cache_read=0.20),
    "gemini-4-neon": Price(input=3.00, output=15.00, cache_write=3.00, cache_read=0.15),
    "gemini-4-hydrogen": Price(input=1.50, output=7.50, cache_write=1.50, cache_read=0.075),
    "gemini-helium": Price(input=1.50, output=7.50, cache_write=1.50, cache_read=0.075),
    # Read on 2026-12-20 from https://docs.grok.com/docs/models/grok-4.7 and
    # https://docs.grok.com/docs/models/grok-4.3: a prompt that reaches 200,000 tokens pays the higher
    # prices. No cache-write charge is listed; usage reports no cache writes.
    "grok-4.7": Price(
        input=2.00, output=6.00, cache_write=2.00, cache_read=0.50,
        long_prompt_over=199_999,
        long_prompt=Price(input=4.00, output=12.00, cache_write=4.00, cache_read=1.00),
    ),
    "grok-4.3": Price(
        input=1.25, output=2.50, cache_write=1.25, cache_read=0.20,
        long_prompt_over=199_999,
        long_prompt=Price(input=2.50, output=5.00, cache_write=2.50, cache_read=0.40),
    ),
}


def estimate_cost(model: str, usage: Usage) -> float | None:
    """The cost in USD of one response's ``usage`` on ``model``, or None when the model is unpriced.

    The cost the provider reported (``usage.cost_usd``) comes first; otherwise the list price. A model
    priced by prompt length is priced on this response's own prompt, so ``usage`` must be the usage of
    one response, not a sum over several.
    """
    if usage.cost_usd is not None:
        return usage.cost_usd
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
