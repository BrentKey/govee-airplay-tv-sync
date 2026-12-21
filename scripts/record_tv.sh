#!/usr/bin/env bash
# Record the TV picture for diagnosing the TV lights. See record_tv.py.
set -euo pipefail
cd "$(dirname "$0")/.."
exec .venv/bin/python scripts/record_tv.py "$@"
