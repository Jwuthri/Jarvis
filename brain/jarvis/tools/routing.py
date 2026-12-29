"""Conservative English workspace grammar. Unknown requests retain normal tool dispatch."""
import asyncio
import json
import re
from dataclasses import dataclass, replace

from jarvis.tools.registry import ToolFailure, ToolOutcome
from jarvis.workspace_config import explicit_note_read

SOURCES = {"gmail": "gmail_search", "calendar": "calendar_agenda", "drive": "drive_find",
           "notion": "notion_search"}
CANDIDATES = {"mcp_call", "mcp_discover", "run_workflow", "defer_lookup", "resume_lookup",
              "lookup_status", "notify_user"}


def _normalize_deferral(text):
    # ASR sometimes supplies the past tense. Require a complete request and explicit timing.
    if re.fullmatch(r"(?:please )?deferred (?:a |the )?lookup of (?:my |the )?local [\w-]+ note for later[.! ]*",
                    text, re.I):
        return re.sub(r"\bdeferred\b", "defer", text, count=1, flags=re.I)
    return text


def mode(text):
    text = _normalize_deferral(text)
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
    suffix = r"(?:[., ]+(?:using|use) (?:a |one |the )workflow)?[.! ]*"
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
    text = _normalize_deferral(text)
    intent = mode(text)
    words = text.casefold()
    if re.search(r"\b(?:don.t|do not|never|except|exclude|cancel|stop|ignore|instead|or|without|delete|not|no)\b", words):
        return None
    if "mission_board" in enabled and "note_read" in enabled:
        mission = re.fullmatch(
            r"(?:please )?start (?:a |the )?persistent (?:research )?mission (?:called|named) ([\w-]+)[.,: ]+"
            r"read ((?:(?:my |the )?(?:local )?[\w-]+ note(?:,? (?:and then |then |and ))?)+)[.! ]*",
            text.strip(), re.I)
        if mission:
            names = re.findall(r"([\w-]+) note\b", mission[2], re.I)
            if 1 <= len(names) <= 8 and len(set(names)) == len(names):
                steps = [{"tool": "note_read", "value": name} for name in names]
                return Route("mission_board", {"operation": "start", "title": mission[1], "steps": json.dumps(steps)})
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


def workspace_action(text, servers):
    """Compile explicit note mutations for the existing approval and readback path."""
    server = servers.get("workspace")
    if not server or not server.workspace or "note_save" not in server.verify:
        return None
    if server.verify["note_save"].get("read") != "note_read" or "note_read" not in server.read_only:
        return None
    replace_note = re.fullmatch(
        r"(?:please )?replace (?:the |my )?local ([\w-]+) note with (?:just )?the word ([\w-]+)[.! ]*",
        text.strip(), re.I | re.ASCII)
    if replace_note:
        return "mcp_call", {"server": "workspace", "tool": "note_save",
                            "arguments": json.dumps({"name": replace_note[1], "text": replace_note[2]})}
    if "workflow" in text.casefold():
        # Reuse the same full-sentence grammar as post-proposal routing.
        steps = explicit_transfer(text.strip().casefold())
        if steps and steps[0]["tool"] in server.read_only:
            decision = route(text.strip(), set(server.tools))
            if decision and decision.name == "run_workflow" and json.loads(decision.args["steps"]) == steps:
                return decision.name, decision.args
    return None


