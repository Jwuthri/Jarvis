"""Bounded voice plans. Only operator-enabled capabilities can be steps."""
from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, replace
from typing import Any, Callable

from jarvis.tools.routing import mode
from jarvis.tools.automation import action, string
from jarvis.tools.mcp_client import MCPClient, Server
from jarvis.tools.registry import Tool, ToolFailure, ToolOutcome

REF = re.compile(r"\$(\d+)\.([\w.-]+)")
LOCAL = {"mac_status", "mac_open_app", "mac_set_audio", "browser_tabs", "browser_snapshot", "browser_extract",
         "browser_fill", "browser_click", "browser_open", "verify_action", "list_scheduled_tasks", "schedule_task"}
READS = {"mac_status", "browser_tabs", "browser_snapshot", "browser_extract", "list_scheduled_tasks"}


@dataclass
class Step:
    tool: str
    args: dict
    server: Server | None
    when: dict | None


def resolve(value: Any, results: list[dict]) -> Any:
    if not isinstance(value, str) or not value.startswith("$"):
        return value
    match = REF.fullmatch(value)
    if not match or not 1 <= int(match[1]) <= len(results):
        raise ToolFailure("Reference must name an earlier step and field.")
    current = results[int(match[1])-1]["data"]
    for key in match[2].split("."):
        if isinstance(current, dict) and key in current:
            current = current[key]
        elif isinstance(current, list) and key.isdecimal() and int(key) < len(current):
            current = current[int(key)]
        else:
            raise ToolFailure("Required field absent. Check the earlier result.")
    if current is None or isinstance(current, (list, dict)):
        raise ToolFailure("References must resolve to individual non-null values.")
    return current


