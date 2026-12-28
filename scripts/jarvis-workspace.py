"""Launch Jarvis with the workspace MCP servers. Pass through local launcher flags."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "brain"))
from jarvis.workspace_config import workspace_servers


def main():
    servers = workspace_servers(os.environ)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "workspace.json"
        path.write_text(json.dumps({"mcpServers": servers}))
        print("Configured MCP reads:", ", ".join(t for s in servers.values() for t in s["read_only"]), flush=True)
        return subprocess.call([str(ROOT / "scripts/jarvis-local.sh"), *sys.argv[1:], "--mcp-config", str(path)])


if __name__ == "__main__":
    sys.exit(main())
