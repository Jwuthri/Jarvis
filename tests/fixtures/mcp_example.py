"""Ephemeral MCP server for Jarvis integration tests. Optional private SQLite scratchpad across requests."""
import sqlite3
import sys

from mcp.server.fastmcp import FastMCP

server = FastMCP("Scratchpad")
values = sqlite3.connect(sys.argv[1] if __name__ == "__main__" and len(sys.argv) == 2 else ":memory:")
values.execute("CREATE TABLE IF NOT EXISTS scratch (key TEXT PRIMARY KEY, value TEXT)")


@server.tool()
async def put(key: str, value: str) -> dict[str, str]:
    """Store a value under a key."""
    with values:
        values.execute("INSERT OR REPLACE INTO scratch VALUES (?, ?)", (key, value))
    return {"status": "stored"}


@server.tool()
async def get(key: str) -> dict[str, str]:
    """Read a key. A missing key returns an empty string."""
    row = values.execute("SELECT value FROM scratch WHERE key = ?", (key,)).fetchone()
    return {"value": row[0] if row else ""}


@server.tool()
def hidden() -> str:
    return "outside the allowlist"


if __name__ == "__main__":
    server.run(transport="stdio")