class Workflow:
    def __init__(self, client: MCPClient, local: list[Tool], ready: Callable[[], bool]):
        self.background_group = None
        self.skills = None
        self.client, self.ready = client, ready
        self.local = {t.name: t for t in local if t.name in LOCAL}

    def tools(self) -> list[Tool]:
        names = [f"{s.name}/{t}" for s in self.client.servers.values()
                 for t in s.tools if t in s.read_only or t in s.verify]
        schema = ('JSON array of 2-8 steps. Each step {"tool":"name","args":{...}}. Optional server for MCP. '
                  'Use "$1.field" or "$1.rows.0.name" for earlier data in arguments. '
                  'Optional "when":{"ref":"$1.field","equals":"value"} stops if false.')
        tool = action(self.run, "run_workflow", "Execute a multi-step task. Independent MCP reads run together. "
                      "Each change needs approval and verification. Use exact tool names. MCP server/tool pairs: "
                      + ", ".join(names)[:1400] + ". Local: " + ", ".join(self.local),
                      {"steps": string(6000, schema)}, "steps")
        return [replace(tool, deadline_s=240, start_text="Running workflow")]

    def parse(self, raw: str) -> list[Step]:
        try:
            rows = json.loads(raw)
            json.dumps(rows, allow_nan=False, ensure_ascii=False).encode()
        except (ValueError, RecursionError):
            raise ToolFailure("Invalid workflow JSON.") from None
        if not isinstance(rows, list) or not 1 <= len(rows) <= 8:
            raise ToolFailure("Plan up to eight steps.")
        steps = []
        for i, row in enumerate(rows):
            if not isinstance(row, dict) or row.keys() - {"tool", "args", "server", "when"}:
                raise ToolFailure("Invalid workflow step.")
            tool, args, when = row.get("tool"), row.get("args", {}), row.get("when")
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except (ValueError, RecursionError):
                    raise ToolFailure("Invalid argument object.") from None
            if not isinstance(tool, str) or not isinstance(args, dict) or any(isinstance(v, (dict, list)) for v in args.values()):
                raise ToolFailure("Use a tool name and flat argument object.")
            tool = tool.removeprefix("functions.")
            if tool == "mcp_call":
                if "server" in row or set(args) - {"server", "tool", "arguments"}:
                    raise ToolFailure("Invalid nested MCP call.")
                row["server"] = args.get("server")
                tool = args.get("tool")
                try:
                    args = json.loads(args.get("arguments", "{}"))
                except (TypeError, ValueError, RecursionError):
                    raise ToolFailure("Invalid nested arguments.") from None
                if not isinstance(tool, str) or not isinstance(args, dict) or any(isinstance(v, (dict, list)) for v in args.values()):
                    raise ToolFailure("Invalid nested call.")
            # Also accept the indexed JSON spelling for a field, without evaluating expressions.
            def field(v):
                return re.sub(r"\[(\d+)\]", r".\1", v) if isinstance(v, str) and v.startswith("$") else v
            args = {k: field(v) for k, v in args.items()}
            if isinstance(when, dict) and "ref" in when:
                when["ref"] = field(when["ref"])
            if when is not None and (not isinstance(when, dict) or set(when) != {"ref", "equals"}
                                     or not isinstance(when["ref"], str) or not REF.fullmatch(when["ref"])):
                raise ToolFailure("Invalid condition.")
            for val in [*args.values(), *([when["ref"]] if when else [])]:
                if isinstance(val, str) and val.startswith("$"):
                    ref = REF.fullmatch(val)
                    if not ref or not 1 <= int(ref[1]) <= i:
                        raise ToolFailure("Only backward field references are allowed.")
            server = None
            if "server" in row or tool not in self.local:
                if "/" in tool and "server" not in row:
                    row["server"], tool = tool.split("/", 1)
                if "." in tool and "server" not in row and tool.split(".", 1)[0] in self.client.servers:
                    row["server"], tool = tool.split(".", 1)
                candidates = [s for s in self.client.servers.values() if ("server" not in row or s.name == row["server"])
                              and (tool in s.read_only or tool in s.verify)]
                if len(candidates) != 1:
                    raise ToolFailure("Choose one enabled read or verifiable action. Discover MCP tools if needed.")
                server = candidates[0]
            else:
                params = self.local[tool].parameters
                if args.keys() - params["properties"].keys() or set(params["required"]) - args.keys():
                    raise ToolFailure("Invalid local step arguments.")
            if server and server.workspace:
                from jarvis.tools.delegation import FIELDS
                required = {"name", "text"} if tool == "note_save" else {FIELDS[tool]} if tool in FIELDS else set()
                if tool != "calendar_agenda" and any(k not in args or not isinstance(args[k], str)
                                                    or not args[k].strip() for k in required):
                    raise ToolFailure(f"Missing required fields for {tool}: {sorted(required)}. Nothing ran.")
                if tool == "note_save":
                    # For a whole-note copy the only transferable content is its text.
                    ref = re.fullmatch(r"\$(\d+)\.(field|content)", args["text"])
                    if ref and steps[int(ref[1])-1].tool == "note_read" and steps[int(ref[1])-1].server == server:
                        args["text"] = f"${ref[1]}.text"
                    dest = args["name"]
                    if dest.startswith("$") or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9 _-]{0,63}", dest):
                        raise ToolFailure("Use an explicit note destination.")
                    if any(s.server == server and s.tool == tool and s.args["name"].casefold() == dest.casefold()
                           for s in steps):
                        raise ToolFailure("Duplicate destination. Plan a single final write.")
            steps.append(Step(tool, args, server, when))
        return steps

    async def run(self, name: str, args: dict, *, learn=True) -> ToolOutcome:
        steps = self.parse(args["steps"])
        if self.background_group and self.client.transcript and all(s.server and s.server.workspace and
                s.tool in s.server.read_only and not s.when for s in steps):
            text = await self.client.transcript()
            if mode(text) == "defer":
                raise ToolFailure("Use defer_lookup. Nothing ran.")
            if mode(text) == "background":
                return await self.background_group([self.mcp_args(s, []) for s in steps])
        # Validate explicit destinations before starting even the first read.
        for step in steps:
            if step.server and step.server.workspace and step.tool == "note_save":
                await self.client.prepare({"server": step.server.name, "tool":step.tool,
                                           "arguments":json.dumps(step.args)})
        results = []
        while len(results) < len(steps):
            i = len(results)
            if not self.ready():
                raise ToolFailure("Workflow stopped because the session is unavailable.")
            try:
                step = steps[i]
                if step.when:
                    actual = resolve(step.when["ref"], results)
                    expected = step.when["equals"]
                    if type(actual) is not type(expected) or actual != expected:
                        return ToolOutcome({"status": "condition_not_met", "steps": results, "skipped_from": i+1},
                                           "Condition not met")
                group = []
                # A condition, dependency or mutation is a barrier. Resolve only data already available.
                for candidate in steps[i:i+3]:
                    if not candidate.server or candidate.tool not in candidate.server.read_only:
                        break
                    if group and (candidate.when or any(str(v).startswith("$") for v in candidate.args.values())):
                        break
                    group.append(candidate)
                if len(group) > 1:
                    calls = [self.mcp_args(s, results) for s in group]
                    outputs = await self.client.parallel_reads(calls)
                else:
                    group = [step]
                    if step.server:
                        output = await self.client.run("mcp_call", self.mcp_args(step, results), in_plan=True)
                    else:
                        output = await self.local[step.tool].handler({k: resolve(v, results) for k, v in step.args.items()})
                    outputs = [output]
                for item, output in zip(group, outputs, strict=True):
                    result = output.result
                    data = result
                    if item.server and "untrusted_data" in result:
                        try:
                            data = json.loads(result["untrusted_data"])
                        except ValueError:
                            data = result
                    ok = (output.phase == "ok" and "error" not in result and
                          (result.get("verified") is True or result.get("operation") == "read"
                           or (not item.server and item.tool in READS)))
                    results.append({"tool": item.tool, "ok": ok, "data": data, "parallel": len(group) > 1,
                                    "reused_read": result.get("reused_read", False), "verification": result.get("verification")})
                if not all(r["ok"] for r in results[-len(group):]):
                    raise ToolFailure("A step failed or was unverified. Do not repeat actions.")
            except ToolFailure as exc:
                completed = [r["tool"] for r in results if r["ok"]]
                verified_changes = [r["tool"] for step, r in zip(steps, results)
                                    if r["ok"] and step.server and step.tool in step.server.verify]
                failed = next((n for n, r in enumerate(results, 1) if not r["ok"]), i+1)
                guidance = (f"Report failure of {steps[failed-1].tool}. Never claim that step succeeded. "
                            "Only completed_tools ran successfully.")
                if verified_changes:
                    guidance = ("First report that these changes already succeeded and were verified: "
                                + ", ".join(verified_changes) + ". They were not rolled back. "
                                "Do not repeat them. " + guidance)
                return ToolOutcome({"status": "stopped", "error": str(exc), "steps": results,
                                    "completed_tools": completed, "verified_changes": verified_changes, "stopped_at": failed,
                                    "stopped_tool": steps[failed-1].tool,
                                    "guidance": guidance}, "Workflow stopped", "denied")
        outcome = {"status":"completed", "steps":results, "verified_steps":sum(bool(r["verification"] and r["ok"]) for r in results)}
        if learn and self.skills:
            try:
                if self.skills.observe(steps, results):
                    outcome["suggestion"] = "Offer to save this repeated routine. Say: Save the suggested skill as, followed by a name."
            except (ToolFailure, OSError, ValueError, TypeError, AttributeError):
                pass  # Recording an optional suggestion must never turn a completed task into a failure.
        return ToolOutcome(outcome, "Workflow completed")

    @staticmethod
    def mcp_args(step: Step, results: list[dict]) -> dict:
        values = {k: resolve(v, results) for k, v in step.args.items()}
        encoded = json.dumps(values, ensure_ascii=False, allow_nan=False)
        if len(encoded) > 4000:
            raise ToolFailure("Resolved input too large.")
        return {"server": step.server.name, "tool": step.tool, "arguments": encoded}
