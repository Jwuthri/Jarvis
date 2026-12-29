"""Paid Mac voice trials for the five workflow tools. Isolated temporary data and a simulated file worker."""
import argparse
import asyncio
import json
import re
import tempfile
from pathlib import Path

from tests.live.assistant_voice import Scenario, CostMeter, MODEL, LIVE_PRICES, OUT, run

TRIALS = [
    ("undo_action", "Undo the last reversible change. Remove the reminder I just scheduled."),
    ("notifications", "Turn on notification focus mode for twenty minutes. Batch routine alerts."),
    ("agent_team", "Start a team of three parallel read only agents to review project Atlas, including its tests."),
    ("project_context", "Open the persistent project called Atlas and tell me where we left off."),
    ("teach_workflow", "Start learning a workflow called Travel by demonstration in browser tab one."),
]


class Trial(Scenario):
    def __init__(self, key, prompt, folder):
        super().__init__("universal_search", folder)
        self.key, self.prompt = key, prompt
        self.servers = ()
        self.downloads = folder if key == "teach_workflow" else None
        self.worker.summary = "Sample read-only check completed."

    def approve(self, name, detail):
        return name == self.key

    async def prepare_session(self, session):
        self.session = session
        if self.key == "undo_action":
            service = session._proactive
            service.items = {"demo":{"kind":"reminder","message":"Fixture","due":4102444800}}
            service.save(service.items)
            session._journal.schedule(service,"demo")
        if self.key == "project_context":
            session._projects.append("atlas", {"next":"Review the release checklist"})
        if self.key == "teach_workflow":
            browser = session._browser
            browser.context = await browser.new_context()
            browser.context.on("page",browser.register)
            await browser.context.route("**/*",lambda route: route.fulfill(content_type="text/html",
                                        body="<label>City<input></label>"))
            page = await browser.context.new_page()
            await page.goto("https://example.com/form")

    async def followup(self, session, mic, row):
        if self.key == "agent_team":
            await asyncio.sleep(3)

    async def record(self, row, link):
        s = self.session
        if self.key == "undo_action":
            success = not s._proactive.items and json.loads(s._proactive.path.read_text()) == {}
        elif self.key == "notifications":
            seconds = s._notices.focus_until - s._notices.clock()
            success = 1150 < seconds <= 1200 and s._notices.hold("Routine notice")
        elif self.key == "agent_team":
            success = self.worker.accesses == ["read"]*3 and len(s._team.results) == 3
        elif self.key == "project_context":
            success = s._projects.active == "atlas" and "checklist" in str(row["replies"]).lower()
        else:
            success = bool(s._demos.recording and s._demos.recording[0] == "travel")
            if success:
                await s._browser.tabs[1].get_by_label("City").fill("Rome")
                success = await s._demos.stop() == [{"field":"City"}]
        row["passed"] = bool(success and not row["errors"] and False not in row["approvals"])
        print(self.key, row["passed"], flush=True)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag")
    parser.add_argument("keys", nargs="*")
    args = parser.parse_args()
    if not re.fullmatch("[a-z0-9-]+",args.tag):
        parser.error("Choose a lowercase tag.")
    OUT.mkdir(parents=True,exist_ok=True)
    meter = CostMeter(OUT,MODEL,LIVE_PRICES[MODEL])
    for i,(key,prompt) in enumerate(TRIALS,111):
        if args.keys and key not in args.keys:
            continue
        if meter.capped or (OUT/f"{args.tag}-{i}.json").exists():
            parser.error("Check the cost cap and use a fresh tag.")
        with tempfile.TemporaryDirectory() as tmp:
            await run(i,args.tag,meter,Path(tmp),scenario=Trial(key,prompt,Path(tmp)))


if __name__ == "__main__":
    asyncio.run(main())
