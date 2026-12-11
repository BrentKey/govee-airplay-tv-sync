#!/usr/bin/env bash
# Can this Mac control your Cync lights, and how fast? See cync_test.py.
# Uses its own environment (.cync-venv), separate from the app.
set -euo pipefail
cd "$(dirname "$0")/.."
VENV=.cync-venv
if [ ! -x "$VENV/bin/python" ]; then
  PY="${PYTHON:-.venv/bin/python}"
  [ -x "$PY" ] || PY="$(command -v python3)"
  "$PY" -c 'import sys; sys.exit(sys.version_info < (3, 13))' || { echo "Needs Python 3.13 or newer."; exit 1; }
  "$PY" -m venv "$VENV"
fi
"$VENV/bin/python" -c 'from importlib.metadata import version; assert version("pycync") == "0.6.1"' 2>/dev/null \
  || "$VENV/bin/python" -m pip install -q --disable-pip-version-check "pycync==0.6.1"
exec "$VENV/bin/python" scripts/cync_test.py
