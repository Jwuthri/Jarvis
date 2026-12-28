"""Live, paid Mac benchmark. Requires Safari, Chrome and TextEdit running with zero windows."""
import asyncio
import json
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from jarvis import decide
from jarvis.config import voice_instructions
from jarvis.control.macos_background import Accessibility
from jarvis.live.base import ResponseDone, ToolCall, Transcript
from jarvis.live.openai_realtime import OpenAIRealtimeBackend
from jarvis.memory import MemoryStore
from jarvis.session import Session
from jarvis.tools.ambient import ActivityMemory, observe, resolve
from tests.unit.test_session import HELLO, MemoryLink

clock = time.monotonic
CASES = [
    ("both", [
        ("Atlas build running", False), ("Atlas build running 50%", False),
        ("AtlasX build failed", False), ("Atlas build failed", True),
        ("Atlas build failed again", False), ("Atlas build retrying", False),
        ("Atlas build passed", True), ("Atlas build not completed", False),
        ("Atlas tests running", False), ("Atlas tests passed", True),
        ("Atlas deploy waiting for approval", True), ("Atlas deploy succeeded", True),
    ]),
    ("blockers", [("Atlas backup running", False), ("Atlas backup completed", False),
                  ("Atlas export started", False), ("Atlas export timed out", True)]),
    ("completion", [("Atlas upload pending", False), ("Atlas upload failed", False),
                    ("Atlas upload running", False), ("Atlas upload complete", True)]),
]


def passed(row, backend):
    if not row["expected"]:
        return "alerts" not in row and "audio_ms" not in row
    title = row["title"]
    topic = title.split()[1].removesuffix("s")
    status = "needs attention" if title.endswith(("failed", "approval", "timed out")) else "finished"

    def matches(text):
        text = text.lower().replace("recovered", "finished")
        return all(word in text for word in ("atlas", topic, status))

    return (len(row.get("alerts", [])) == 1 and matches(row["alerts"][0])
            and "audio_ms" in row and matches(row.get("spoken", "")) and row.get("backend") == backend)


def window(target, marker=None):
    ax = Accessibility()
    with ax._owned(ax.application(target.pid)) as app, ax._value(app, "AXWindows") as windows:
        with ax._value(app, "AXMainWindow") as w:
            if marker is None:
                if w or ax._cf.items(windows):
                    raise RuntimeError("Use an app with zero open windows")
                return
            if w and marker in (ax.text_attribute(w, "AXTitle") or ""):
                with ax._value(w, "AXCloseButton") as button:
                    if button and ax.perform(button, "AXPress"):
                        return
            raise RuntimeError("Could not verify benchmark window for cleanup")


async def wait(check, timeout=12):
    async with asyncio.timeout(timeout):
        while not check():
            await asyncio.sleep(.025)


