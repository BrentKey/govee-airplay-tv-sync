#!/usr/bin/env bash
# Play a recording from record_tv.sh through the TV lights. See replay_tv.py.
set -euo pipefail
cd "$(dirname "$0")/.."
if pgrep -x GoveeColor >/dev/null; then echo "Quit GoveeColor first: it's using the lights."; exit 1; fi
exec .venv/bin/python scripts/replay_tv.py "$@"
