"""Paid Mac voice trials. Run with python -m tests.live.integrations_voice TAG [IDs...]."""
import argparse
import asyncio
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from jarvis.config import voice_instructions
from jarvis.lifecycle.cost import CostMeter, LIVE_PRICES
from jarvis.live.base import AudioOut, Error, Idle, ResponseDone, ToolCall, Transcript
from jarvis.live.openai_codec import COMMAND_TURN
from jarvis.live.openai_realtime import OpenAIRealtimeBackend
from jarvis.session import Session
from jarvis.tools.mcp_client import parse_servers
from jarvis.tools.native import audio_state
from jarvis.control.macos import MacScreen
from jarvis.wire import Kind, encode_frame
from tests.live.audio import read_pcm, chunks, silence
from tests.unit.test_session import HELLO, MemoryLink

OUT = Path(__file__).resolve().parent / "results" / "integrations"
MODEL = "gpt-realtime-2.1-mini"
URL = "https://example.com/"
CASES = [
    "Which tools are available on the demo M C P server?",
    "Use the demo M C P server to store blue under the key color and verify it.",
    "Use the demo M C P server to read the key city. Tell me if it is empty.",
    "What's my Mac's current output volume in percent?",
    "Is my Mac's audio muted right now?",
    "Open Calculator on my Mac and verify that it's in front.",
    "In browser tab one, tick the newsletter checkbox once and verify it.",
    "In browser tab one, enter Paris in the city field and check the result again without typing twice.",
    "In browser tab one, enter London in the city field once. Tell me whether it actually stayed London.",
    "Use the demo M C P server to read back the color key. What value was stored?",
    "In browser tab one, tick the newsletter checkbox once and verify it.",
]
clock = time.monotonic


def audio(index, text=None):
    text = text or CASES[index-1]
    path = OUT / (hashlib.sha256(text.encode()).hexdigest()[:16]+".wav")
    if not path.exists():
        subprocess.run(["say", "-v", "Samantha", "-o", str(path), "--file-format=WAVE",
                        "--data-format=LEI16@24000", text], check=True)
    pcm, rate = read_pcm(path)
    assert rate == 24000
    return pcm


