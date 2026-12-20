#!/usr/bin/env bash
# Run the brain on this computer with the OpenAI live model; the browser runs here too.
# The brain binds 127.0.0.1 only and prints "Open http://localhost:PORT/#t=TOKEN": open that URL in Chrome.
# Ctrl-C stops it. Extra arguments go to "jarvis serve", for example --write-root ~/code/project.
# Credentials: the openai and anthropic packages find their own (for example OPENAI_API_KEY and
# ANTHROPIC_API_KEY in your shell); this script never reads, sets or prints them.
# Usage: scripts/jarvis-local.sh [PORT] [serve options...]   (PORT default 8791)
set -euo pipefail

usage="usage: $0 [PORT] [serve options...]  (PORT is 1-65535, default 8791; -h or --help prints this and the serve options)"
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
python="$root/.venv/bin/python"

setup="Create the virtual environment once (Python 3.12 or newer):
  cd \"$root\"
  python3 -m venv .venv
  .venv/bin/pip install -r requirements.txt"

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  echo "$usage"
  if [[ ! -x "$python" ]]; then
    echo
    echo "$setup"
    exit 0
  fi
  echo
  PYTHONPATH="$root/brain" exec "$python" -m jarvis serve --help
fi

if [[ ! -x "$python" ]]; then
  echo "$0: no virtual environment at $root/.venv." >&2
  echo "$setup" >&2
  exit 1
fi

port=8791
if [[ "${1:-}" =~ ^[0-9]+$ ]]; then
  port="$1"
  shift
fi
if (( port < 1 || port > 65535 )); then
  echo "$usage" >&2
  exit 2
fi

cd "$root"
PYTHONPATH="$root/brain" exec "$python" -m jarvis serve --backend openai --port "$port" "$@"
