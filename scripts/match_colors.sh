#!/usr/bin/env bash
# Match the Cync lamp's colors to the Govee lights by eye. See match_colors.py.
set -euo pipefail
cd "$(dirname "$0")/.."
[ -x .venv/bin/python ] || { echo "Set up GoveeColor first (see README.md)."; exit 1; }
exec .venv/bin/python scripts/match_colors.py "$@"