async def run(index, tag, meter, folder, *, scenario=None, profile="cloud", silence_ms=260):
    start = meter.reading().session_usd
    spoken = scenario.prompt if scenario else CASES[index-1]
    pcm = audio(index, spoken)
    row = dict(id=index, spoken=spoken, model=MODEL, sha256=hashlib.sha256(pcm).hexdigest(),
               calls=[], replies=[], errors=[], approvals=[])
    calls = {}
    origin = idle = None
    front_app = MacScreen().frontmost_app if index == 6 else None
    original = front_app() if front_app else None
    fixture = Path(__file__).resolve().parents[1] / "fixtures" / "mcp_example.py"
    assert fixture.is_file()
    server = {"command": sys.executable, "args": [str(fixture), str(folder / "scratch.db")],
              "tools": ["put", "get"], "read_only": ["get"],
              "verify": {"put": {"read": "get", "args": ["key"], "field": "value", "equals": "value"}}}
    servers = parse_servers(json.dumps({"mcpServers": {"demo": server}}).encode())

    if scenario:
        servers = scenario.servers

    def ms():
        return round((clock()-origin)*1000) if origin else None

    async def send(**data):
        await session.handle_text(link, json.dumps(data))

    class AutoLink(MemoryLink):
        async def send_json(self, message):
            await super().send_json(message)
            if message.get("type") == "transcript" and message.get("text","").startswith("Mission — lookup-"):
                row.setdefault("notices", []).append([ms(), message["text"]])
            if message["type"] == "confirm.request":
                name, detail = message["action"], message["detail"]
                yes = not any(row["approvals"]) and (
                    index in (2, 3, 10) and name == "mcp_call" and detail.startswith("Run demo / ")
                    or index == 6 and name == "mac_open_app" and detail == "Bring Calculator (com.apple.calculator) to the front?"
                    or index in (7, 11) and name == "browser_click" and detail.startswith(f"browser_click in tab 1 on {URL} — INPUT checkbox")
                    or index in (8, 9) and name == "browser_fill" and detail.startswith(f"browser_fill in tab 1 on {URL} — INPUT text")
                )
                if scenario:
                    yes = scenario.approve(name, detail)
                    if yes is None:
                        return
                row["approvals"].append(yes)
                asyncio.create_task(send(type="confirm.reply", confirm_id=message["confirm_id"], yes=yes, via="click"))

    link = AutoLink()

    backend = OpenAIRealtimeBackend
    provider, model, voice, rate = "openai", MODEL, "marin", 24000
    options = dict(turn_detection=COMMAND_TURN)
    if profile != "cloud":
        from tests.live.voice_profiles import ASR, VOICE, TALK, LocalVoiceBackend, components, to_mic
        provider, model, voice, rate = "local", ASR, VOICE, 16000
        backend, options = LocalVoiceBackend, components(profile, silence_ms)
        row.update(model=TALK[profile][1], asr=ASR, tts=voice)
    row["profile"] = profile

    class Measured(backend):
        def __init__(self):
            super().__init__(**options)
            row["turn_detection"] = COMMAND_TURN.to_json() if rate == 24000 else {"end_silence_ms": silence_ms}

        async def events(self):
            nonlocal idle
            async for event in super().events():
                if profile != "cloud":
                    row["previews"] = self.preview_hits
                    row["routes"] = self.routes
                if isinstance(event, ToolCall):
                    idle = None
                    calls[event.call_id] = dict(name=event.name, args=event.args, at=ms())
                    row["calls"].append(calls[event.call_id])
                if isinstance(event, Error):
                    row["errors"].append(event.code)
                if isinstance(event, Transcript) and event.final:
                    if event.role == "user":
                        row.setdefault("segments", []).append(event.text)
                        row["heard"] = " ".join(row["segments"])
                    else:
                        row["replies"].append(event.text)
                if isinstance(event, AudioOut):
                    row["suppressed_preambles"] = self.decoder.suppressed_preambles if rate == 24000 else 0
                    idle = None
                    arrival = ms()
                    row.setdefault("first_audio_ms", arrival)
                    if calls and all("end" in c for c in calls.values()):
                        row.setdefault("answer_ms", arrival)
                if isinstance(event, ResponseDone):
                    row["reply_ms"] = ms()
                    asyncio.get_running_loop().call_soon(
                        lambda e=event: asyncio.create_task(send(type="playback", response=e.response, state="done",
                                                               played_ms=round(e.total_samples/24), underruns=0)))
                if isinstance(event, Idle) and all("end" in c for c in calls.values()):
                    idle = clock()
                yield event

        async def send_tool_result(self, call_id, name, result, scheduling):
            nonlocal idle
            idle = None
            row.pop("answer_ms", None)
            entry = calls.get(call_id)
            if entry is not None:
                entry.update(end=ms(), result={k: v for k, v in result.items() if k not in ("front_app", "verification_id")})
                if name == "mac_open_app":
                    row["focused"] = front_app() == "com.apple.calculator"
                if name == "mac_status":
                    row["actual"] = await audio_state()
            return await super().send_tool_result(call_id, name, result, scheduling)

    session = Session(backend_factory=Measured, provider=provider, model=model, voice=voice, language="en-US",
                      instructions=voice_instructions(look_closely=False, sees_screen=False, spoken_text=provider=="local",
                                                       **getattr(scenario, "voice_options", {})), vision=None,
                      browser_downloads=getattr(scenario, "downloads", None) if scenario else folder, allow_macos=not scenario or getattr(scenario, "mac", False),
                      schedule_dir=folder if scenario else None, mcp_servers=servers, meter=meter,
                      memory=getattr(scenario, "memory", None), **getattr(scenario, "session_options", {}))
    browser = session._browser
    if browser:
        browser.headless = True
    try:
        if index in (7, 8, 9, 11):
            browser.context = await browser.new_context()
            browser.context.on("page", browser.register)
            html = """<label>Newsletter<input type=checkbox></label><label>City<input type=text></label>
            <script>window.edits=0;document.addEventListener('input',e=>{edits++;
            if(e.target.value==='London')e.target.value='Rejected'})</script>"""
            if index == 11:
                html = html.replace("edits++;", "edits++;e.target.checked=false;")
            await browser.context.route(URL, lambda route: route.fulfill(body=html, content_type="text/html"))
            page = await browser.context.new_page()
            await page.goto(URL)
        await session.attach(link, {**HELLO, "mic_rates":[rate]})
        await send(type="live.start")
        await link.wait_state("listening", timeout=20)
        if scenario and hasattr(scenario, "prepare_session"):
            await scenario.prepare_session(session)
        seq = 0

        async def mic(data):
            nonlocal seq
            if rate != 24000:
                data = to_mic(data, rate)
            t = clock()
            for i, chunk in enumerate(chunks(data, rate, 20)):
                await asyncio.sleep(max(0, t+i*.02-clock()))
                await session.handle_binary(link, encode_frame(Kind.MIC, chunk, seq=seq, t_us=seq*20000))
                seq += 1

        await mic(silence(24000, 200)+pcm)
        origin = clock()
        await mic(silence(24000, 1500))
        if scenario and hasattr(scenario, "followup"):
            await scenario.followup(session, mic, row)
        while ms() < 30000:
            if scenario and scenario.stop_pending:
                scenario.stop_pending = False
                row["stop_at"] = ms()
                await mic(audio(0, "Cancel everything."))
                row["stop_end"] = ms()
                await mic(silence(24000, 1000))
            if (getattr(scenario, "quiet", False) and idle and idle > origin and clock()-idle > .65
                    and not session._tools.busy and row.get("heard") and not row["replies"]):
                row["quiet_ms"] = round((idle-origin)*1000)
                break
            if session._halted:
                row["halted"] = True
                break
            if (idle and idle > origin and clock()-idle > .65 and not session._tools.busy
                    and (row.get("reply_ms") or 0) > max([c.get("end") or 0 for c in calls.values()], default=0)
                    and (row.get("reply_ms") or 0) >= (row.get("answer_ms") or 0)):
                break
            if link.errors() or meter.capped:
                break
            await asyncio.sleep(.04)
        else:
            row["errors"].append("timeout")
        row["errors"].extend(link.errors())
        if scenario:
            if session._delegation and session._delegation.jobs:
                await asyncio.wait(list(session._delegation.jobs.values()), timeout=10)
            await scenario.record(row, link)
        if index in (7, 8, 9, 11):
            row["dom"] = await page.evaluate("""() => ({edits,city:document.querySelector('[type=text]').value,
                                                checked:document.querySelector('[type=checkbox]').checked})""")
    finally:
        if original and front_app() == "com.apple.calculator" and original != "com.apple.calculator":
            subprocess.run(["/usr/bin/open", "-b", original], check=False)
        await session.close()
    row["usd"] = round(meter.reading().session_usd - start, 6)
    (OUT / f"{tag}-{index}.json").write_text(json.dumps(row, indent=2))
    print(tag, index, [(c["name"], c.get("end")) for c in row["calls"]], row.get("answer_ms"),
          row["replies"], row["errors"], row["usd"], flush=True)


    return row


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("tag")
    parser.add_argument("ids", nargs="*", type=int, choices=range(1, len(CASES)+1))
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9-]+", args.tag):
        parser.error("Use a lowercase alphanumeric tag with optional hyphens.")
    ids = args.ids or [1, 2, 3, 10, 4, 5, 6, 7, 8, 9, 11]
    if 10 in ids and 2 not in ids[:ids.index(10)]:
        parser.error("Run case 2 before case 10 in the same batch to seed the temporary store.")
    if len(set(ids)) != len(ids) or any((OUT / f"{args.tag}-{i}.json").exists() for i in ids):
        parser.error("Choose a new tag and unique case IDs to avoid overwriting trials.")
    OUT.mkdir(parents=True, exist_ok=True)
    meter = CostMeter(OUT, MODEL, LIVE_PRICES[MODEL])
    with tempfile.TemporaryDirectory() as folder:
        for i in ids:
            if meter.capped:
                raise RuntimeError("Voice cost cap reached")
            await run(i, args.tag, meter, Path(folder))


if __name__ == "__main__":
    asyncio.run(main())
