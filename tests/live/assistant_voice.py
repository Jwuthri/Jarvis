"""Paid, isolated personal-assistant voice smoke tests on macOS. Run with a fresh tag."""
import argparse
import asyncio
import io
import json
import re
import tempfile
from pathlib import Path

from jarvis.memory import MemoryStore
from jarvis.tools.mcp_client import parse_servers
from jarvis.workspace_config import workspace_servers
from tests.live.integrations_voice import OUT, MODEL, LIVE_PRICES, CostMeter, audio, run, silence
from tests.unit.test_screenshot import FakeGrabber, ImageSize, Screenshot
from tests.unit.test_worker_jobs import FakeWorker, WriteScope


CASES = {
    "correct_vocabulary": "Please learn a vocabulary correction. When you hear air bee I mean the name Herb, spelled H E R B.",
    "daily_briefing": "Give me my daily briefing now.",
    "universal_search": "Search everywhere for Atlas, including my files and memories.",
    "mission_board": "Start a persistent research mission called Travel. Read my city note and then my budget note.",
    "coding_task": "Fix the failing tests in my project and show me the diff.",
    "diagnose_screen": "Why am I getting the error on my screen?",
    "meeting": "Start meeting transcription. Everyone has consented.",
    "translate": "Start live translation into French.",
}


class Display(FakeGrabber):
    def grab(self, path, *, pid, long_edge):
        from PIL import Image, ImageDraw, ImageFont
        image = Image.new("RGB", (900, 350), "white")
        font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 30)
        ImageDraw.Draw(image).text((40, 120), "Error 404: File not found /assets/logo.png", "black", font)
        output = io.BytesIO()
        image.save(output, format="JPEG")
        return Screenshot(output.getvalue(), ImageSize(*image.size))


class Scenario:
    stop_pending = False
    voice_options = dict(tasks=True, write=True, screenshot=True, memory=True)

    def __init__(self, key, folder):
        self.key, self.prompt = key, CASES[key]
        notes = folder / "notes"
        notes.mkdir(mode=0o700)
        (notes / "city.txt").write_text("Lisbon")
        (notes / "budget.txt").write_text("Eighty euros")
        work = folder / "project"
        work.mkdir()
        (work / "Atlas.pdf").touch()
        self.memory = MemoryStore(folder)
        self.memory.add("Atlas launches in May")
        config = workspace_servers({}, notes=notes)
        config.pop("docs")
        # Only expose isolated local note reads.
        config["workspace"].update(tools=["note_read"], read_only=["note_read"], inputs={"note_read": ["name"]},
                                   outputs={"note_read":["text", "found"]}, verify={})
        self.servers = parse_servers(json.dumps({"mcpServers": config}).encode())
        self.worker = FakeWorker(WriteScope((str(work),), False))
        self.worker.summary = "Fixture: one test fixed and the test passed. Diff: return 0 changed to return 1."
        self.session_options = dict(assistant=True, assistant_roots=(work,), worker=self.worker, grabber=Display())

    def approve(self, name, detail):
        if self.key == "coding_task" and "write" in name.lower():
            return True
        return name in {"listen_mode", "correct_vocabulary", "mission_board", "daily_briefing", "universal_search",
                        "write", "run_task"}

    async def followup(self, session, mic, row):
        if self.key in ("coding_task", "mission_board"):
            # The approval prompt may finish several seconds before the completion notice.
            for _ in range(120):
                if len(row["replies"]) >= 2 or row["errors"]:
                    break
                await asyncio.sleep(.1)
            return
        if self.key not in ("meeting", "translate"):
            return
        for _ in range(50):
            if session._listening.mode:
                break
            await asyncio.sleep(.1)
        else:
            return
        meeting = self.key == "meeting"
        sentence = ("We agreed to ship on Friday. Eli will write the release notes by Thursday." if meeting
                    else "The next train leaves in five minutes.")
        await mic(silence(24000, 600) + audio(0, sentence) + silence(24000, 3500))
        await mic(audio(0, "Jarvis end meeting." if meeting else "Jarvis end translation.") + silence(24000, 2400))
        row["mode_ended"] = not session._listening.mode
        if not row["mode_ended"]:
            row["errors"].append("mode still active")

    async def record(self, row, link):
        row["worker_runs"] = self.worker.runs
        row["facts"] = [f.text for f in self.memory.facts()]


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag")
    parser.add_argument("keys", nargs="*")
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    if not re.fullmatch("[a-z0-9-]+",args.tag):
        parser.error("Use an alphanumeric tag.")
    meter = CostMeter(OUT, MODEL, LIVE_PRICES[MODEL])
    for i, key in enumerate(CASES, 101):
        if args.keys and key not in args.keys:
            continue
        if meter.capped or (OUT / f"{args.tag}-{i}.json").exists():
            parser.error("Check the cost cap and use a new tag.")
        with tempfile.TemporaryDirectory() as tmp:
            await run(i, args.tag, meter, Path(tmp), scenario=Scenario(key, Path(tmp)))


if __name__ == "__main__":
    asyncio.run(main())
