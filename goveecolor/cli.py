"""Command-line tools: setup, tests and a terminal version of the app.

    python -m goveecolor discover     find your light (Bluetooth, or LAN if transport is "lan")
    python -m goveecolor test         check which color commands your light responds to
    python -m goveecolor sides        each side of the TV its own color, to check the layout
    python -m goveecolor map          sections in 4 repeating colors, to count them
    python -m goveecolor swatches     reference colors, to tune white_balance
    python -m goveecolor displays     list displays
    python -m goveecolor run          run in the terminal (mode from config: sync/color/effect)
    python -m goveecolor preview      sync without a light: colors printed in the terminal
    python -m goveecolor config       print the config file path
"""

import argparse
import asyncio
import os
import signal
import sys
import time

import numpy as np

from . import color as C
from .config import CONFIG_PATH, load_config, save_config
from .engine import BleOutput, Engine, LanOutput, NullOutput


def _swatch(rgb):
    r, g, b = (int(v) for v in rgb)
    return f"\x1b[48;2;{r};{g};{b}m  \x1b[0m"


def _wait_for_ctrl_c(msg="Ctrl-C when done."):
    print(msg)
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass


def _hsv(h):
    i = int(h * 6) % 6
    f = h * 6 - int(h * 6)
    q, t = int(255 * (1 - f)), int(255 * f)
    return [(255, t, 0), (q, 255, 0), (0, 255, t), (0, q, 255), (t, 0, 255), (255, 0, q)][i]


def _connect(cfg, mode=None):
    out = BleOutput(cfg, mode=mode, verbose=True) if cfg["transport"] == "ble" else LanOutput(cfg)
    out.start(wait=45)
    out.power(True)
    return out


def _n_out(cfg):
    return cfg["ble_segments"] if cfg["transport"] == "ble" else len(C.build_zones(cfg["layout"]))


# ------------------------------------------------------------------------- commands --------

def cmd_discover(cfg):
    if cfg["transport"] == "lan":
        from . import lan

        print("Scanning for Govee lights (LAN Control must be ON in the Govee Home app)...")
        devices = lan.discover(5)
        if not devices:
            print("Nothing answered. Turn on LAN Control in the Govee app, and allow Local Network "
                  "access for your terminal in System Settings > Privacy & Security.")
            return
        for d in devices:
            print(f"  {d.get('sku', '?'):8} {d['ip']:15} id={d.get('device', '?')}")
        cfg["device_ip"] = devices[0]["ip"]
    else:
        from . import ble

        print("Scanning Bluetooth for 10s (close the Govee app on your phone first)...")
        devices = asyncio.run(ble.scan(10))
        if not devices:
            print("No Govee light found. Close the Govee phone app, allow Bluetooth for your "
                  "terminal in System Settings > Privacy & Security, and stay within ~10m.")
            return
        for name, addr, rssi in devices:
            print(f"  {name:28} {addr}  signal {rssi} dBm")
        cfg["ble_name"] = devices[0][0] or devices[0][1]
    save_config(cfg)
    print(f"\nSaved to {CONFIG_PATH}")


