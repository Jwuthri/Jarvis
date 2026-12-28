"""Conservative English workspace grammar. Unknown requests retain normal tool dispatch."""
import asyncio
import json
import re
from dataclasses import dataclass, replace

from jarvis.tools.registry import ToolFailure, ToolOutcome

SOURCES = {"gmail": "gmail_search", "calendar": "calendar_agenda", "drive": "drive_find",
           "notion": "notion_search"}
CANDIDATES = {"mcp_call", "mcp_discover", "run_workflow", "defer_lookup", "resume_lookup",
              "lookup_status", "notify_user"}


def mode(text):
    words = text.casefold().replace("’", "'")
    if re.search(r"\b(?:don't|never|not|no|without|instead of)\b[^.!?]{0,48}\b(?:background|asynchronously|defer|later)\b", words):
        return "foreground"
    if re.search(r"\b(?:defer|postpone|save .*?for later|save .*?pending lookup)\b", words):
        return "defer"
    if re.search(r"\b(?:resume|continue)\b.*\b(?:lookup|search|pending)\b", words):
        return "resume"
    if re.search(r"\b(?:in the background|asynchronously|background (?:lookups?|search|check|read|task)|background (?:gmail|drive|calendar|notion) search)\b", words):
        return "background"
    return "foreground"


@dataclass(frozen=True)
class Route:
    name: str
    args: dict


def lookup(tool, **args):
    return {"server":"workspace", "tool":tool, "args":args}


def explicit_transfer(words):
    """Only complete positive imperative forms may generate a write plan."""
    prefix = r"(?:(?:please |in (?:a |one |the )?workflow[, ]+|use (?:a |one )workflow to )*)"
    suffix = r"(?:[., ]+(?:using|use) (?:a |one )workflow)?[.! ]*"
    dest = r"(?:a |the |my )?(?:new )?(?:local )?note (?:named|called) ([\w-]+)"
    copy = re.fullmatch(
        prefix + r"copy (?:the entire text of )?(?:my |the )?"
        r"(?:local ([\w-]+) note|(?:local )?note (?:called|named) ([\w-]+)) (?:to|into) "
        + dest + r"(?: (?:only )?if (?:found|it exists))?" + suffix, words)
    conditional = re.fullmatch(
        prefix + r"read (?:my |the )?(?:local )?note (?:called|named) ([\w-]+)"
        r" (?:and|then) (?:if it exists[,]? )?copy (?:it|its text) (?:to|into) "
        + dest + r"(?: (?:only )?if (?:found|it exists))?" + suffix, words)
    if copy or conditional:
        source, target = (copy[1] or copy[2], copy[3]) if copy else conditional.groups()
        if source != target:
            save = lookup("note_save", name=target, text="$1.text")
            save["when"] = {"ref":"$1.found", "equals":True}
            return [lookup("note_read", name=source), save]
    for pattern, tool, field in (
        (r"check (?:the )?([\w-]+) calendar and save (?:just )?the (?:room name|location)",
         "calendar_agenda", "events.0.location"),
        (r"search gmail for ([\w-]+) and save (?:just )?the sender(?: name)?",
         "gmail_search", "messages.0.from"),
    ):
        transfer = re.fullmatch(prefix + pattern + r" (?:to|in) " + dest + suffix, words)
        if transfer:
            return [lookup(tool, query=transfer[1]), lookup("note_save", name=transfer[2], text="$1."+field)]
    return []


