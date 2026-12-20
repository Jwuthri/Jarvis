"""The shared Claude price table and estimate_cost."""

import unittest

from jarvis import claude_prices
from jarvis.claude_prices import PRICES, Price, Usage, estimate_cost
from jarvis.worker import agent

MILLION = 1_000_000


class EstimateCostTest(unittest.TestCase):
    def test_each_kind_of_token_has_its_list_price(self) -> None:
        cases = {
            "claude-opus-5-5": (4.00, 20.00, 5.00, 0.20),
            "claude-sonnet-5-5": (2.00, 10.00, 2.50, 0.10),
            "claude-sonnet-5": (2.00, 10.00, 2.50, 0.20),
            "claude-haiku-5-5": (0.10, 0.50, 0.125, 0.01),
        }
        for model, (input_usd, output_usd, write_usd, read_usd) in cases.items():
            with self.subTest(model):
                # 100000 tokens each: under Haiku's long-prompt threshold for the input kinds.
                tenth = MILLION // 10
                self.assertAlmostEqual(estimate_cost(model, Usage(input_tokens=tenth)), input_usd / 10)
                self.assertAlmostEqual(estimate_cost(model, Usage(output_tokens=MILLION)), output_usd)
                self.assertAlmostEqual(estimate_cost(model, Usage(cache_creation_input_tokens=tenth)), write_usd / 10)
                self.assertAlmostEqual(estimate_cost(model, Usage(cache_read_input_tokens=tenth)), read_usd / 10)

    def test_haiku_prompts_over_100000_tokens_pay_the_higher_prices(self) -> None:
        at = Usage(input_tokens=60_000, cache_read_input_tokens=40_000, output_tokens=1000)
        over = Usage(input_tokens=60_001, cache_read_input_tokens=40_000, output_tokens=1000)
        self.assertAlmostEqual(estimate_cost("claude-haiku-5-5", at), (60_000 * 0.10 + 40_000 * 0.01 + 1000 * 0.50) / MILLION)
        self.assertAlmostEqual(estimate_cost("claude-haiku-5-5", over), (60_001 * 0.50 + 40_000 * 0.05 + 1000 * 2.50) / MILLION)
        # Output alone does not count towards the prompt length.
        self.assertAlmostEqual(estimate_cost("claude-haiku-5-5", Usage(output_tokens=200_000)), 200_000 * 0.50 / MILLION)

    def test_an_unknown_model_is_unpriced(self) -> None:
        self.assertIsNone(estimate_cost("claude-unknown", Usage(input_tokens=1)))

    def test_a_long_prompt_tier_needs_both_fields(self) -> None:
        with self.assertRaises(ValueError):
            Price(input=1, output=1, cache_write=1, cache_read=1, long_prompt_over=10)
        with self.assertRaises(ValueError):
            Price(input=1, output=1, cache_write=1, cache_read=1, long_prompt=Price(input=2, output=2, cache_write=2, cache_read=2))

    def test_usage_sums_and_totals(self) -> None:
        total = Usage(1, 2, 3, 4) + Usage(10, 20, 30, 40)
        self.assertEqual(total, Usage(11, 22, 33, 44))
        self.assertEqual(total.total_input, 11 + 33 + 44)
        self.assertEqual(total.as_dict(), {"input_tokens": 11, "output_tokens": 22, "cache_creation_input_tokens": 33, "cache_read_input_tokens": 44})

    def test_the_prices_of_the_other_providers(self) -> None:
        cases = {
            "claude-fable-5-2": (8.00, 40.00, 10.00, 0.20),
            "gpt-6.3-astra": (8.00, 40.00, 10.00, 0.40),
            "gpt-6.2-sol": (2.00, 10.00, 2.50, 0.10),
            "gpt-6.1-terra": (1.00, 5.00, 1.25, 0.05),
            "gpt-6-luna": (0.10, 0.50, 0.125, 0.01),
            "gemini-4-carbon": (4.00, 20.00, 4.00, 0.20),
            "gemini-4-neon": (3.00, 15.00, 3.00, 0.15),
            "gemini-4-hydrogen": (1.50, 7.50, 1.50, 0.075),
            "gemini-helium": (1.50, 7.50, 1.50, 0.075),
            "grok-4.7": (2.00, 6.00, 2.00, 0.50),
            "grok-4.3": (1.25, 2.50, 1.25, 0.20),
        }
        for model, (input_usd, output_usd, write_usd, read_usd) in cases.items():
            with self.subTest(model):
                tenth = MILLION // 10
                self.assertAlmostEqual(estimate_cost(model, Usage(input_tokens=tenth)), input_usd / 10)
                self.assertAlmostEqual(estimate_cost(model, Usage(output_tokens=MILLION)), output_usd)
                self.assertAlmostEqual(estimate_cost(model, Usage(cache_creation_input_tokens=tenth)), write_usd / 10)
                self.assertAlmostEqual(estimate_cost(model, Usage(cache_read_input_tokens=tenth)), read_usd / 10)

    def test_openai_long_prices_start_above_272000_prompt_tokens(self) -> None:
        cases = {
            "gpt-6.3-astra": (8.00, 16.00, 40.00, 60.00), "gpt-6.2-sol": (2.00, 4.00, 10.00, 15.00),
            "gpt-6.1-terra": (1.00, 2.00, 5.00, 7.50), "gpt-6-luna": (0.10, 0.20, 0.50, 0.75),
        }
        for model, (short_in, long_in, short_out, long_out) in cases.items():
            with self.subTest(model):
                at = Usage(input_tokens=272_000, output_tokens=1000)
                over = Usage(input_tokens=272_001, output_tokens=1000)
                self.assertAlmostEqual(estimate_cost(model, at), (272_000 * short_in + 1000 * short_out) / MILLION)
                self.assertAlmostEqual(estimate_cost(model, over), (272_001 * long_in + 1000 * long_out) / MILLION)

    def test_xai_long_prices_start_at_200000_prompt_tokens(self) -> None:
        below = Usage(input_tokens=199_999)
        at = Usage(input_tokens=150_000, cache_read_input_tokens=50_000)
        self.assertAlmostEqual(estimate_cost("grok-4.7", below), 199_999 * 2.00 / MILLION)
        self.assertAlmostEqual(estimate_cost("grok-4.7", at), (150_000 * 4.00 + 50_000 * 1.00) / MILLION)
        self.assertAlmostEqual(estimate_cost("grok-4.3", at), (150_000 * 2.50 + 50_000 * 0.40) / MILLION)

    def test_a_reported_cost_comes_first(self) -> None:
        # The cost the provider reported for one response (OpenRouter), also for a model of the table.
        self.assertEqual(estimate_cost("anthropic/claude-sonnet-5.5", Usage(input_tokens=10, cost_usd=0.0123)), 0.0123)
        self.assertEqual(estimate_cost("claude-sonnet-5-5", Usage(input_tokens=MILLION, cost_usd=0.5)), 0.5)
        self.assertEqual(estimate_cost("anthropic/claude-sonnet-5.5", Usage(cost_usd=0.0)), 0.0)
        self.assertIsNone(estimate_cost("anthropic/claude-sonnet-5.5", Usage(input_tokens=10)))

    def test_a_sum_has_no_reported_cost_and_the_dict_keeps_the_token_counts(self) -> None:
        total = Usage(1, 2, 3, 4, cost_usd=0.1) + Usage(10, 20, 30, 40, cost_usd=0.2)
        self.assertEqual(total, Usage(11, 22, 33, 44))
        self.assertIsNone(total.cost_usd)
        self.assertEqual(set(Usage(cost_usd=0.1).as_dict()), {"input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"})

    def test_the_worker_uses_the_shared_table(self) -> None:
        self.assertIs(agent.Usage, claude_prices.Usage)
        self.assertIs(agent.estimate_cost, claude_prices.estimate_cost)
        self.assertFalse(hasattr(agent, "PRICES"))
        self.assertIn(agent.DEFAULT_WORKER_MODEL, PRICES)


if __name__ == "__main__":
    unittest.main()
