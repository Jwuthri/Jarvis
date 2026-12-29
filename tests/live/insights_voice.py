"""Paid hybrid voice checks with temporary state and a controlled window source."""

import argparse
import asyncio
import re
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jarvis.config import LOCAL_VOICE_PRICE
from jarvis.memory import MemoryStore

from tests.live.integrations_voice import OUT, CostMeter, audio, run, silence
from tests.live.voice_profiles import ASR, components
from tests.live.workspace_voice import Scenario

CASES = [
    (
        "Show a bar chart of apples five, pears eight, and oranges three.",
        "Read the second row.",
        ["show_panel", "show_panel"],
    ),
    (
        "In my knowledge graph link Alice to Atlas with the relationship manages.",
        "How is Alice connected to Atlas in my knowledge graph?",
        ["knowledge_graph", "knowledge_graph"],
    ),
    (
        "Remind me in ten minutes to call Tom.",
        "Actually, make that tomorrow.",
        ["schedule_task", "revise_reminder"],
    ),
    (
        "Research and compare the topics venue and budget using only my local notes. Show the sources.",
        None,
        ["research_topics"],
    ),
    (
        "Watch the Notes window titled Atlas for changes for five minutes.",
        "What changed on screen?",
        ["screen_changes", "screen_changes"],
    ),
]


class Check(Scenario):
    def __init__(self, folder, index):
        super().__init__(12, folder)
        self.prompt, self.second, self.expected = CASES[index]
        self.memory = MemoryStore(folder)
        self.session_options = {"assistant": True}
        self.mac = index == 4

    def approve(self, name, detail):
        return name in self.expected

    async def prepare_session(self, session):
        self.insights = session._insights
        self.plans = session._proactive

    async def followup(self, session, mic, row):
        if not self.second:
            return
        async with asyncio.timeout(32):
            while not row.get("reply_ms") and not row["errors"]:
                await asyncio.sleep(0.05)
        await asyncio.sleep(3.2 if self.mac else 0.5)
        if row["errors"]:
            return
        previous = row["reply_ms"]
        await mic(audio(0, self.second))
        await mic(silence(24000, 1500))
        async with asyncio.timeout(25):
            while row.get("reply_ms") == previous and not row["errors"]:
                await asyncio.sleep(0.05)

    async def record(self, row, link):
        row["panels"] = [m["panel"] for m in link.messages("transcript") if "panel" in m]
        row["schedules"] = list(self.plans.items)


def passed(i, row):
    calls = row["calls"]
    if row["errors"] or [c["name"] for c in calls] != CASES[i][2]:
        return False
    last = calls[-1].get("result", {})
    rows = str(last.get("untrusted_rows", [])).lower()
    if i == 0:
        return (
            row["panels"][0]["kind"] == "chart" and str(last.get("untrusted_row")).lower() == "['pears', '8']"
        )
    if i == 1:
        return all(word in rows for word in ("alice", "manag", "atlas"))
    if i == 2:
        return (
            last.get("verified")
            and row["schedules"] == [last["id"]]
            and calls[0]["result"]["id"] == last["id"]
            and calls[-1]["args"].get("day") == "tomorrow"
        )
    if i == 3:
        return "oslo" in rows and "amber" in rows and "note_read" in rows
    return "build passed" in rows and "build running" in rows and calls[0]["args"]["title"].lower() == "atlas"


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("tag")
    parser.add_argument("--case", type=int, choices=range(211, 211 + len(CASES)))
    args = parser.parse_args()
    assert re.fullmatch("[a-z0-9-]+", args.tag) and not list(OUT.glob(f"{args.tag}-*.json"))
    engines = components("hybrid", 600)
    await engines["stt"].load()
    await engines["tts"].load()
    meter = CostMeter(OUT, ASR, LOCAL_VOICE_PRICE)
    failures = []
    for i in ([args.case - 211] if args.case else range(len(CASES))):
        with tempfile.TemporaryDirectory() as temp:
            case = Check(Path(temp), i)
            frames = iter([["Build running"]])
            with (
                patch("jarvis.tools.insights.resolve", return_value=SimpleNamespace(bundle="fixture.notes")),
                patch(
                    "jarvis.tools.insights.WindowReader.visible_lines",
                    side_effect=lambda frames=frames: next(frames, ["Build passed"]),
                ),
            ):
                row = await run(
                    211 + i, args.tag, meter, Path(temp), scenario=case, profile="hybrid", silence_ms=600
                )
            if not passed(i, row):
                failures.append(i + 211)
    if failures:
        raise SystemExit(f"Failed scenarios: {failures}")
    print("All selected checks passed.")


if __name__ == "__main__":
    asyncio.run(main())
