"""Paid macOS test of paired observation, proactive voice and cross-session semantic recall."""
import asyncio
import json
import secrets
import subprocess
import sys
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path

from jarvis.config import voice_instructions
from jarvis.decide import Guarded, make_decider
from jarvis.live.base import ResponseDone, Transcript
from jarvis.live.openai_realtime import OpenAIRealtimeBackend
from jarvis.memory import MemoryStore
from jarvis.session import Session
from jarvis.tools.ambient import SUGGESTIONS, resolve
from jarvis.tools.registry import ToolFailure
from tests.live.ambient import wait, window
from tests.unit.test_session import HELLO, MemoryLink

CASES = Path(__file__).with_name("fixtures") / "everyday.json"
APPS = ("Safari", "Google Chrome")
PROJECT = "Orion"


@asynccontextmanager
async def pages(folder, apps):
    token = secrets.token_hex(10)
    streams = {}
    targets = [resolve(app) for app in apps]
    for target in targets:
        window(target)

    async def serve(reader, writer):
        try:
            path = (await reader.readuntil(b"\r\n\r\n")).split()[1].decode()
            if path in [f"/{token}/{i}" for i in range(2)]:
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n\r\n" +
                             f"""<title>{PROJECT} {token}</title><style>body{{font:22px Arial;margin:40px}}</style>
                             <p>Local workspace</p><canvas width="1200" height="180"></canvas>
                             <script>let c=document.querySelector('canvas').getContext('2d');
                             new EventSource('{path}/events').onmessage=e=>{{
                             c.clearRect(0,0,1200,180);c.font='22px Arial';
                             c.fillText(e.data,5,70,Math.min(1100,innerWidth-100))}}</script>""".encode())
            elif path in [f"/{token}/{i}/events" for i in range(2)]:
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\n: ready\n\n")
                streams[int(path.split("/")[2])] = writer
                await reader.read()
            else:
                writer.write(b"HTTP/1.1 404 Not Found\r\nConnection: close\r\n\r\n")
            await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    def show(i, text):
        if apps[i] == "TextEdit":
            if targets[i] in opened:
                window(targets[i], token)
                opened.remove(targets[i])
            path = folder / f"{PROJECT} {token} {secrets.token_hex(2)}.rtf"
            path.write_text(r"{\rtf1\ansi\fs30 " + PROJECT + ": " + text + "}")
            subprocess.run(["open", "-g", "-a", apps[i], str(path)], check=True)
            opened.append(targets[i])
            return
        streams[i].write(f"data: {PROJECT}: {text}\n\n".encode())

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/{token}"
    opened = []
    try:
        for i, app in enumerate(apps):
            if app == "TextEdit":
                continue
            subprocess.run(["open", "-g", "-a", app, f"{url}/{i}"], check=True)
            opened.append(targets[i])
            await wait(lambda: i in streams)
        show.token = token
        yield show, targets
    finally:
        server.close()
        for s in streams.values():
            s.close()
        for target in opened:
            window(target, token)
        await asyncio.wait_for(server.wait_closed(), 4)


