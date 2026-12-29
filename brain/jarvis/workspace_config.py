"""Shared declarations for the real workspace and its isolated integration trials."""
import sys
from pathlib import Path

SERVICES = {"JARVIS_GOOGLE_TOKEN": ["gmail_search", "calendar_agenda", "drive_find"],
            "JARVIS_SLACK_TOKEN": ["slack_history"], "JARVIS_NOTION_TOKEN": ["notion_search"],
            "JARVIS_GITHUB_TOKEN": []}


def workspace_servers(env, *, script=Path(__file__).with_name("workspace_mcp.py"), notes=None):
    reads = ["github_repo", "note_read"]
    keys = [k for k in SERVICES if env.get(k)]
    for name in keys:
        reads.extend(SERVICES[name])
    docs = ["search_openai_docs", "list_openai_docs"]
    fields = {"github_repo": ["repo"], "slack_history": ["channel"], "note_read": ["name"]}
    return {
        "workspace": {"workspace": True, "command": sys.executable, "args": [str(script.resolve())] + ([str(notes)] if notes else []),
                      "env": keys, "tools": reads + ["note_save"], "read_only": reads,
                      "inputs": {**{name: fields.get(name, ["query"]) for name in reads}, "note_save": ["name", "text"]},
                      "outputs": {t: fields for t, fields in {
                          "note_read": ["text", "found"], "gmail_search": ["messages.0.from", "messages.0.subject"],
                          "calendar_agenda": ["events.0.location", "events.0.title"],
                          "drive_find": ["files.0.name"], "notion_search": ["pages.0.title"],
                          "slack_history": ["messages.0.text"], "github_repo": ["default_branch", "language"]
                      }.items() if t in reads},
                      "verify": {"note_save": {"read": "note_read", "args": ["name"], "field": "text", "equals": "text"}}},
        "docs": {"url": "https://developers.openai.com/mcp", "tools": docs, "read_only": docs,
                 "inputs": {"search_openai_docs": ["query"], "list_openai_docs": []}},
    }


def repository_arguments(arguments, transcript):
    """Prefer a single explicit spoken GitHub path. Never infer a missing owner."""
    import re
    args = dict(arguments)
    repo = args.get("repo")
    if isinstance(repo, str) and "/" not in repo and isinstance(args.get("owner"), str):
        repo = args.pop("owner") + "/" + repo
        args["repo"] = repo
    if not re.search(r"\bgithub\b", transcript, re.I):
        return args
    paths = re.findall(r"\b([\w-]+)(?:\s+slash\s+|\s*/\s*)([\w.-]+)", transcript, re.I | re.ASCII)
    paths = {f"{owner}/{name.rstrip('.')}".lower() for owner, name in paths if name.rstrip('.')}
    if len(paths) == 1:
        args = {"repo": paths.pop()}
    elif paths and isinstance(repo, str):
        same_owner = [p for p in paths if p.split("/")[0] == repo.lower().split("/")[0]]
        if len(same_owner) == 1:
            args = {"repo": same_owner[0]}
    return args


def explicit_note_read(transcript):
    """Return the literal name from a complete, single-note read instruction."""
    import re
    target = re.fullmatch(
        r"(?:please )?(?:look up|read|check|open) (?:the |my )?local ([\w-]+) note"
        r"(?: and tell me (?:the |my )?[\w-]+(?: [\w-]+)?)?[.?! ]*",
        transcript.strip(), re.I | re.ASCII)
    return target[1] if target else None


def note_read_arguments(args, transcript):
    """Distinguish 'the local X note' from a note explicitly named 'local X'."""
    import re
    name = args.get("name")
    if isinstance(name, str):
        # Prefer a literal, unambiguous read target over model abbreviations.
        target = explicit_note_read(transcript)
        bare = re.sub(r"^local[ _-]+", "", name, flags=re.I)
        if target and bare != name and len(bare) >= 3 and target.casefold().startswith(bare.casefold()):
            return {**args, "name": target}
        bare = re.sub(r"[ _-]+note$", "", bare, flags=re.I)
        if bare != name and re.search(r"\blocal\s+" + re.escape(bare) + r"\s+no(?:te|de)\b", transcript, re.I):
            return {**args, "name": bare}
    return args


def conflicting_destination(args, transcript):
    """Fail closed on disagreement with a clear, single note destination."""
    import re
    if re.search(r"\bnode\s+(?:called|named)\b", transcript, re.I):
        return True  # ambiguous transcription, ask for spelling instead of guessing
    matches = re.findall(
        r"\b(?:to|in|as|save|create|write|make|replace)\s+(?:(?:a|the|my|new|local)\s+)*"
        r"note\s+(?:called|named)\s+[\"“]?([\w -]{1,64}?)"
        r"(?=[\"”.,!?]|\s+(?:containing|saying|with|then|and|that says|only if|if found|using (?:one|a) workflow)\b|$)",
        transcript, re.I | re.ASCII)
    return len(matches) == 1 and matches[0].strip().lower() != str(args.get("name", "")).strip().lower()


def literal_draft(args, transcript):
    """Drop a model-added label only when the remaining text matches the dictated draft."""
    import re

    value = args.get("text")
    if not isinstance(value, str) or not value.lower().startswith("draft:"):
        return args
    request = re.fullmatch(
        r'(?:please )?save a draft in (?:the |my )?local note (?:called|named) ["“]?'
        r'([\w-]+)[,"]*[”]? saying ["“]?([^"”!?]{1,240}?)[.]?["”]?'
        r'(?: do not send (?:it|this)\.?["”]?)?',
        transcript.strip(), re.IGNORECASE)
    if not request or request[1].casefold() != str(args.get("name", "")).casefold():
        return args
    body = value[len("draft:"):].strip()
    if body and body.rstrip(".") == request[2]:
        return {**args, "text": body}
    return args