async def run(app, folder, rows):
    target = resolve(app)
    window(target)
    token = secrets.token_hex(10)
    streams = []

    async def serve(reader, writer):
        try:
            path = (await reader.readuntil(b"\r\n\r\n")).split()[1].decode()
            if path == "/" + token:
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n\r\n" +
                             f"""<title>{token} Atlas job running</title><h1>Jarvis local test</h1>
                             <script>new EventSource('/{token}/events').onmessage=e=>{{
                             document.title='{token} '+e.data;document.body.innerText=e.data}}</script>""".encode())
            elif path == f"/{token}/events":
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\n: ready\n\n")
                streams.append(writer)
                await reader.read()
            else:
                writer.write(b"HTTP/1.1 404 Not Found\r\nConnection: close\r\n\r\n")
            await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/{token}"
    roles = json.loads((Path.home() / ".jarvis/settings.json").read_text())["values"]["roles"]
    voice = roles["voice"]
    assert voice["provider"] == "openai" and roles["decision"]["provider"] == "openai"
    real = decide.make_decider("openai:" + roles["decision"]["model"])
    assert isinstance(real, decide.Guarded)
    row = {}
    start = clock()

    def ms():
        return round(1000 * (clock() - start))

    class Decisions:
        name = real.name

        async def decide(self, questions, **kwargs):
            current = row
            current["decision_start_ms"] = ms()
            answers = await real.decide(questions, **kwargs)
            current.update(backend=answers[0].backend, choice=answers[0].choice, decision_end_ms=ms())
            return answers

    class Link(MemoryLink):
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
            row["tool_result_ms"] = ms()
            row["tool_error"] = result.get("ok") is False
            row.pop("done_ms", None)
            if "spoken" in row:
                row["preamble"] = row.pop("spoken")
            return await super().send_tool_result(call_id, name, result, scheduling)

        async def events(self):
            async for ev in super().events():
                if isinstance(ev, ToolCall):
                    row.setdefault("tools", []).append(ev.name)
                if isinstance(ev, Transcript) and ev.role == "model" and ev.final:
                    row["spoken"] = ev.text
                if isinstance(ev, ResponseDone):
                    row["done_ms"] = ms()
                    asyncio.create_task(send(type="playback", response=ev.response, state="done",
                                             played_ms=round(ev.total_samples / 24), underruns=0))
                yield ev

    async def send(**msg):
        await session.handle_text(link, json.dumps(msg))

    link = Link()
    session = Session(backend_factory=Backend, provider="openai", model=voice["model"], voice=voice["voice"],
                      language="en-US", instructions=voice_instructions(look_closely=False, memory=True),
                      vision=None, schedule_dir=folder, memory=MemoryStore(folder), ambient_decider=Decisions())
    service = session._ambient
    tools = {t.name: t.handler for t in service.tools()}

    def answered():
        return "tool_result_ms" in row and "spoken" in row and "done_ms" in row and service.idle()

    def open_document(title):
        path = folder / f"{token} {title}.txt"
        path.write_text("Synthetic Jarvis benchmark document.")
        subprocess.run(["open", "-g", "-a", app, str(path)], check=True)

    try:
        if app == "TextEdit":
            open_document("Atlas job running")
        else:
            subprocess.run(["open", "-g", "-a", app, url], check=True)
            await wait(lambda: streams)
        await wait(lambda: observe(target, "atlas") == ("job", "running"))
        await session.attach(link, HELLO)
        await send(type="live.start")
        await wait(lambda: session._live == "listening", 20)
        print(app, real.name, voice["model"], flush=True)
        if app != "Safari":
            start = clock()
            await send(type="text", text="Look up the last observed Atlas upload status from my previous session. What was it?")
            await wait(answered)
            print("Recall", row, flush=True)
            rows.append(dict(app=app, check="recall", **row))
        for goal, cases in CASES:
            if goal == "both":
                row = {}
                start = clock()
                await send(type="text", text=f"Watch {app} for Atlas project blockers and completions for 10 minutes. Start now.")
                await wait(lambda: session._confirm or answered())
                card = session._confirm
                if card and card.action == "Watch project" and target.bundle in card.question and "atlas (both)" in card.question:
                    row["confirmation_ms"] = ms()
                    await send(type="confirm.reply", confirm_id=card.confirm_id, via="click", yes=True)
                    await wait(lambda: service.watch and answered())
                print("Start", row, flush=True)
                rows.append(dict(app=app, check="start", **row))
                assert not session._confirm
            if not service.watch:
                job = asyncio.create_task(tools["ambient_start"](dict(app=app, project="Atlas", goal=goal)))
                await wait(lambda: session._confirm or job.done())
                if not job.done():
                    card = session._confirm
                    assert card.action == "Watch project" and target.bundle in card.question
                    await send(type="confirm.reply", confirm_id=card.confirm_id, via="click", yes=True)
                await job
            for title, expected in cases:
                row = dict(app=app, goal=goal, title=title, expected=expected, voice=voice["model"])
                rows.append(row)
                start = clock()
                if app == "TextEdit":
                    window(target, token)
                    await asyncio.to_thread(open_document, title)
                else:
                    streams[-1].write(f"data: {title}\n\n".encode())
                    await streams[-1].drain()
                await asyncio.sleep(.85)
                ax = Accessibility()
                with ax._owned(ax.application(target.pid)) as proc, ax._value(proc, "AXMainWindow") as win:
                    assert win and token + " " + title in ax.text_attribute(win, "AXTitle")
                if expected or "decision_start_ms" in row:
                    await wait(lambda: "decision_end_ms" in row or ms() > 5000)
                    await asyncio.sleep(.25)
                if "alerts" in row:
                    await wait(lambda: "done_ms" in row and service.idle())
                assert service.task and not service.task.done()
                row["passed"] = passed(row, real.name)
                print(row, flush=True)
            await tools["ambient_stop"]({})
        assert not link.invalid
        recalled = (await tools["recall_activity"]({"project": "Atlas"})).result["events"]
        assert recalled and recalled == ActivityMemory(MemoryStore(folder).folder).history("atlas")[-12:]
        assert token not in (folder / "memory/activity.jsonl").read_text()
        print("Reload verified", len(recalled), flush=True)
    finally:
        await session.close()
        server.close()
        for stream in streams:
            stream.close()
        window(target, token)
        await asyncio.wait_for(server.wait_closed(), 3)


async def main():
    rows = []
    with tempfile.TemporaryDirectory() as path:
        try:
            for app in ("Safari", "Google Chrome", "TextEdit"):
                await run(app, Path(path), rows)
            cases = [r for r in rows if "expected" in r]
            print(sum(r["passed"] for r in cases), "passed out of", len(cases))
        finally:
            Path(sys.argv[1]).write_text(json.dumps(rows, indent=2) + "\n")


if __name__ == "__main__":
    asyncio.run(main())