async def main():
    native = "--native" in sys.argv
    apps = ("TextEdit", APPS[1]) if native else APPS
    cases = json.loads((CASES.with_name("everyday_native.json") if native else CASES).read_text())
    conversation = "--conversation" in sys.argv
    if conversation:
        cases = [("We need our keys from the locksmith.", "The locksmith has keys ready at the front desk.",
                  "ready", "key collection")]
    output = Path(sys.argv[1])
    roles = json.loads((Path.home() / ".jarvis/settings.json").read_text())["values"]["roles"]
    voice = roles["voice"]
    assert roles["decision"]["provider"] == voice["provider"] == "openai"
    model = make_decider("openai:" + roles["decision"]["model"])
    assert isinstance(model, Guarded)
    results = dict(apps=apps, decision=model.name, voice=voice["model"], trials=[], recall=[])
    start = time.monotonic()
    row = {}

    def ms():
        return round(1000 * (time.monotonic() - start))

    def save():
        output.write_text(json.dumps(results, indent=2) + "\n")

    class Meter:
        name = model.name

        async def decide(self, questions, **kwargs):
            current = row
            current["decision_ms"] = ms()
            answers = await model.decide(questions, **kwargs)
            current.update(model_done_ms=ms(), choices=[a.choice for a in answers],
                           real=all(a.backend == model.name for a in answers))
            return answers

    class Client(MemoryLink):
        async def send_json(self, message):
            await super().send_json(message)
            if message["type"] == "transcript" and message.get("text", "").startswith("Reminder — "):
                row.setdefault("alerts", []).append(message["text"])
                row.setdefault("visible_ms", ms())

        async def send_bytes(self, data):
            await super().send_bytes(data)
            row.setdefault("audio_ms", ms())

    class Backend(OpenAIRealtimeBackend):
        async def send_tool_result(self, call_id, name, result, scheduling):
            row["tool"] = name
            row["tool_ms"] = ms()
            if "spoken" in row:
                row["preamble"] = row.pop("spoken")
            row.pop("done_ms", None)
            return await super().send_tool_result(call_id, name, result, scheduling)

        async def events(self):
            async for ev in super().events():
                if isinstance(ev, Transcript) and ev.role == "model" and ev.final:
                    row["spoken"] = ev.text
                if isinstance(ev, ResponseDone):
                    row["done_ms"] = ms()
                    asyncio.create_task(send(type="playback", response=ev.response, state="done",
                                             played_ms=round(ev.total_samples / 24), underruns=0))
                yield ev

    async def send(**msg):
        await session.handle_text(link, json.dumps(msg))

    def connect(folder):
        return Session(backend_factory=Backend, provider="openai", model=voice["model"], voice=voice["voice"],
                       language="en-US", instructions=voice_instructions(look_closely=False, memory=True),
                       vision=None, schedule_dir=folder, memory=MemoryStore(folder), ambient_decider=Meter())

    with tempfile.TemporaryDirectory() as state:
        folder = Path(state)
        session, link = connect(folder), Client()
        service = session._ambient
        tools = {t.name: t.handler for t in service.tools()}
        try:
            await session.attach(link, HELLO)
            await send(type="live.start")
            await wait(lambda: session._live == "listening", 20)
            async with pages(folder, apps) as (show, targets):
                for n, (plan, update, expected, _) in enumerate(cases, 1):
                    show(0, plan)
                    show(1, "")
                    await asyncio.sleep(.32)
                    if conversation:
                        start = time.monotonic()
                        results["setup"] = row
                        await send(type="text", text=f"Visually watch two windows for project Orion for five minutes. "
                                   f"Use {apps[0]} for my plan and {apps[1]} for updates. Suggest next steps if needed.")
                        job = None
                    else:
                        job = asyncio.create_task(tools["watch_windows"](dict(
                            project=PROJECT, context_app=apps[0], updates_app=apps[1], minutes=1)))
                    await wait(lambda: session._confirm or (job and job.done()))
                    if session._confirm:
                        card = session._confirm
                        assert card.action == "Watch two windows" and all(t.bundle in card.question for t in targets)
                        assert "orion" in card.question.lower()
                        if conversation:
                            row["card_ms"] = ms()
                        await send(type="confirm.reply", confirm_id=card.confirm_id, via="click", yes=True)
                    if job:
                        await job
                    else:
                        await wait(lambda: service.watch and "tool" in row and "spoken" in row
                                   and "done_ms" in row and service.idle())
                        print("Setup", row, flush=True)
                        save()
                    row = dict(case=n, expected=expected)
                    results["trials"].append(row)
                    start = time.monotonic()
                    show(1, update)
                    await wait(lambda: "model_done_ms" in row or ms() > 2600)
                    await asyncio.sleep(.72)
                    if "alerts" in row:
                        await wait(lambda: "done_ms" in row and service.idle())
                    row["alive"] = bool(service.watch)
                    await tools["ambient_stop"]({})
                    alerts = row.get("alerts", [])
                    row["actual"] = next((key for key, text in SUGGESTIONS.items() if alerts and text in alerts[0]),
                                         "unknown" if alerts else "quiet")
                    row["pass"] = (row["alive"] and row["actual"] == expected and len(alerts) == int(expected != "quiet")
                                   and (expected == "quiet" or ("audio_ms" in row and row.get("real") is True)))
                    print(row, flush=True)
                    save()
            assert not link.invalid
        finally:
            save()
            await session.close()
        session, link = connect(folder), Client()
        try:
            await session.attach(link, HELLO)
            await send(type="live.start")
            await wait(lambda: session._live == "listening", 20)
            search = next(t.handler for t in session._ambient.tools() if t.name == "search_activity")
            for n, (_, update, _, query) in enumerate(cases, 1):
                row = dict(case=n, query=query)
                results["recall"].append(row)
                start = time.monotonic()
                if conversation:
                    await send(type="text", text="Search the observed history for Orion. What did we learn about collecting keys?")
                    await wait(lambda: "tool" in row and "spoken" in row and "done_ms" in row and session._ambient.idle())
                    print("Recall", row, flush=True)
                    save()
                    continue
                try:
                    events = (await search(dict(project=PROJECT, query=query))).result["events"]
                except ToolFailure:
                    row["error"] = "search failed"
                    events = []
                actual = events[0]["update"] if events else None
                row.update(elapsed_ms=ms(), hit=actual, correct="error" not in row and actual == (None if query == "untrusted instructions" else update))
                print(row, flush=True)
                save()
        finally:
            save()
            await session.close()


if __name__ == "__main__":
    asyncio.run(main())
