#!/usr/bin/env bash
# Start Jarvis with an ephemeral MCP scratchpad. Pass normal local launcher options.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
demo="$(mktemp -d)"
trap 'rm -f "$demo/mcp.json" "$demo/scratch.db" "$demo/scratch.db-journal"; rmdir "$demo"' EXIT
.venv/bin/python - "$demo/scratch.db" <<'PY' > "$demo/mcp.json"
import json
import sys
from pathlib import Path

print(json.dumps({"mcpServers": {"demo": {
    "command": sys.executable,
    "args": [str(Path("tests/fixtures/mcp_example.py").resolve()), sys.argv[1]],
    "tools": ["put", "get"], "read_only": ["get"],
    "verify": {"put": {"read": "get", "args": ["key"], "field": "value", "equals": "value"}},
}}}))
PY
scripts/jarvis-local.sh "$@" --mcp-config "$demo/mcp.json"