def route(text, enabled):
    """Compile only explicit read targets and simple whole-note copies."""
    intent = mode(text)
    words = text.casefold()
    if re.search(r"\b(?:don.t|do not|never|except|exclude|cancel|stop|ignore|instead|or|without|delete|not|no)\b", words):
        return None
    if intent == "resume" and "resume_lookup" in enabled and not re.search(r"\d", words):
        return Route("resume_lookup", {})
    if intent == "defer":
        note = re.fullmatch(
            r"(?:please )?(?:defer|postpone) (?:a |the )?lookup of (?:my |the )?"
            r"local ([\w-]+) note(?: for later)?[.! ]*", words)
        if note and {"note_read","defer_lookup"} <= enabled:
            return Route("defer_lookup", {"tool":"note_read","value":note[1]})
        return None
    steps = explicit_transfer(words) if "workflow" in words and intent == "foreground" else []
    if not steps and re.search(r"\b(?:workflow|parallel|background|asynchronously)\b", words):
        if re.search(r"\b(?:save|replace|send|post|write|schedule|draft|update)\b", words):
            return None
        names = re.findall(r"\b(gmail|drive|calendar|notion)\b", words)
        if names and "copy" not in words and len(names) <= 3 and len(set(names)) == len(names):
            queries = re.findall(
                r"\b(?:for|check|search|get the)\s+([\w-]+)"
                r"(?=\s+(?:sender|on|in|from|and notify|and let me know)\b|[.,;!?]|$)", text, re.I)
            queries = [q for q in queries if q.lower() not in SOURCES]
            if len(queries) == 1 and queries[0].lower() not in {*SOURCES,"the","both","my","and"}:
                steps = [lookup(SOURCES[n],query=queries[0]) for n in names]
        elif "github" in words:
            paths = re.findall(r"\b([\w-]+)(?:\s+slash\s+|/)([\w.-]+)", words)
            if 1 <= len(paths) <= 3:
                steps = [lookup("github_repo",repo=a+"/"+b.rstrip(".")) for a,b in paths]
        elif "note" in words:
            pair = re.search(r"\b(?:local )?notes (\w+) and (\w+)\b|\b(\w+) and (\w+) notes\b", words)
            source = re.search(r"\bnote (?:called|named) ([\w-]+)\b|\blocal ([\w-]+) note\b", words)
            if "copy" in words:
                return None
            elif pair:
                steps = [lookup("note_read",name=n) for n in pair.groups() if n]
            elif source and intent == "background":
                steps = [lookup("note_read",name=source[1] or source[2])]
    if not steps or any(s["tool"] not in enabled for s in steps):
        return None
    if len(steps)==1:
        step = steps[0]
        return Route("mcp_call", {"server":"workspace","tool":step["tool"],"arguments":json.dumps(step["args"])})
    return Route("run_workflow", {"steps":json.dumps(steps)})


class WorkspaceRouter:
    """Bind decisions to a single user input and coalesce competing model proposals."""
    def __init__(self, client, fresh):
        self.client, self.fresh = client, fresh
        self.lock = asyncio.Lock()
        self.claimed = None

    def wrap(self, tools):
        registry = {t.name:t for t in tools}
        server = self.client.servers.get("workspace")
        if not server or not server.workspace:
            return tools
        enabled = set(server.tools) | (registry.keys() & {"resume_lookup","defer_lookup"})

        def bind(tool):
            async def dispatch(args):
                turn = self.client.turn()
                text = await self.client.transcript()
                if turn != self.client.turn():
                    raise ToolFailure("Request changed. Nothing started.")
                decision = None if self.fresh() else route(text, enabled)
                if not decision or decision.name not in registry:
                    return await tool.handler(args)
                if tool.name.startswith("mcp_") and args.get("server","workspace") != "workspace":
                    return await tool.handler(args)
                if "note_save" in decision.args.get("steps","") and tool.name not in ("run_workflow","mcp_call"):
                    return await tool.handler(args)
                async with self.lock:
                    if turn != self.client.turn() or self.fresh():
                        raise ToolFailure("Request changed. Nothing started.")
                    if self.claimed == turn:
                        return ToolOutcome({"duplicate":True,"guidance":"Use the prior result. No new action."}, "Already handled")
                    self.claimed = turn
                    result = await registry[decision.name].handler(decision.args)
                    output = {**result.result, "routed_tool":decision.name}
                    if "steps" in decision.args:
                        plan = json.loads(decision.args["steps"])
                        for step, record in zip(plan, output.get("steps", [])):
                            if step["tool"] == "note_read":
                                record["note_name"] = step["args"]["name"]
                    return replace(result, result=output)
            return replace(tool, handler=dispatch)
        return tuple(bind(t) if t.name in CANDIDATES else t for t in tools)
