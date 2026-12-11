"""Builds GoveeColor.app with py2app.

    pip install -r requirements.txt py2app
    python setup.py py2app          # -> dist/GoveeColor.app

(Or just run ./scripts/build_app.sh, which does the above in a fresh virtualenv.)
"""

from setuptools import setup

from goveecolor import __version__

APP = ["app.py"]
OPTIONS = {
    "argv_emulation": False,
    "iconfile": "assets/GoveeColor.icns",
    "packages": ["goveecolor", "rumps", "bleak", "numpy", "Crypto"],
    "includes": ["objc", "Foundation", "AppKit", "Quartz", "CoreMedia", "ScreenCaptureKit",
                 "CoreBluetooth", "libdispatch", "dispatch"],
    "plist": {
        "CFBundleName": "GoveeColor",
        "CFBundleDisplayName": "GoveeColor",
        "CFBundleIdentifier": "io.github.goveecolor",
        "CFBundleShortVersionString": __version__,
        "CFBundleVersion": __version__,
        "LSUIElement": True,  # menu bar only: no Dock icon
        "LSMinimumSystemVersion": "13.0",
        "NSBluetoothAlwaysUsageDescription":
            "GoveeColor controls your Govee and Cync lights over Bluetooth.",
        "NSScreenCaptureUsageDescription":
            "GoveeColor reads the colors at the edges of your TV display to match your lights.",
        "NSLocalNetworkUsageDescription":
            "GoveeColor can control Govee lights that support LAN Control on your network.",
        "NSHumanReadableCopyright": "MIT License",
    },
}

setup(
    name="GoveeColor",
    version=__version__,
    app=APP,
    options={"py2app": OPTIONS},
)
