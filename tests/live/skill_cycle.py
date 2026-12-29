"""End-to-end skill learning, approval and replay across real, isolated voice sessions."""

import argparse
import asyncio
import re
import tempfile
from pathlib import Path

from jarvis.config import LOCAL_VOICE_PRICE
from jarvis.memory import MemoryStore

from tests.live.integrations_voice import OUT, CostMeter, audio, run, silence
from tests.live.voice_profiles import ASR, components
from tests.live.workspace_voice import Scenario


class Cycle(Scenario):
    def __init__(self, folder, save=False, replay=False):
        super().__init__(12, folder)
        self.session_options = {"assistant": True}
        self.memory = MemoryStore(folder)
        self.prompt = (
            "Run my saved skill called weekend."
            if replay
            else "Run a workflow to read my local venue and budget notes. Tell me both values."
        )
        self.save = save

    def approve(self, name, detail):
        return name == "run_workflow" or (name == "voice_skill" and "skill weekend?" in detail)

    async def prepare_session(self, session):
        self.skills = session._skills

    async def followup(self, session, mic, row):
        if not self.save:
            return
        async with asyncio.timeout(35):
            while not row.get("reply_ms") or not row["calls"] or not row["calls"][-1].get("result"):
                await asyncio.sleep(0.05)
        assert self.skills.pending and row["calls"][0]["result"].get("suggestion"), row["replies"]
        await asyncio.sleep(0.75)
        await mic(audio(0, "Save the suggested skill as weekend."))
        await mic(silence(24000, 1500))

    async def record(self, row, link):
        row["saved"] = list(self.skills.store.data["skills"])
        row["suggested"] = any("suggestion" in c.get("result", {}) for c in row["calls"])


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("tag")
    tag = parser.parse_args().tag
    assert re.fullmatch("[a-z0-9-]+", tag) and not list(OUT.glob(f"{tag}-*.json"))
    engines = components("hybrid", 600)
    await engines["stt"].load()
    await engines["tts"].load()
    meter = CostMeter(OUT, ASR, LOCAL_VOICE_PRICE)
    with tempfile.TemporaryDirectory() as temp:
        for i in range(1, 5):
            case = Cycle(Path(temp), save=i == 3, replay=i == 4)
            row = await run(200 + i, tag, meter, Path(temp), scenario=case, profile="hybrid", silence_ms=600)
            assert not row["errors"] and row["suggested"] == (i == 3)
            assert row["saved"] == (["weekend"] if i >= 3 else [])
            if i == 3:
                assert "save this as a skill" in row["replies"][0].lower()
                assert row["approvals"] == [True, True]
            if i == 4:
                result = row["calls"][0]["result"]
                assert result["status"] == "completed" and [r["data"]["text"] for r in result["steps"]] == [
                    "Oslo",
                    "amber",
                ]
    print("PASS", meter.reading().session_usd)


if __name__ == "__main__":
    asyncio.run(main())
