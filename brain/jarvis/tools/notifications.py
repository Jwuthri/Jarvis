"""Chat-first notification delivery. Only trusted event categories can bypass focus."""
import asyncio
import time
from collections import deque

from jarvis.memory import neutral
from jarvis.tools.automation import action, integer, string
from jarvis.tools.registry import ToolOutcome


class Notifications:
    def __init__(self, available, announce, clock=time.monotonic):
        self.available, self.announce, self.clock = available, announce, clock
        self.focus_until = 0
        self.pending = deque(maxlen=20)
        self.recent = {}
        self.timer = None

    def tools(self):
        return [action(self.run, "notifications", "Manage spoken interruptions. focus batches routine messages "
                       "for minutes. resume reads a digest. digest reads pending notices without ending focus. "
                       "Time-based reminders remain enabled.",
                       {"operation":{**string(10),"enum":["focus","resume","digest","status"]},
                        "minutes":integer(1,480)}, "operation")]

    def reset(self):
        if self.timer:
            self.timer.cancel()
        self.timer = None
        self.pending.clear()
        self.recent.clear()
        self.focus_until = 0

    def hold(self, text, *, reminder=False):
        now = self.clock()
        key = (reminder, " ".join(text.casefold().split()))
        self.recent = {k:t for k,t in self.recent.items() if t > now-60}
        if key in self.recent:
            return True
        self.recent[key] = now
        if self.available() and (reminder or now >= self.focus_until):
            return False
        self.pending.append(neutral(text)[:240])
        self.arm()
        return True

    def arm(self):
        if not self.timer or self.timer.done():
            self.timer = asyncio.create_task(self.flush())

    async def flush(self):
        while self.pending:
            await asyncio.sleep(2)
            if self.available() and self.clock() >= self.focus_until:
                digest = self.digest()
                await self.announce(digest)

    def digest(self):
        count = len(self.pending)
        latest = list(self.pending)[-5:]
        self.pending.clear()
        return f"{count} deferred notifications. Most recent: " + " • ".join(latest)

    async def run(self, name, args):
        op = args["operation"]
        if op == "focus":
            self.focus_until = self.clock() + 60 * args.get("minutes", 30)
        if op == "resume":
            self.focus_until = 0
        result = {"focus_seconds":max(0, round(self.focus_until-self.clock())), "deferred":len(self.pending)}
        if op in ("resume","digest") and self.pending:
            result["untrusted_digest"] = self.digest()
        return ToolOutcome(result, "Notification preferences")
