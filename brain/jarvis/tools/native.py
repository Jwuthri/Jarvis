"""Native Mac operations. Commands and scripts are fixed by Jarvis, never supplied by the model."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import signal
import tempfile
from pathlib import Path
from typing import Any

from jarvis.control.apps import find_installed
from jarvis.control.guards import DENIED_APPS
from jarvis.tools.automation import Approve, action, integer, string
from jarvis.tools.registry import Tool, ToolFailure, ToolOutcome
from jarvis.tools.verification import Verifier, evidence

OSA = "/usr/bin/osascript"
SHORTCUTS = "/usr/bin/shortcuts"
AUDIO = "set v to get volume settings\nreturn {output volume of v, output muted of v}"


async def command(*args: str, data: bytes = b"") -> str:
    """Bound stdout, isolate the subprocess group and reap it on STOP or timeout."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, start_new_session=True,
            env={k: os.environ[k] for k in ("HOME", "USER", "TMPDIR", "PATH", "LANG") if k in os.environ},
        )
    except OSError:
        raise ToolFailure("The macOS utility is unavailable.") from None
    try:
        async with asyncio.timeout(35):
            assert proc.stdin and proc.stdout
            proc.stdin.write(data)
            proc.stdin.close()
            output = bytearray()
            while block := await proc.stdout.read(8192):
                output.extend(block)
                if len(output) > 65536:
                    raise ToolFailure("Mac output too large. Check the result before retrying.")
            if await proc.wait():
                raise ToolFailure("macOS returned an error. Check permissions and the result before retrying.")
            return output.decode("utf-8", "replace")
    except TimeoutError:
        raise ToolFailure("Mac operation timed out. Check the result before retrying.") from None
    finally:
        if proc.returncode is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await proc.wait()


async def audio_state() -> dict[str, Any]:
    level, muted = (await command(OSA, "-e", AUDIO)).strip().split(", ")
    if not level.isdecimal() or muted not in {"true", "false"}:
        raise ToolFailure("This output device does not report volume.")
    return {"volume": int(level), "muted": muted == "true"}


def front_app() -> str | None:
    from AppKit import NSWorkspace
    from Foundation import NSDate, NSRunLoop

    # Asyncio does not service Cocoa's application activation notifications.
    workspace = NSWorkspace.sharedWorkspace()
    NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(.002))
    app = workspace.frontmostApplication()
    return str(app.bundleIdentifier()) if app and app.bundleIdentifier() else None


