"""The cost meter: live prices, the price file, the caps state machine, today's persisted totals and "usage" messages."""

import json
import os
import stat
import tempfile
import unittest
from datetime import date
from pathlib import Path

from jarvis import schema
from jarvis.config import DEFAULT_OPENAI_MODEL, LOCAL_VOICE_PRICE
from jarvis.live import gemini_codec, openai_codec, xai_codec
from jarvis.lifecycle.cost import (
    DEFAULT_CAP_DAY_USD,
    DEFAULT_CAP_HOUR_USD,
    HOUR_S,
    LIVE_PRICES,
    UNKNOWN_ROLE,
    USAGE_MIN_INTERVAL_S,
    Caps,
    CapEvent,
    CostError,
    CostMeter,
    LivePrice,
    cap_warning_text,
    load_prices,
    unpriced_warning,
)

MILLION = 1_000_000
DAY = date(2026, 12, 19)

# A usage block recorded from gpt-realtime-2.1 (tests/fixtures/openai_events/barge_in.jsonl).
RECORDED_OPENAI_USAGE = {
    "total_tokens": 226, "input_tokens": 65, "output_tokens": 161,
    "input_token_details": {
        "text_tokens": 29, "audio_tokens": 36, "image_tokens": 0, "cached_tokens": 0,
        "cached_tokens_details": {"text_tokens": 0, "audio_tokens": 0, "image_tokens": 0},
    },
    "output_token_details": {"text_tokens": 90, "audio_tokens": 71, "reasoning_tokens": 63},
}


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.day = DAY

    def __call__(self) -> float:
        return self.now


class LivePriceTest(unittest.TestCase):
    def test_every_default_live_model_is_priced(self) -> None:
        for model in (DEFAULT_OPENAI_MODEL, gemini_codec.DEFAULT_MODEL, gemini_codec.DEFAULT_VERTEX_MODEL, xai_codec.DEFAULT_MODEL):
            self.assertIn(model, LIVE_PRICES)

    def test_a_recorded_openai_usage_is_priced_per_modality(self) -> None:
        tokens = openai_codec._usage(RECORDED_OPENAI_USAGE, 0).tokens_by_modality
        usd, unknown = LIVE_PRICES["gpt-realtime-2.1"].token_cost(tokens)
        self.assertEqual(unknown, ())
        # Reasoning tokens are part of the text output tokens and are not counted twice.
        self.assertAlmostEqual(usd, (29 * 4.00 + 36 * 32.00 + 90 * 24.00 + 71 * 64.00) / MILLION)

    def test_openai_cached_tokens_get_the_smallest_discount(self) -> None:
        usd, _ = LIVE_PRICES["gpt-realtime-2.1"].token_cost({"audio_in": 1000, "cached_in": 1000})
        self.assertAlmostEqual(usd, 1000 * (32.00 - 3.60) / MILLION)  # errs high: audio's real discount is larger

    def test_gemini_cached_tokens_pay_the_cache_price(self) -> None:
        usd, unknown = LIVE_PRICES["gemini-live-1"].token_cost(
            {"text_in": 100, "audio_in": 1000, "audio_cached": 800, "audio_out": 500, "thoughts_out": 50}
        )
        self.assertEqual(unknown, ())
        expected = 100 * 0.75 + 200 * 3.00 + 800 * 0.15 + 500 * 12.00 + 50 * 4.50
        self.assertAlmostEqual(usd, expected / MILLION)
        usd, _ = LIVE_PRICES["gemini-3.8-live"].token_cost({"audio_in": 1000, "audio_cached": 800})
        self.assertAlmostEqual(usd, 1000 * 3.00 / MILLION)  # no cached price listed: the full rate

    def test_keys_without_a_rate_are_named_and_not_counted(self) -> None:
        usd, unknown = LIVE_PRICES["gemini-live-1"].token_cost({"text_in": 1000, "document_in": 5, "text_tool_in": 0})
        self.assertAlmostEqual(usd, 1000 * 0.75 / MILLION)
        self.assertEqual(unknown, ("document_in",))  # a key with no tokens is not named

    def test_a_price_needs_rates_or_a_minute_price(self) -> None:
        with self.assertRaises(ValueError):
            LivePrice()
        with self.assertRaises(ValueError):
            LivePrice(usd_per_minute=-1)
        with self.assertRaises(ValueError):
            LivePrice({"text_in": float("nan")})
        with self.assertRaises(ValueError):
            LivePrice({"text_in": True})
        price = LivePrice({"text_in": 1.0})
        with self.assertRaises(TypeError):
            price.usd_per_million_tokens["text_in"] = 0.0  # type: ignore[index]


class PriceFileTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "prices.json"

    def write(self, data: object) -> Path:
        self.path.write_text(json.dumps(data) if not isinstance(data, str) else data, encoding="utf-8")
        return self.path

    def test_entries_are_added_or_replaced_whole(self) -> None:
        prices = load_prices(self.write({
            "gpt-realtime-2.1": {"usd_per_million_tokens": {"audio_in": 1.0}},
            "new-voice-model": {"usd_per_minute": 0.5, "usd_per_million_tokens": {"text_in": 2}},
        }))
        self.assertEqual(dict(prices["gpt-realtime-2.1"].usd_per_million_tokens), {"audio_in": 1.0})
        self.assertEqual(prices["new-voice-model"].usd_per_minute, 0.5)
        self.assertIs(prices["gemini-live-1"], LIVE_PRICES["gemini-live-1"])
        self.assertEqual(dict(LIVE_PRICES["gpt-realtime-2.1"].usd_per_million_tokens)["audio_in"], 32.00)  # defaults unchanged

    def test_bad_files_are_explicit_errors(self) -> None:
        cases = {
            "not json": "not valid JSON",
            json.dumps([1]): "one JSON object",
            json.dumps({"m": {}}): "non-empty object",
            json.dumps({"m": {"usd_per_hour": 1}}): "unknown fields usd_per_hour",
            json.dumps({"m": {"usd_per_million_tokens": [1]}}): "usage key to number",
            json.dumps({"m": {"usd_per_million_tokens": {"text_in": "4"}}}): "is not a number",
            json.dumps({"m": {"usd_per_minute": -0.1}}): "at least 0",
            json.dumps({"": {"usd_per_minute": 1}}): "empty model id",
        }
        for text, reason in cases.items():
            with self.subTest(text), self.assertRaisesRegex(CostError, reason):
                load_prices(self.write(text))
        with self.assertRaisesRegex(CostError, "could not be read"):
            load_prices(self.path.with_name("missing.json"))


class UnpricedWarningTest(unittest.TestCase):
    def test_names_every_unpriced_model_in_one_line(self) -> None:
        self.assertIsNone(unpriced_warning("gpt-realtime-2.1", LIVE_PRICES, ["claude-sonnet-5-5", "claude-haiku-5-5"]))
        line = unpriced_warning("some-live-model", LIVE_PRICES, ["claude-sonnet-5-5", "claude-new", "claude-new"])
        assert line is not None
        self.assertNotIn("\n", line)
        self.assertIn("live model some-live-model is unpriced", line)
        self.assertIn("hour cap is off", line)
        self.assertIn("; model(s) claude-new unpriced", line)
        self.assertNotIn("Claude", line)


