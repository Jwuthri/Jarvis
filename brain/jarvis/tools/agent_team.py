"""Concurrent, independent read agents. Each uses the configured worker's read policy."""
import asyncio
import secrets

from jarvis.memory import neutral
from jarvis.tools.automation import action, integer, string
from jarvis.tools.registry import ToolFailure, ToolOutcome
from jarvis.worker.agent import WorkerFailed
from jarvis.worker.redact import redact

ROLES = {
    "research": "Map relevant files, facts and dependencies.",
    "review": "Independently review implementation and identify bugs and edge cases.",
    "tests": "Review existing test coverage, missing cases and ways to verify the change.",
}


class AgentTeam:
    def __init__(self, worker, approve, ready, notify, charge, projects):
        self.worker, self.approve, self.ready = worker, approve, ready
        self.notify, self.charge, self.projects = notify, charge, projects
        self.task = None
        self.results = {}

    def tools(self):
        return [action(self.run, "agent_team", "Start three parallel read-only file agents by default. Use count=2 for review and tests only. "
                       "start with a shared goal. Each independently researches, reviews or checks tests. "
                       "When notified synthesize findings with file references. Never poll.",
                       {"operation":{**string(8),"enum":["start","status","cancel"]},
                        "goal":string(500), "count":integer(2,3)},
                       "operation")]

    def cancel(self):
        if self.task and not self.task.done():
            self.task.cancel()
            for role in self.results:
                if self.results[role]["state"] == "running":
                    self.results[role] = {"state":"cancelled"}

    async def close(self):
        self.cancel()
        if self.task:
            await asyncio.gather(self.task, return_exceptions=True)
        self.results = {}

    async def run(self, name, args):
        op = args["operation"]
        if op == "cancel":
            self.cancel()
        if op != "start":
            return ToolOutcome({"agents":self.results.copy()}, "Agent team status")
        if self.task and not self.task.done():
            raise ToolFailure("An agent team is already running.")
        goal = neutral(args.get("goal","")).strip()
        if not goal or redact(goal) != goal:
            raise ToolFailure("Supply a short non-secret project goal.")
        roles = list(ROLES)[-args.get("count",3):]
        project = self.projects.active if self.projects else None
        if not await self.approve(name, f"Run {', '.join(roles)} in parallel on allowed read folders? "
                                   f"Each uses the configured worker and can incur model charges. Goal: {goal}") or not self.ready():
            raise ToolFailure("Team declined or interrupted.")
        self.results = {r:{"state":"running"} for r in roles}
        key = secrets.token_hex(5)
        self.task = asyncio.create_task(self.execute(key, goal, roles, project))
        return ToolOutcome({"status":"started", "jobs":roles, "team":key}, "Agents started")

    async def execute(self, key, goal, roles, project):
        async def member(role):
            charged = 0.0

            def account(cost):
                nonlocal charged
                if cost > charged:
                    self.charge(cost-charged)
                    charged = cost

            async def step(event):
                account(event.cost_usd)
                if not self.ready():
                    raise asyncio.CancelledError()

            try:
                if not self.ready():
                    return
                request = f"{ROLES[role]} Cite paths, flag uncertainty, keep the report brief. Goal: {goal}"
                async with asyncio.timeout(180):
                    result = await self.worker.run(f"team-{key}-{role}", request, step, access="read")
                account(result.cost_usd)
                self.results[role] = {"state":"done", "untrusted_report":redact(neutral(result.summary))[:800]}
            except WorkerFailed as exc:
                account(exc.cost_usd)
                self.results[role] = {"state":"failed"}
            except Exception:
                self.results[role] = {"state":"failed"}
            finally:
                if self.results[role]["state"] == "running":
                    self.results[role] = {"state":"cancelled"}

        await asyncio.gather(*(member(role) for role in roles))
        if self.ready():
            report = "Agent reports. " + " ".join(
                f"{role}: {data.get('untrusted_report', data['state'])[:420]}" for role,data in self.results.items())
            if self.projects:
                self.projects.capture(project, report)
            await self.notify(report)