class NativeMac:
    def __init__(self, approve: Approve, verifier: Verifier, *, denied: frozenset[str] = frozenset(DENIED_APPS)):
        self.denied = denied
        self.approve, self.verifier = approve, verifier
        self.lock = asyncio.Lock()
        self.journal = None

    def tools(self) -> list[Tool]:
        tools = [
            action(self.run, "mac_status", "Read the front app bundle ID, output volume and mute state.", {}),
            action(self.run, "mac_set_audio", "Change output volume (0–100) or mute state and verify.",
                   {"volume": integer(0, 100), "mute": {**string(3), "enum": ["on", "off"]}}),
            action(self.run, "mac_open_app", "Launch or foreground one installed app by name and verify focus.",
                   {"app": string(100)}, "app"),
            action(self.run, "mac_clipboard", "Read clipboard text with approval, or set and verify text when supplied.",
                   {"text": string(4000)}),
        ]
        if Path(SHORTCUTS).is_file():
            tools.extend([
                action(self.run, "mac_list_shortcuts", "List available Apple Shortcuts by name after approval.", {}),
                action(self.run, "mac_run_shortcut", "Run one existing Apple Shortcut by exact name, optionally with text input.",
                       {"name": string(180), "input": string(2000)}, "name"),
            ])
        return tools

    async def allow(self, name: str, detail: str) -> None:
        if not await self.approve(name, detail):
            raise ToolFailure("Mac action declined.")

    async def run(self, name: str, args: dict[str, Any]) -> ToolOutcome:
        async with self.lock:
            result = await self.execute(name, args)
        text = "Mac state read" if "verified" not in result else "Mac action verified" if result["verified"] else "Mac effect unverified"
        return ToolOutcome(result, text)

    async def execute(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "mac_status":
            bundle = front_app()
            result = {"front_app": bundle if bundle not in self.denied else None}
            try:
                result.update(await audio_state())
            except (ToolFailure, ValueError):
                result["audio"] = "unavailable"
            return result
        if name == "mac_set_audio":
            if not args:
                raise ToolFailure("Give a volume or mute state.")
            desired = {}
            script = "set volume"
            if "volume" in args:
                desired["volume"] = int(args["volume"])
                script += f' output volume {desired["volume"]}'
            if "mute" in args:
                desired["muted"] = args["mute"] == "on"
                script += " with output muted" if desired["muted"] else " without output muted"
            await self.allow(name, f"Change Mac audio to {desired}?")
            before = await audio_state() if self.journal else None
            await command(OSA, "-e", script)

            async def check_audio():
                state = await audio_state()
                return all(state[k] == v for k, v in desired.items())

            result = {"requested": desired, **await self.verifier.check("Mac output settings", check_audio, settle=.4)}
            if before and result["verified"]:
                after = await audio_state()
                if before != after and all(after[k] == v for k, v in desired.items()):
                    async def restore():
                        async with self.lock:
                            if not self.journal.ready() or await audio_state() != after:
                                return False
                            original = f'set volume output volume {int(before["volume"])}'
                            original += " with output muted" if before["muted"] else " without output muted"
                            await command(OSA, "-e", original)
                            return await audio_state() == before
                    self.journal.add(f"Restore Mac audio to {before}", restore)
            return result
        if name == "mac_open_app":
            apps = await asyncio.to_thread(find_installed, args["app"])
            if len(apps) != 1 or apps[0].bundle_id in self.denied:
                raise ToolFailure("Choose one unambiguous installed app outside the protected app list.")
            app = apps[0]
            await self.allow(name, f"Bring {app.name} ({app.bundle_id}) to the front?")
            await command("/usr/bin/open", "-b", app.bundle_id)

            async def focused():
                return front_app() == app.bundle_id

            return {"app": app.name, **await self.verifier.check("Frontmost app bundle", focused, settle=3)}
        if name == "mac_clipboard":
            if "text" not in args:
                await self.allow(name, "Share up to 4,000 characters of your clipboard with the voice model?")
                text = await command("/usr/bin/pbpaste")
                return {"untrusted_text": text[:4000], "truncated": len(text) > 4000}
            text = args["text"]
            await self.allow(name, "Replace your clipboard with this text? " + json.dumps(text, ensure_ascii=False))
            digest = hashlib.sha256(text.encode()).digest()
            await command("/usr/bin/pbcopy", data=text.encode())

            async def copied():
                return hashlib.sha256((await command("/usr/bin/pbpaste")).encode()).digest() == digest

            return await self.verifier.check("Exact clipboard text", copied)
        if name == "mac_list_shortcuts":
            await self.allow(name, "Share your Shortcut names with the voice model?")
            names = (await command(SHORTCUTS, "list")).splitlines()
            return {"untrusted_names": names[:100], "truncated": len(names) > 100}
        shortcut = args["name"]
        if shortcut.startswith("-") or not shortcut.isprintable():
            raise ToolFailure("Invalid Shortcut name.")
        detail = f"Run Apple Shortcut “{shortcut}”? It can change files or send data. Share its text output with the voice model?"
        if "input" in args:
            detail += " Input: " + json.dumps(args["input"], ensure_ascii=False)
        await self.allow(name, detail)
        if (await command(SHORTCUTS, "list")).splitlines().count(shortcut) != 1:
            raise ToolFailure("Choose a unique installed Shortcut by exact name.")
        with tempfile.TemporaryDirectory() as tmp:
            argv = [SHORTCUTS, "run", shortcut]
            if "input" in args:
                path = Path(tmp) / "input.txt"
                path.write_text(args["input"])
                argv.extend(["--input-path", str(path)])
            output = await command(*argv)
        return {"completed": True, "untrusted_output": output[:3000],
                **evidence(None, "Shortcut process exited successfully. Downstream effects unknown.")}