class CapsTest(unittest.TestCase):
    def test_warns_once_at_80_percent_then_caps(self) -> None:
        caps = Caps(3.0, 10.0)
        self.assertEqual(caps.observe({"hour": 2.3, "day": 2.3}, 0), [])
        self.assertEqual(caps.observe({"hour": 2.4, "day": 2.4}, 1), [CapEvent("warn", "hour", 2.4, 3.0)])
        self.assertEqual(caps.observe({"hour": 2.9, "day": 2.9}, 2), [])
        self.assertEqual(caps.observe({"hour": 3.0, "day": 3.0}, 3), [CapEvent("capped", "hour", 3.0, 3.0)])
        self.assertEqual(caps.capped, frozenset({"hour"}))
        self.assertEqual(caps.observe({"hour": 3.5, "day": 8.5}, 4), [CapEvent("warn", "day", 8.5, 10.0)])
        self.assertEqual(caps.observe({"hour": 3.5, "day": 10.0}, 5), [CapEvent("capped", "day", 10.0, 10.0)])
        self.assertEqual(caps.observe({"hour": 9.0, "day": 20.0}, 6), [])

    def test_a_jump_past_the_cap_skips_the_warning(self) -> None:
        caps = Caps(3.0, 10.0)
        self.assertEqual(caps.observe({"hour": 3.1, "day": 3.1}, 0), [CapEvent("capped", "hour", 3.1, 3.0)])

    def test_a_cap_of_zero_is_no_cap(self) -> None:
        caps = Caps(0, 0)
        self.assertEqual(caps.observe({"hour": 1000.0, "day": 1000.0}, 0), [])
        self.assertEqual(caps.limits(0), {"hour": 0.0, "day": 0.0})
        with self.assertRaises(ValueError):
            Caps(-1, 10)

    def test_the_rolling_hour_warns_again_after_falling_below_the_warning_level(self) -> None:
        caps = Caps(3.0, 0)
        self.assertEqual(len(caps.observe({"hour": 2.5, "day": 0}, 0)), 1)
        self.assertEqual(caps.observe({"hour": 1.0, "day": 0}, 1), [])
        self.assertEqual(caps.observe({"hour": 2.5, "day": 0}, 2), [CapEvent("warn", "hour", 2.5, 3.0)])

    def test_resume_grants_one_more_hour_allowance_that_lapses_after_an_hour(self) -> None:
        caps = Caps(3.0, 10.0)
        caps.observe({"hour": 3.0, "day": 3.0}, 100)
        self.assertEqual(caps.resume({"hour": 3.0, "day": 3.0}, 100), ("hour",))
        self.assertEqual(caps.capped, frozenset())
        self.assertEqual(caps.limits(100)["hour"], 6.0)
        self.assertEqual(caps.observe({"hour": 4.7, "day": 4.7}, 200), [])
        self.assertEqual(caps.observe({"hour": 4.8, "day": 4.8}, 201), [CapEvent("warn", "hour", 4.8, 6.0)])
        self.assertEqual(caps.observe({"hour": 6.0, "day": 6.0}, 202), [CapEvent("capped", "hour", 6.0, 6.0)])
        self.assertEqual(caps.limits(100 + HOUR_S - 1)["hour"], 6.0)
        self.assertEqual(caps.limits(100 + HOUR_S)["hour"], 3.0)

    def test_resume_grants_nothing_to_a_window_no_longer_at_its_limit(self) -> None:
        caps = Caps(3.0, 10.0)
        caps.observe({"hour": 3.0, "day": 10.0}, 0)
        self.assertEqual(caps.capped, frozenset({"hour", "day"}))
        caps.new_day()
        self.assertEqual(caps.capped, frozenset({"hour", "day"}))  # a cap stays until the user resumes
        self.assertEqual(caps.resume({"hour": 0.5, "day": 0.0}, HOUR_S + 1), ())
        self.assertEqual(caps.capped, frozenset())
        self.assertEqual(caps.limits(HOUR_S + 1), {"hour": 3.0, "day": 10.0})
        self.assertEqual(caps.resume({"hour": 9.0, "day": 9.0}, HOUR_S + 2), ())  # nothing was capped

    def test_day_grants_and_warnings_lapse_at_midnight(self) -> None:
        caps = Caps(0, 10.0)
        caps.observe({"hour": 0, "day": 10.0}, 0)
        self.assertEqual(caps.resume({"hour": 0, "day": 10.0}, 0), ("day",))
        self.assertEqual(caps.limits(0)["day"], 20.0)
        self.assertEqual(len(caps.observe({"hour": 0, "day": 16.0}, 1)), 1)
        caps.new_day()
        self.assertEqual(caps.limits(2)["day"], 10.0)
        self.assertEqual(caps.observe({"hour": 0, "day": 8.0}, 2), [CapEvent("warn", "day", 8.0, 10.0)])

    def test_the_warning_line(self) -> None:
        text = cap_warning_text(CapEvent("warn", "hour", 2.41, 3.0))
        self.assertEqual(text, "Jarvis has used 80% of the spending limit for one hour ($2.41 of $3.00). Tell the user so in a few words.")
        self.assertIn("today's spending limit", cap_warning_text(CapEvent("warn", "day", 8, 10)))
        with self.assertRaises(ValueError):
            cap_warning_text(CapEvent("capped", "day", 10, 10))


class CostMeterTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name) / "state"
        self.clock = Clock()

    def meter(self, model: str = "gpt-realtime-2.1", price: LivePrice | None = None, **caps: float) -> CostMeter:
        return CostMeter(
            self.state, model, price if price is not None else LIVE_PRICES.get(model),
            clock=self.clock, today=lambda: self.clock.day, **caps,
        )

    def test_defaults(self) -> None:
        self.assertEqual((DEFAULT_CAP_HOUR_USD, DEFAULT_CAP_DAY_USD), (3.0, 10.0))
        meter = self.meter()
        self.assertEqual((meter.caps.cap_hour_usd, meter.caps.cap_day_usd), (3.0, 10.0))

    def test_reconfigure_keeps_the_totals_the_hour_the_grants_and_a_cap_reached(self) -> None:
        meter = self.meter(cap_hour_usd=1.0, cap_day_usd=10.0)
        events = meter.add_live_tokens({"audio_out": 20_000}, role="voice")  # $1.28: the hour cap
        self.assertEqual([(e.kind, e.window) for e in events], [("capped", "hour")])
        meter.add_claude_usd(0.25, role="worker")
        meter.reconfigure("gemini-live-1", LIVE_PRICES["gemini-live-1"], cap_hour_usd=5.0, cap_day_usd=20.0)
        self.assertEqual(meter.capped, frozenset({"hour"}))  # a cap reached stays until Resume
        self.assertEqual((meter.live_model, meter.live_price), ("gemini-live-1", LIVE_PRICES["gemini-live-1"]))
        reading = meter.reading()
        self.assertAlmostEqual(reading.session_usd, 1.53)
        self.assertAlmostEqual(reading.hour_usd, 1.28)
        self.assertEqual((reading.cap_hour_usd, reading.cap_day_usd), (5.0, 20.0))
        self.assertEqual(meter.resume(), ())  # $1.28 of $5.00: no grant needed any more
        self.assertEqual(meter.capped, frozenset())

    def test_reconfigure_to_an_unpriced_voice_turns_the_hour_cap_off(self) -> None:
        meter = self.meter()
        meter.reconfigure("my-voice", None, cap_hour_usd=3.0, cap_day_usd=10.0)
        self.assertEqual((meter.caps.cap_hour_usd, meter.caps.cap_day_usd), (0.0, 10.0))
        self.assertEqual(meter.add_live_tokens({"audio_out": 100_000}, role="voice"), [])
        with self.assertRaisesRegex(ValueError, "cap_day_usd must be a number of at least 0"):
            meter.reconfigure("gpt-realtime-2.1", LIVE_PRICES["gpt-realtime-2.1"], cap_hour_usd=3.0, cap_day_usd=-1.0)

    def test_session_hour_and_today(self) -> None:
        meter = self.meter()
        meter.add_live_tokens({"audio_out": 10_000}, role="voice")  # $0.64
        self.clock.now += 1800
        meter.add_claude_usd(0.25, role="worker")
        meter.add_live_tokens({"audio_out": 5_000}, role="voice")  # $0.32
        reading = meter.reading()
        self.assertAlmostEqual(reading.session_usd, 1.21)
        self.assertAlmostEqual(reading.hour_usd, 0.96)  # the live provider only
        self.assertAlmostEqual(reading.today.live_usd, 0.96)
        self.assertAlmostEqual(reading.today.claude_usd, 0.25)
        self.clock.now += 1800  # the first live charge is now an hour old
        self.assertAlmostEqual(meter.reading().hour_usd, 0.32)

    def test_todays_totals_survive_a_restart_in_a_private_file(self) -> None:
        meter = self.meter()
        meter.add_live_tokens({"audio_out": 10_000}, role="voice")
        meter.add_claude_usd(0.5, role="worker")
        path = self.state / "usage" / "2026-12-19.json"
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(path.parent).st_mode), 0o700)
        record = json.loads(path.read_text())
        self.assertEqual(set(record), {"date", "live_usd", "claude_usd", "by_role"})
        self.assertEqual(record["date"], "2026-12-19")
        self.assertEqual([name for name in os.listdir(path.parent)], ["2026-12-19.json"])  # no temporary file left
        again = self.meter()
        reading = again.reading()
        self.assertAlmostEqual(reading.today.total_usd, 1.14)
        self.assertEqual((reading.session_usd, reading.hour_usd), (0.0, 0.0))  # this process spent nothing yet

    def test_today_is_split_by_the_role_that_spent_it(self) -> None:
        meter = self.meter(model="grok-voice-3.0")
        meter.add_live_seconds(90, role="voice")  # $0.12
        meter.add_claude_usd(0.25, role="worker")
        meter.add_claude_usd(0.05, role="control")
        meter.add_claude_usd(0.01, role="vision")
        meter.add_claude_usd(0.02, role="summary")
        meter.add_claude_usd(0.25, role="worker")
        message = meter.take_usage()
        self.assertEqual(message["usd_today_by_role"], {"voice": 0.12, "worker": 0.5, "control": 0.05, "vision": 0.01, "summary": 0.02})
        self.assertAlmostEqual(sum(message["usd_today_by_role"].values()), message["usd_today"], places=6)
        schema.validate("brain", message)

    def test_the_local_voice_spends_under_its_talk_model(self) -> None:
        meter = self.meter(model="local", price=LOCAL_VOICE_PRICE)
        meter.add_live_tokens({"cost_micro_usd": 30_000, "text_in": 900}, role="talk")
        self.assertEqual(meter.take_usage()["usd_today_by_role"], {"talk": 0.03})

    def test_unpriced_and_free_events_add_nothing_to_the_split(self) -> None:
        meter = self.meter(model="my-voice", price=None)
        meter.add_live_tokens({"audio_out": 10**6}, role="voice")
        meter.add_live_seconds(600, role="voice")
        self.assertEqual(meter.reading().message()["usd_today_by_role"], {})
        free = self.meter(model="local", price=LOCAL_VOICE_PRICE)
        free.add_live_tokens({"cost_micro_usd": 0, "text_in": 900}, role="talk")  # a talk model on this Mac
        free.add_claude_usd(0.0, role="summary")
        self.assertEqual(free.take_usage()["usd_today_by_role"], {})

    def test_the_split_survives_a_restart_and_the_day_change(self) -> None:
        meter = self.meter()
        meter.add_live_tokens({"audio_out": 10_000}, role="voice")  # $0.64
        meter.add_claude_usd(0.5, role="worker")
        record = json.loads((self.state / "usage" / "2026-12-19.json").read_text())
        self.assertEqual(record["by_role"], {"voice": 0.64, "worker": 0.5})
        again = self.meter()
        again.add_claude_usd(0.1, role="worker")
        self.assertEqual(again.reading().message()["usd_today_by_role"], {"voice": 0.64, "worker": 0.6})
        self.clock.day = date(2026, 12, 20)
        self.assertEqual(again.reading().message()["usd_today_by_role"], {})

    def test_a_usage_file_without_a_split_counts_its_total_under_an_unknown_role(self) -> None:
        folder = self.state / "usage"
        folder.mkdir(parents=True)
        (folder / "2026-12-19.json").write_text(json.dumps({"date": "2026-12-19", "live_usd": 0.75, "claude_usd": 0.25}))
        meter = self.meter()
        self.assertEqual(meter.reading().message()["usd_today_by_role"], {UNKNOWN_ROLE: 1.0})
        meter.add_claude_usd(0.5, role="worker")
        message = meter.take_usage()
        self.assertEqual(message["usd_today_by_role"], {UNKNOWN_ROLE: 1.0, "worker": 0.5})
        self.assertEqual(message["usd_today"], 1.5)
        schema.validate("brain", message)
        (folder / "2026-12-19.json").write_text(json.dumps({"date": "2026-12-19", "live_usd": 0, "claude_usd": 0}))
        self.assertEqual(self.meter().reading().message()["usd_today_by_role"], {})

    def test_the_day_changes_at_local_midnight(self) -> None:
        meter = self.meter(cap_day_usd=1.0)
        with self.assertLogs("jarvis.lifecycle.cost", "WARNING"):
            events = meter.add_claude_usd(0.9, role="worker")
        self.assertEqual([event.kind for event in events], ["warn"])
        self.clock.day = date(2026, 12, 20)
        reading = meter.reading()
        self.assertEqual(reading.today.total_usd, 0.0)
        self.assertAlmostEqual(reading.session_usd, 0.9)
        with self.assertLogs("jarvis.lifecycle.cost", "WARNING"):
            self.assertEqual([event.kind for event in meter.add_claude_usd(0.8, role="worker")], ["warn"])
        self.assertTrue((self.state / "usage" / "2026-12-19.json").is_file())
        self.assertAlmostEqual(json.loads((self.state / "usage" / "2026-12-20.json").read_text())["claude_usd"], 0.8)

    def test_caps_are_reached_and_lifted_by_resume(self) -> None:
        meter = self.meter()
        with self.assertLogs("jarvis.lifecycle.cost", "WARNING"):
            events = meter.add_live_tokens({"audio_out": 50_000}, role="voice")  # $3.20
        self.assertEqual(events, [CapEvent("capped", "hour", 3.2, 3.0)])
        self.assertEqual(meter.capped, frozenset({"hour"}))
        with self.assertLogs("jarvis.lifecycle.cost", "INFO") as logs:
            self.assertEqual(meter.resume(), ("hour",))
        self.assertIn("cap lifted by the user's resume", logs.output[0])
        self.assertEqual(meter.capped, frozenset())
        self.assertEqual(meter.reading().cap_hour_usd, 6.0)
        self.assertEqual(meter.resume(), ())

    def test_the_day_cap_counts_claude_too(self) -> None:
        meter = self.meter(cap_day_usd=1.0)
        with self.assertLogs("jarvis.lifecycle.cost", "WARNING"):
            events = meter.add_claude_usd(1.0, role="worker")
        self.assertEqual(events, [CapEvent("capped", "day", 1.0, 1.0)])

    def test_an_unpriced_live_model_counts_nothing_and_has_no_hour_cap(self) -> None:
        meter = CostMeter(self.state, "unknown-live", None, clock=self.clock, today=lambda: self.clock.day)
        self.assertEqual(meter.add_live_tokens({"audio_out": 10**9}, role="voice"), [])
        self.assertEqual(meter.add_live_seconds(10**6, role="voice"), [])
        self.assertEqual(meter.reading().session_usd, 0.0)
        self.assertEqual(meter.reading().cap_hour_usd, 0.0)
        self.assertIsNone(meter.usage_due_in())  # nothing priced: no usage message
        self.assertAlmostEqual(meter.reading().cap_day_usd, 10.0)  # Claude spending still has the day cap

    def test_a_model_billed_per_minute(self) -> None:
        meter = self.meter("grok-voice-3.0")
        self.assertEqual(meter.add_live_tokens({"text_in": 10**6}, role="voice"), [])  # tokens are not what it bills
        self.assertIsNone(meter.usage_due_in())
        meter.add_live_seconds(90, role="voice")
        self.assertAlmostEqual(meter.reading().hour_usd, 0.12)
        with self.assertRaises(ValueError):
            meter.add_live_seconds(-1, role="voice")
        token_meter = self.meter()
        self.assertEqual(token_meter.add_live_seconds(600, role="voice"), [])
        self.assertEqual(token_meter.reading().session_usd, 0.0)

    def test_unknown_usage_keys_are_logged_once(self) -> None:
        meter = self.meter("gemini-live-1")
        with self.assertLogs("jarvis.lifecycle.cost", "WARNING") as logs:
            meter.add_live_tokens({"document_in": 10, "text_in": 1000}, role="voice")
            meter.add_live_tokens({"document_in": 10}, role="voice")
        self.assertEqual(len(logs.output), 1)
        self.assertIn("reported document_in tokens, which have no price", logs.output[0])
        self.assertAlmostEqual(meter.reading().session_usd, 1000 * 0.75 / MILLION)

    def test_inconsistent_prices_are_an_error_not_a_negative_cost(self) -> None:
        meter = self.meter("m", LivePrice({"text_in": 1.0, "text_cached": -5.0}))
        with self.assertLogs("jarvis.lifecycle.cost", "ERROR"):
            self.assertEqual(meter.add_live_tokens({"text_in": 10, "text_cached": 10}, role="voice"), [])
        self.assertEqual(meter.reading().session_usd, 0.0)

    def test_a_claude_cost_must_be_a_number_of_at_least_zero(self) -> None:
        meter = self.meter()
        for bad in (-0.1, float("inf"), float("nan")):
            with self.subTest(bad), self.assertRaises(ValueError):
                meter.add_claude_usd(bad, role="worker")

    def test_usage_messages_follow_priced_events_at_most_every_2_s(self) -> None:
        meter = self.meter()
        self.assertIsNone(meter.usage_due_in())
        self.assertIsNone(meter.take_usage())
        meter.add_claude_usd(0.42, role="worker")
        self.assertEqual(meter.usage_due_in(), 0.0)
        message = meter.take_usage()
        self.assertEqual(message, {
            "type": "usage", "usd_session": 0.42, "usd_hour": 0.0, "usd_today": 0.42, "usd_today_by_role": {"worker": 0.42},
            "cap_hour_usd": 3.0, "cap_day_usd": 10.0, "estimated": True,
        })
        schema.validate("brain", message)
        self.assertIsNone(meter.usage_due_in())
        self.clock.now += 0.5
        meter.add_claude_usd(0.01, role="worker")
        self.assertAlmostEqual(meter.usage_due_in(), USAGE_MIN_INTERVAL_S - 0.5)
        self.assertIsNone(meter.take_usage())
        self.clock.now += USAGE_MIN_INTERVAL_S - 0.5
        self.assertAlmostEqual(meter.take_usage()["usd_session"], 0.43)

    def test_an_unreadable_usage_file_is_an_explicit_error(self) -> None:
        folder = self.state / "usage"
        folder.mkdir(parents=True)
        for text, reason in (("{", "could not be read"), (json.dumps({"date": "2026-12-18", "live_usd": 0, "claude_usd": 0}), "does not hold"),
                             (json.dumps({"date": "2026-12-19", "live_usd": -1, "claude_usd": 0}), "no valid live_usd"),
                             (json.dumps({"date": "2026-12-19", "live_usd": 0, "claude_usd": 0, "by_role": {"voice": -1}}), "no valid by_role"),
                             (json.dumps({"date": "2026-12-19", "live_usd": 0, "claude_usd": 0, "by_role": [1]}), "no valid by_role"),
                             (json.dumps({"date": "2026-12-19", "live_usd": 0.5, "claude_usd": 0.25, "by_role": {"voice": 0.5}}), "does not add up"),
                             (json.dumps({"date": "2026-12-19", "live_usd": 0, "claude_usd": 0, "by_role": {"worker": 0.1}}), "does not add up")):
            (folder / "2026-12-19.json").write_text(text)
            with self.subTest(text), self.assertRaisesRegex(CostError, reason):
                self.meter()


if __name__ == "__main__":
    unittest.main()
