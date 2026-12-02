#!/usr/bin/env bash
# Build dist/GoveeColor.app in a clean virtualenv.
#   ./scripts/build_app.sh            build
#   ./scripts/build_app.sh --install  build and copy to /Applications
set -euo pipefail
cd "$(dirname "$0")/.."

PYTHON="${PYTHON:-python3}"
BUILD_VENV=".build-venv"

if [ ! -x "$BUILD_VENV/bin/python" ]; then
  "$PYTHON" -m venv "$BUILD_VENV"
fi
"$BUILD_VENV/bin/pip" install -q --upgrade pip
"$BUILD_VENV/bin/pip" install -q -r requirements.txt py2app

rm -rf build dist
echo "Building GoveeColor.app (log: build/py2app.log)..."
mkdir -p build
if ! "$BUILD_VENV/bin/python" setup.py py2app > build/py2app.log 2>&1; then
  tail -40 build/py2app.log
  echo "Build failed. Full log: build/py2app.log"
  exit 1
fi

# Sign with the local certificate (see scripts/create_signing_cert.sh) so macOS keeps the
# Bluetooth / Screen Recording permissions across rebuilds. Falls back to ad-hoc signing,
# which works but makes every rebuild ask for permissions again.
IDENTITY="${SIGNING_IDENTITY:-GoveeColor Local Signing}"
if security find-certificate -c "$IDENTITY" >/dev/null 2>&1; then
  codesign --force --deep --sign "$IDENTITY" dist/GoveeColor.app
  echo "Signed with \"$IDENTITY\""
else
  codesign --force --deep --sign - dist/GoveeColor.app
  echo "Signed ad-hoc. Run ./scripts/create_signing_cert.sh once so rebuilds keep permissions."
fi

echo
echo "Built dist/GoveeColor.app"
if [ "${1:-}" = "--install" ]; then
  rm -rf /Applications/GoveeColor.app
  cp -R dist/GoveeColor.app /Applications/
  echo "Installed to /Applications/GoveeColor.app"
fi
