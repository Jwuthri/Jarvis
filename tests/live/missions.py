"""Paid Mac mission benchmark. Only use with zero windows in the participating apps."""
import asyncio
import json
import re
import sys
import tempfile
import time
from pathlib import Path

from jarvis.config import voice_instructions
from jarvis.decide import Guarded, make_decider
from jarvis.live.base import AudioOut, ResponseDone, Transcript, ToolCall
from jarvis.live.openai_realtime import OpenAIRealtimeBackend
from jarvis.memory import MemoryStore
from jarvis.session import Session
from jarvis.tools.missions import Graph, WRITER
from tests.live.ambient import wait
from tests.live.everyday import pages
from tests.unit.test_session import HELLO, MemoryLink

CASES = Path(__file__).with_name("fixtures") / "missions.json"


async def trial(folder, apps, targets, case, row, voice, model):
    objective, _, _, team, owner, required = case
    graph = Graph(MemoryStore(folder).folder)
    graph.link("Orion", "Orion", "assigned team", team)
    graph.link("Orion", team, "coordinator", owner)
    graph.link("Other", team, "coordinator", "Pat")
    graph.link("Orion", "Old activity", "previous lead", "Rob")
    start = time.monotonic()

    def ms():
        return round(1000*(time.monotonic()-start))

    class Meter:
        name = model.name

        async def decide(self, questions, **kw):
            call = dict(task=questions[0].name, start=ms())
            row.setdefault("models", []).append(call)
            answer, = await model.decide(questions, **kw)
            call.update(end=ms(), value=answer.choice or answer.probability, backend=answer.backend)
            return [answer]

    async def send(**msg):
        await session.handle_text(link, json.dumps(msg))

    class Client(MemoryLink):
        async def send_json(self, message):
            await super().send_json(message)
            if message["type"] == "confirm.request":
                detail = message["detail"]
                ok = (message["action"] == "Start mission" and "card_ms" not in row
                      and all(t.bundle in detail for t in targets) and "orion:" in detail.lower())
                if ok:
                    row["card_ms"] = ms()
                asyncio.create_task(send(type="confirm.reply", confirm_id=message["confirm_id"], via="click", yes=ok))
            if message["type"] == "transcript" and message.get("text", "").startswith("Mission — "):
                row.update(visible_ms=ms(), result=message["text"])

        async def send_bytes(self, data):
            await super().send_bytes(data)
            row.setdefault("first_audio_ms", ms())
            if "result_response" in row:
                row.setdefault("result_audio_ms", ms())

    class Backend(OpenAIRealtimeBackend):
        async def _send(self, event):
            # A start acknowledgment may still be playing when the report appears.
            # Observe actual dispatch from the idle queue on both builds.
            if event.get("type") == "conversation.item.create" and "result" in row:
                parts = event["item"].get("content", [])
                if any(p.get("text", "").startswith("The background mission has ended.") for p in parts):
                    row["notice_ms"] = ms()
            return await super()._send(event)

        async def send_tool_result(self, call_id, name, result, scheduling):
            row.setdefault("tool_ms", ms())
            return await super().send_tool_result(call_id, name, result, scheduling)

        async def events(self):
            async for ev in super().events():
                if isinstance(ev, AudioOut) and "notice_ms" in row:
                    row.setdefault("result_response", ev.response)
                if isinstance(ev, ToolCall):
                    row.setdefault("tools", []).append(ev.name)
                    row.setdefault("requests", []).append(ev.args)
                if isinstance(ev, Transcript) and ev.role == "model" and ev.final:
                    row.setdefault("spoken", []).append(ev.text)
                    if ev.response == row.get("result_response") and ev.response is not None:
                        row["result_transcript"] = ev.text
                if isinstance(ev, ResponseDone):
                    if "result_audio_ms" in row and ev.response == row["result_response"]:
                        row["done_ms"] = ms()
                    asyncio.create_task(send(type="playback", response=ev.response, state="done",
                                             played_ms=round(ev.total_samples/24), underruns=0))
                yield ev

    link = Client()
    session = Session(backend_factory=Backend, provider="openai", model=voice["model"], voice=voice["voice"],
                      language="en-US", instructions=voice_instructions(look_closely=False, memory=True),
                      vision=None, schedule_dir=folder, memory=MemoryStore(folder), ambient_decider=Meter())
    try:
        await session.attach(link, HELLO)
        await send(type="live.start")
        await wait(lambda: session._live == "listening", 20)
        start = time.monotonic()
        await send(type="text", text=f"Start a background mission for project Orion using {apps[0]} and {apps[1]} "
                   f"and my saved relationships. {objective}")
        await wait(lambda: "done_ms" in row or (ms() > 8000 and "card_ms" not in row), 48)
        await asyncio.sleep(.8)
        if link.invalid:
            row["invalid"] = len(link.invalid)
        row["state"] = session._missions.status["state"]
        for field in ("voice", "attempt", "calculations", "route", "rejections", "decision_retries"):
            if field in session._missions.status:
                row[field] = session._missions.status[field]
        row["source_count"] = len(session._missions.status.get("sources", []))
        row["missing"] = [item for item in required if not re.search(item, row.get("result", ""), re.I)]
        spoken = row.get("result_transcript", "")
        row["voice_missing"] = [item for item in required if not re.search(item, spoken, re.I)]
        row["passed"] = (row["state"] == "complete" and not row["missing"] and row["source_count"] == 3
                         and not link.invalid and "done_ms" in row and row.get("tools") == ["start_mission"])
        row["strict"] = row["passed"] and not row["voice_missing"]
    finally:
        await session.close()


async def main():
    roles = json.loads((Path.home()/".jarvis/settings.json").read_text())["values"]["roles"]
    assert roles["voice"]["provider"] == roles["decision"]["provider"] == "openai"
    model = make_decider("openai:"+roles["decision"]["model"])
    assert isinstance(model, Guarded)
    holdout = "--holdout" in sys.argv
    cases = json.loads((CASES.with_name("missions_holdout.json") if holdout else CASES).read_text())
    group_size = 3 if holdout else 6
    if "--smoke" in sys.argv:
        cases = [["Brief me on the garden opening and name the lead.", "Opening is Saturday.",
                  "Bring seeds to the yard.", "Garden", "Sofia", ["Sofia","Saturday","seeds"]]]
    results = dict(voice=roles["voice"]["model"], decision=model.name, writer=WRITER, rows=[])
    with tempfile.TemporaryDirectory() as state:
        folder = Path(state)
        for offset, apps in [(0, ("Safari", "Google Chrome")), (group_size, ("TextEdit", "Google Chrome"))]:
            if offset >= len(cases):
                continue
            async with pages(folder, apps) as (show, targets):
                for i, case in enumerate(cases[offset:offset+group_size], offset+1):
                    row = dict(case=i, apps=apps, passed=False)
                    results["rows"].append(row)
                    show(0, case[1])
                    show(1, case[2])
                    await asyncio.sleep(.55)
                    try:
                        await trial(folder / str(i), apps, targets, case, row, roles["voice"], model)
                    except Exception as exc:
                        row["error"] = type(exc).__name__
                    Path(sys.argv[1]).write_text(json.dumps(results, indent=2)+"\n")
                    print(row, flush=True)


if __name__ == "__main__":
    asyncio.run(main())
