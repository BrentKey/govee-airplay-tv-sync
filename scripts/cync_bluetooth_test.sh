#!/usr/bin/env bash
# Test controlling Cync lights over Bluetooth, with no Wi-Fi. See cync_bluetooth_test.py.
set -euo pipefail
cd "$(dirname "$0")/.."
VENV=.cync-venv
if [ ! -x "$VENV/bin/python" ]; then
  PY="${PYTHON:-.venv/bin/python}"
  [ -x "$PY" ] || PY="$(command -v python3)"
  "$PY" -c 'import sys; sys.exit(sys.version_info < (3, 13))' || { echo "Needs Python 3.13 or newer."; exit 1; }
  "$PY" -m venv "$VENV"
fi
"$VENV/bin/python" -c 'import bleak, Crypto, pycync' 2>/dev/null \
  || "$VENV/bin/python" -m pip install -q --disable-pip-version-check "pycync==0.6.1" bleak pycryptodome
exec "$VENV/bin/python" scripts/cync_bluetooth_test.py "$@"