def direct_read(text, servers):
    """Propose only unambiguous spoken reads. Normal tool approval and verification still apply."""
    match = re.fullmatch(
        r"(?:please )?use (?:the )?([\w-]+) m\s*c\s*p server to (?:read|get)(?: back)? "
        r"(?:the )?(?:key ([\w-]+)|([\w-]+) key)"
        r"(?:[.,: ]+(?:tell me (?:if it is empty|the value)|what value was stored))?[.!? ]*",
        text.strip(), re.I)
    if match:
        candidates = [s for s in servers.values() if s.name.casefold() == match[1].casefold()]
        if len(candidates) != 1:
            return None
        server = candidates[0]
        readers = {rule["read"] for rule in server.verify.values()
                   if rule["args"] == ["key"] and rule["read"] in server.read_only}
        if len(readers) == 1:
            return "mcp_call", {"server": server.name, "tool": readers.pop(),
                                "arguments": json.dumps({"key": match[2] or match[3]})}
        return None
    workspace = servers.get("workspace")
    if not workspace or not workspace.workspace:
        return None
    # These are candidate plans only. Dispatch still requires the advertised tool and
    # applies normal turn, permission and verification checks.
    if mode(text) == "defer":
        bookmark = route(text, set(workspace.read_only) | {"defer_lookup"})
        if bookmark and bookmark.name == "defer_lookup":
            return bookmark.name, bookmark.args
    recall = re.fullmatch(
        r"(?:please )?(?:search (?:my )?(?:saved )?memor(?:y|ies) for (?:my )?([\w-]+(?: [\w-]+){0,5})|"
        r"what(?: is|'s) my ([\w-]+(?: [\w-]+){0,5}) from memory)[.?! ]*", text.strip(), re.I)
    if recall and not re.search(r"\b(and|or|except|not|never|then|without)\b", text, re.I):
        return "recall_memory", {"query": recall[1] or recall[2]}
    # An explicit sender + room request needs both read-only sources. ASR may
    # collapse "and" to "in" between the sources or their requested fields.
    if re.fullmatch(
        r"(?:please )?(?:use|run) (?:a |one |the )?workflow to (?:check|search) [\w-]+ in gmail "
        r"(?:and|in) (?:my |the )?calendar[.,: ]+(?:tell|give) me (?:the )?sender "
        r"(?:and|in) (?:the )?room[.!? ]*", text.strip(), re.I):
        decision = route(text, set(workspace.read_only))
        if decision and decision.name == "run_workflow":
            return decision.name, decision.args
    calendar = re.fullmatch(
        r"(?:please )?(?:check|search) (?:my |the )?(?:google )?calendar for ([\w-]+)"
        r"[., ]+(?:which|what) (?:room|location) is (?:it|that) in[.?! ]*",
        text.strip(), re.I)
    if calendar and "calendar_agenda" in workspace.read_only:
        return "mcp_call", {"server": "workspace", "tool": "calendar_agenda",
                            "arguments": json.dumps({"query": calendar[1]})}
    if re.fullmatch(
        r"(?:please )?in (?:a|one) workflow,? search [\w-]+ on (?:google )?drive and calendar"
        r"[., ]+(?:give|tell)(?: me)? (?:the )?(?:file )?title and (?:the )?room[.! ]*",
        text.strip(), re.I):
        decision = route(text, set(workspace.read_only))
        if decision and decision.name == "run_workflow":
            return decision.name, decision.args
    note = explicit_note_read(text)
    literal = re.fullmatch(
        r"(?:please )?(?:read (?:my |the )?local note (?:called|named) ([\w-]+)|"
        r"what(?: is|['’]s) in (?:my |the )?local ([\w-]+)[.?]? note)[.?! ]*",
        text.strip(), re.I | re.ASCII)
    if literal:
        note = (literal[1] or literal[2]).lower()
    if note and "note_read" in workspace.read_only:
        return "mcp_call", {"server": "workspace", "tool": "note_read", "arguments": json.dumps({"name": note})}
    if re.fullmatch(
        r"(?:please )?(?:run|use) (?:a |one |the )?workflow to read (?:my |the )?(?:local )?"
        r"[\w-]+ and [\w-]+ notes(?:[., ]+(?:and )?(?:tell|give) me (?:both|the) values)?[.! ]*",
        text.strip(), re.I,
    ):
        decision = route(text, set(workspace.read_only))
        if decision and decision.name == "run_workflow":
            steps = json.loads(decision.args["steps"])
            if len(steps) == 2 and all(step["tool"] == "note_read" for step in steps):
                return decision.name, decision.args
    # Match the entire request before using the more permissive post-proposal router.
    if re.fullmatch(
        r"(?:please )?(?:in the background[,]? (?:read (?:my |the )?(?:local )?"
        r"(?:note (?:called|named) [\w-]+|[\w-]+ note)|check (?:the )?(?:calendar|gmail|drive|notion) for [\w-]+)"
        r"|(?:run|launch|start) a background (?:(?:gmail|drive|calendar|notion) search|search on "
        r"(?:gmail|drive|calendar|notion)) for [\w-]+)"
        r"(?:[., ]+(?:and )?(?:notify me(?: when done)?|let me know))?[.! ]*", text.strip(), re.I):
        decision = route(text, set(workspace.read_only))
        if decision and decision.name == "mcp_call":
            return decision.name, decision.args
    return None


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
        enabled = set(server.tools) | (registry.keys() & {"resume_lookup","defer_lookup","mission_board"})

        def bind(tool):
            async def dispatch(args):
                turn = self.client.turn()
                text = await self.client.transcript()
                if turn != self.client.turn():
                    raise ToolFailure("Request changed. Nothing started.")
                decision = None if self.fresh() else route(text, enabled)
                if tool.name == "mission_board" and (not decision or decision.name != tool.name
                                                      or args.get("operation") != "start" or "budget" in args):
                    return await tool.handler(args)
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
                    if decision.name == "run_workflow":
                        plan = json.loads(decision.args["steps"])
                        for step, record in zip(plan, output.get("steps", [])):
                            if step["tool"] == "note_read":
                                record["note_name"] = step["args"]["name"]
                    return replace(result, result=output)
            return replace(tool, handler=dispatch)
        return tuple(bind(t) if t.name in CANDIDATES or t.name == "mission_board" else t for t in tools)