def cmd_test(cfg):
    if cfg["transport"] == "lan":
        out = _connect(cfg)
        n = _n_out(cfg)
        print("Rainbow sweep for 6s (LAN per-segment protocol)...")
        t0 = time.monotonic()
        while time.monotonic() - t0 < 6:
            out.show([_hsv((k / n + (time.monotonic() - t0) * 0.3) % 1) for k in range(n)])
            time.sleep(1 / 30)
        out.stop()
        return

    from . import ble as gb

    out = _connect(cfg)
    lights, n = out.lights, cfg["ble_segments"]
    try:
        print("\nWatch the lights. Note which steps change the color:\n")
        for label, pkt in [
            ('1. RED    via mode "02"', gb.color_pkt((255, 0, 0), "02")),
            ('2. GREEN  via mode "0d"', gb.color_pkt((0, 255, 0), "0d")),
            ('3. BLUE   via mode "segments"', gb.color_pkt((0, 0, 255), "segments", (1 << n) - 1)),
        ]:
            print("  " + label)
            lights.send_raw(pkt)
            time.sleep(2.5)
        print('  4. Half ORANGE / half PURPLE via mode "segments"')
        half = (1 << (n // 2)) - 1
        lights.send_raw(gb.color_pkt((255, 90, 0), "segments", half))
        lights.send_raw(gb.color_pkt((140, 0, 255), "segments", ((1 << n) - 1) ^ half))
        time.sleep(3)
        print('  5. Moving rainbow via mode "segments" (8s)')
        t0, sent0 = time.monotonic(), lights.sent
        while time.monotonic() - t0 < 8:
            lights.set_target([_hsv((k / n + (time.monotonic() - t0) * 0.15) % 1) for k in range(n)])
            time.sleep(1 / 30)
        print(f"\nSent ~{(lights.sent - sent0) / 8:.0f} packets/s.\n"
              '  steps 3-5 worked  -> "ble_color_mode": "segments" (best; the default)\n'
              '  only step 1       -> "ble_color_mode": "02"   (whole strip one color)\n'
              '  only step 2       -> "ble_color_mode": "0d"\n'
              '  jerky / dropped   -> lower "ble_packets_per_sec" (try 20)')
    finally:
        out.stop()


SIDE_COLORS = {"left": ("RED", (255, 0, 0)), "top": ("GREEN", (0, 255, 0)),
               "right": ("BLUE", (0, 0, 255)), "bottom": ("MAGENTA", (255, 0, 255))}
MAP_COLORS = [("RED", (255, 0, 0)), ("GREEN", (0, 255, 0)), ("BLUE", (0, 0, 255)),
              ("MAGENTA", (255, 0, 255))]


def cmd_sides(cfg):
    zones = C.build_zones(cfg["layout"])
    out = _connect(cfg)
    out.show(np.array([SIDE_COLORS[side][1] for side, _, _ in zones], dtype=np.float32))
    print("Standing in FRONT of the TV you should see:\n")
    for side in ("left", "top", "right", "bottom"):
        if cfg["layout"].get(side):
            name, rgb = SIDE_COLORS[side]
            print(f"  {side:7} {_swatch(rgb)}  {name}")
    print('\nCorners blend a little. If left and right are swapped, set "clockwise": false.')
    _wait_for_ctrl_c()
    out.stop()


def cmd_map(cfg):
    n = _n_out(cfg)
    cols = [MAP_COLORS[k % 4] for k in range(n)]
    out = _connect(cfg, mode="segments")
    out.show(np.array([rgb for _, rgb in cols], dtype=np.float32))
    print(f"Holding {n} sections, starting where the strip begins:\n")
    for k, (name, rgb) in enumerate(cols):
        print(f"  {k + 1:2}  {_swatch(rgb)}  {name}")
    _wait_for_ctrl_c()
    out.stop()


SWATCHES = [("white", (255, 255, 255)), ("orange", (255, 128, 0)), ("yellow", (255, 220, 0)),
            ("skin tone", (225, 160, 120)), ("pink", (255, 105, 180)), ("teal", (0, 160, 160)),
            ("sky blue", (110, 180, 255)), ("purple", (140, 0, 255))]


def cmd_swatches(cfg):
    n = _n_out(cfg)
    out = _connect(cfg)
    print(f"white_balance is {cfg['white_balance']}. Each color shows for 4s (Ctrl-C to stop).\n")
    try:
        for name, rgb in SWATCHES:
            c = C.finish(C.grade_screen(np.array([rgb], dtype=np.float32), cfg), cfg)[0]
            print(f"  {name:10} {_swatch(rgb)}  screen {rgb} -> LEDs {tuple(int(v) for v in c)}")
            out.show(np.tile(c, (n, 1)))
            time.sleep(4)
    except KeyboardInterrupt:
        pass
    finally:
        out.stop()
    print('\nColors lean yellow/green -> lower G in "white_balance" (e.g. [1.0, 0.8, 1.0]).\n'
          "Whites look blue -> lower B. Everything too red -> lower R.")


def cmd_displays(cfg):
    from . import capture

    for did, w, h, main, name in capture.list_displays():
        print(f"  {did:10}  {w}x{h}  {name}{'  (main)' if main else ''}")


def cmd_run(cfg, preview=False):
    if preview:
        cfg = dict(cfg, mode="sync")
    engine = Engine(cfg, output=NullOutput() if preview else None, verbose=not preview)
    stop = {"flag": False}
    signal.signal(signal.SIGINT, lambda *a: stop.__setitem__("flag", True))
    signal.signal(signal.SIGTERM, lambda *a: stop.__setitem__("flag", True))
    engine.start()
    print(f"Mode: {cfg['mode']}. Ctrl-C to stop.")
    last = ""
    try:
        while not stop["flag"]:
            time.sleep(0.25)
            status = engine.status
            if preview and engine.last_colors is not None:
                cols = engine.last_colors[:: max(1, len(engine.last_colors) // 36)]
                sys.stdout.write("\r" + "".join(_swatch(c) for c in cols) + "  ")
                sys.stdout.flush()
            elif status != last:
                print(f"  {status}")
                last = status
    finally:
        engine.stop()
        print("\nStopped.")


COMMANDS = {
    "discover": cmd_discover, "test": cmd_test, "sides": cmd_sides, "map": cmd_map,
    "swatches": cmd_swatches, "displays": cmd_displays, "run": cmd_run,
    "preview": lambda cfg: cmd_run(cfg, preview=True),
    "config": lambda cfg: print(CONFIG_PATH),
}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="goveecolor", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", nargs="?", default="run", choices=sorted(COMMANDS))
    args = ap.parse_args(argv)
    cfg = load_config()
    if not os.path.exists(CONFIG_PATH):
        save_config(cfg)
    COMMANDS[args.command](cfg)


if __name__ == "__main__":
    main()
