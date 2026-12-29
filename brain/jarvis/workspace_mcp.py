"""Jarvis workspace MCP server. Only fixed read endpoints and scoped text notes."""
import asyncio
import os
import re
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP

server = FastMCP("Jarvis workspace")
NOTES = Path.home() / ".jarvis" / "notes"
GOOGLE = "JARVIS_GOOGLE_TOKEN"


async def request(url: str, token: str, *, params=None, body=None, headers=None, public=False):
    secret = os.environ.get(token)
    if not secret and not public:
        raise ValueError(f"Configure {token} for this connector.")
    auth = {"Authorization": f"Bearer {secret}"} if secret else {}
    try:
        async with httpx.AsyncClient(timeout=6, follow_redirects=False) as client:
            for attempt in range(2):
                response = await client.request("POST" if body is not None else "GET", url,
                                                params=params, json=body, headers={**auth, **(headers or {})})
                # GitHub redirects renamed repositories to a numeric repository endpoint.
                # A bearer token must never follow an arbitrary Location.
                location = response.headers.get("location", "")
                if (response.status_code == 301 and url.startswith("https://api.github.com/repos/")
                        and re.fullmatch(r"https://api\.github\.com/repositories/[0-9]+", location)):
                    response = await client.get(location, headers=auth)
                if response.status_code not in (502, 503, 504) or attempt:
                    break
                await asyncio.sleep(.2)
            response.raise_for_status()
            data = response.json()
    except httpx.HTTPStatusError as exc:
        raise ValueError(f"Service returned HTTP {exc.response.status_code}. Check permissions and request.") from None
    except (httpx.HTTPError, ValueError):
        raise ValueError("Unable to read the service response.") from None
    if not isinstance(data, dict) or data.get("ok") is False:
        raise ValueError("Service refused the lookup.")
    return data


@server.tool()
async def github_repo(repo: str) -> dict[str, Any]:
    """Read GitHub repository metadata. repo is owner/name."""
    if not re.fullmatch(r"[\w-]+/[\w.-]+", repo, re.ASCII) or repo.split("/")[1] in {".", ".."}:
        raise ValueError("Use owner/name.")
    data = await request("https://api.github.com/repos/" + repo, "JARVIS_GITHUB_TOKEN", public=True)
    return {k: data.get(k) for k in ("full_name", "default_branch", "language", "description", "html_url")}


@server.tool()
async def gmail_search(query: str) -> dict[str, Any]:
    """Read the latest three Gmail subjects, senders and snippets matching query."""
    url = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
    hits = await request(url, GOOGLE, params={"q": query, "maxResults": 3})

    async def read(item):
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", item["id"]):
            raise ValueError("Invalid message reference.")
        msg = await request(url + "/" + item["id"], GOOGLE, params={"format": "metadata",
                             "metadataHeaders": ["Subject", "From"]})
        fields = {h["name"].lower(): h["value"][:180] for h in msg["payload"]["headers"]
                  if h["name"].lower() in ("from", "subject")}
        return {**fields, "snippet": msg.get("snippet", "")[:380]}

    return {"messages": list(await asyncio.gather(*(read(m) for m in hits.get("messages", [])[:3])))}


@server.tool()
async def calendar_agenda(query: str = "") -> dict[str, Any]:
    """List up to six upcoming events on the primary Google calendar, optionally matching query."""
    from datetime import datetime, timezone
    data = await request("https://www.googleapis.com/calendar/v3/calendars/primary/events", GOOGLE,
                         params={"timeMin": datetime.now(timezone.utc).isoformat(), "q": query,
                                 "singleEvents": "true", "orderBy": "startTime", "maxResults": 6})
    return {"events": [{"title": e.get("summary", "")[:160], "start": e["start"].get("dateTime") or e["start"].get("date"),
                        "end": e.get("end", {}).get("dateTime") or e.get("end", {}).get("date"),
                        "location": e.get("location", "")[:160]} for e in data.get("items", [])[:6]]}


@server.tool()
async def drive_find(query: str) -> dict[str, Any]:
    """Find up to five Google Drive files by name."""
    literal = query.replace("\\", "\\\\").replace("'", "\\'")
    data = await request("https://www.googleapis.com/drive/v3/files", GOOGLE,
                         params={"q": f"name contains '{literal}' and trashed = false", "pageSize": 5,
                                 "fields": "files(name,modifiedTime,webViewLink)"})
    return {"files": data.get("files", [])[:5]}


@server.tool()
async def slack_history(channel: str) -> dict[str, Any]:
    """Read the five latest Slack messages by channel ID."""
    if not re.fullmatch("[CGD][A-Z0-9]{5,}", channel):
        raise ValueError("Supply the Slack channel ID.")
    data = await request("https://slack.com/api/conversations.history", "JARVIS_SLACK_TOKEN",
                         params={"channel": channel, "limit": 5})
    return {"messages": [{"text": m.get("text", "")[:480]} for m in data["messages"][:5]]}


@server.tool()
async def notion_search(query: str) -> dict[str, Any]:
    """Search accessible Notion page titles."""
    data = await request("https://api.notion.com/v1/search", "JARVIS_NOTION_TOKEN",
                         headers={"Notion-Version": "2025-09-03"},
                         body={"query": query, "filter": {"property": "object", "value": "page"}, "page_size": 5})
    pages = []
    for page in data["results"][:5]:
        prop = next((v for v in page.get("properties", {}).values() if v.get("type") == "title"), {})
        pages.append({"title": "".join(t["plain_text"] for t in prop.get("title", []))[:180], "url": page["url"]})
    return {"pages": pages}


def path_for(name: str) -> Path:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9 _-]{0,63}", name):
        raise ValueError("Use a short note name without an extension or path.")
    NOTES.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = NOTES.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError("Use a private notes directory.")
    return NOTES / (name.lower() + ".txt")


@server.tool()
def note_read(name: str) -> dict[str, Any]:
    """Read text from one Jarvis note or local draft by name, without extension."""
    try:
        fd = os.open(path_for(name), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {"found": False}
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
            raise ValueError("Not a private regular note.")
        raw = f.read(3001)
        if len(raw) > 3000:
            raise ValueError("Note too large.")
    return {"found": True, "text": raw.decode()}


@server.tool()
def note_save(name: str, text: str) -> dict[str, Any]:
    """Create or replace a local Jarvis note or draft. Never sends a message."""
    path = path_for(name)
    if len(text.encode()) > 3000 or not text.strip() or path.is_symlink():
        raise ValueError("Invalid text or destination.")
    with tempfile.NamedTemporaryFile(dir=NOTES, delete=False) as f:
        f.write(text.encode())
    try:
        os.replace(f.name, path)
    finally:
        Path(f.name).unlink(missing_ok=True)
    return {"saved": name}


if __name__ == "__main__":
    if len(sys.argv) == 2:
        NOTES = Path(sys.argv[1])
    server.run(transport="stdio")
