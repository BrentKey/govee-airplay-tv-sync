"""Match the Cync lamp's colors to the Govee lights by eye.

Shows one color at a time on both. You adjust the lamp with the arrow keys until it looks like
the Govee lights, and the corrections are saved to color_match.json in GoveeColor's support
folder. The app doesn't use that file yet: it's data for working out a color correction.

Run in the Terminal app, with GoveeColor quit:  ./scripts/match_colors.sh
  --list       show what's been saved       --start-over   redo every color
  --tv-check   look into the TV lights showing one color as several
"""

import asyncio
import colorsys
import json
import os
import subprocess
import sys
import termios
import time
import tty

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import numpy as np  # noqa: E402

from goveecolor import color as C  # noqa: E402
from goveecolor.cli import _n_out  # noqa: E402
from goveecolor.config import SUPPORT_DIR, load_config  # noqa: E402
from goveecolor.cync import BRIGHTNESS, COLOR, POWER, CyncError, Mesh, load_home  # noqa: E402
from goveecolor.engine import make_output  # noqa: E402
from goveecolor.room import WHITE_LEVEL, WHITE_TEMP  # noqa: E402

RESULTS = os.path.join(SUPPORT_DIR, "color_match.json")

# (name, hue in degrees, saturation, brightness), most useful first, so stopping early is fine.
# These are the values sent to the LEDs, not screen colors: LED green is strong, so what a screen
# calls orange (30) looks yellow, and real orange is nearer 15.
COLORS = [
    ("Red", 0, 1, 1), ("Orange", 15, 1, 1), ("Golden yellow", 30, 1, 1), ("Yellow-green", 60, 1, 1),
    ("Green", 120, 1, 1), ("Cyan", 180, 1, 1), ("Blue", 240, 1, 1), ("Purple", 270, 1, 1),
    ("Magenta", 300, 1, 1), ("Red-orange", 8, 1, 1), ("Rose red", 350, 1, 1),
    ("Pinkish red", 340, 1, 1), ("Yellow", 45, 1, 1), ("Sky blue", 210, 1, 1), ("Lime", 90, 1, 1),
    ("Teal green", 150, 1, 1), ("White", 0, 0, 1), ("Pale red", 0, .5, 1),
    ("Pale orange", 20, .5, 1), ("Pale green", 120, .5, 1), ("Pale blue", 220, .5, 1),
    ("Pale purple", 285, .5, 1), ("Dark red", 0, 1, .35), ("Dark orange", 15, 1, .35),
    ("Dark green", 120, 1, .35), ("Dark blue", 240, 1, .35), ("Dark purple", 285, 1, .35),
]
# The first version of this script named some colors by how a screen would show them.
OLD_NAMES = {"Orange": "Golden yellow", "Yellow": "Yellow-green", "Red-orange": "Orange",
             "Amber": "Yellow", "Soft red": "Pale red", "Soft green": "Pale green",
             "Soft blue": "Pale blue", "Soft purple": "Pale purple"}
DROPPED = ("Soft orange", "Soft yellow", "Dark orange")

KEYS_HELP = """
  Adjust the LAMP until it looks like the Govee lights:

    left / right   shift the color (through red > yellow > green > blue > purple)
    up / down      deeper / paler
    + / -          brighter / dimmer
    space          switch between your version and the original, to compare

  Then:
    Return   they match         c   that's as close as it gets
    s        skip this color    b   go back one
    m        the TV lights aren't one even color (press again to undo)
    n        add a note         r   start this color again       q   save and quit

  Matching the shade matters most; brightness only needs to be roughly right.
  Compare the glow on the walls rather than the bulbs. A dark TV and a dim room help.
"""


# ------------------------------------------------------------------------------ results ----

def load_results():
    try:
        with open(RESULTS) as f:
            saved = json.load(f)
    except FileNotFoundError:
        return {}
    if saved and "names" not in saved:
        saved = {OLD_NAMES.get(k, k): v for k, v in saved.items() if k not in DROPPED}
    saved.pop("names", None)
    return saved


def save_results(results):
    os.makedirs(SUPPORT_DIR, exist_ok=True)
    with open(RESULTS + ".tmp", "w") as f:
        json.dump({"names": 2, **results}, f, indent=1)
    os.replace(RESULTS + ".tmp", RESULTS)


def rgb_of(h, s, v=1.0):
    return [round(255 * c) for c in colorsys.hsv_to_rgb(h / 360 % 1, s, v)]


def describe(lamp, start):
    turn = (lamp[0] - start[0] + 180) % 360 - 180
    parts = [f"color {turn:+.0f}" if turn else "", f"depth {100 * (lamp[1] - start[1]):+.0f}"
             if abs(lamp[1] - start[1]) > .001 else "",
             f"brightness {100 * (lamp[2] - start[2]):+.0f}" if abs(lamp[2] - start[2]) > .001 else ""]
    return ", ".join(p for p in parts if p) or "no change"


def show_list(results):
    for name, *_ in COLORS:
        r = results.get(name)
        if r:
            note = "  (TV lights uneven)" if r.get("uneven") else ""
            note += f'  "{r["note"]}"' if r["note"] else ""
            print(f"  {name:13} {r['verdict']:8} {describe(r['lamp'], r['start'])}{note}")
    missing = [c[0] for c in COLORS if c[0] not in results]
    print(f"\n{len(COLORS) - len(missing)} of {len(COLORS)} done."
          + (f" Left: {', '.join(missing)}." if missing else ""))


# -------------------------------------------------------------------------------- lights ----

class Lamp:
    """Keeps the bulbs at `want` = (rgb, percent), resending since the mesh drops commands."""

    def __init__(self, home, known):
        self.lights, self.mesh = home["lights"], Mesh(home, known)
        self.want, self.problem = None, ""

    async def connect(self):
        await self.mesh.connect()
        if not self.mesh.addr:
            raise CyncError("The lamp needs its setup finished: open GoveeColor, choose a lamp color, "
                            "then Room Settings > Finish Lamp Setup")
        for light in self.lights:
            await self.mesh.send(light["id"], POWER, [1, 0, 0])

    async def run(self):
        sent, repeat_at = None, []
        while True:
            try:
                if not self.mesh.connected:
                    self.problem = "Lamp disconnected, reconnecting..."
                    await self.mesh.close()
                    await self.connect()
                    sent = None
                self.problem = ""
                want, now = self.want, time.monotonic()
                due = bool(repeat_at) and now >= repeat_at[0]
                if want and (want != sent or due):
                    repeat_at = [now + .6, now + 2] if want != sent else repeat_at[1:]
                    sent = want
                    rgb, pct = want
                    for light in self.lights:
                        await self.mesh.send(light["id"], COLOR, [4, *rgb])
                    for light in self.lights:
                        await self.mesh.send(light["id"], BRIGHTNESS, [pct])
                await asyncio.sleep(.05)
            except Exception as e:  # out of range, Bluetooth hiccup...: keep trying
                self.problem = f"Lamp: {str(e)[:60] or type(e).__name__}"
                await self.mesh.close()
                await asyncio.sleep(2)

    async def finish(self):
        try:
            for _ in range(2):
                for light in self.lights:
                    await self.mesh.send(light["id"], COLOR, [5, WHITE_TEMP])
                    await self.mesh.send(light["id"], BRIGHTNESS, [WHITE_LEVEL])
        except Exception:
            pass
        await self.mesh.close()


# ------------------------------------------------------------------------------ keyboard ----

ARROWS = {b"\x1b[A": "up", b"\x1b[B": "down", b"\x1b[C": "right", b"\x1b[D": "left",
          b"\x1bOA": "up", b"\x1bOB": "down", b"\x1bOC": "right", b"\x1bOD": "left"}


class Keyboard:
    """Single key presses, read without holding up the lights."""

    def __init__(self):
        self.fd = sys.stdin.fileno()
        self.keys = asyncio.Queue()
        self.saved = termios.tcgetattr(self.fd)

    def __enter__(self):
        tty.setcbreak(self.fd)
        asyncio.get_running_loop().add_reader(self.fd, self._read)
        return self

    def __exit__(self, *_):
        asyncio.get_running_loop().remove_reader(self.fd)
        termios.tcsetattr(self.fd, termios.TCSADRAIN, self.saved)

    def _read(self):
        data = os.read(self.fd, 64)
        if not data:
            self.keys.put_nowait("q")
        while data:
            if data[:3] in ARROWS:
                key, data = ARROWS[data[:3]], data[3:]
            else:
                key, data = data[:1].decode("latin-1"), data[1:]
            self.keys.put_nowait("\n" if key == "\r" else key)

    async def line(self, prompt):
        """Type a line of text."""
        text = ""
        while True:
            status(prompt + text)
            key = await self.keys.get()
            if key == "\n":
                print()
                return text.strip()
            if key in ("\x7f", "\b"):
                text = text[:-1]
            elif len(key) == 1 and " " <= key <= "~":
                text += key


# ------------------------------------------------------------------------------ matching ----

def status(text):
    print(f"\r\x1b[K{text}", end="", flush=True)


async def match(color, saved, lamp, govee, keyboard, cfg, done, gain):
    """One color. Returns (what to do next, the result or None)."""
    name, h, s, v = color
    target = np.array([rgb_of(h, s, v)], dtype=np.float32)
    shown = C.finish(target, cfg)
    govee.show(np.tile(shown, (_n_out(cfg), 1)))
    # What the app sends the lamp now for this color, which is what needs correcting.
    peak = float(shown.max()) / 255
    sh, ss, _ = colorsys.rgb_to_hsv(*(float(c) / 255 for c in shown[0]))
    start = [sh * 360, ss, min(1.0, float(cfg["brightness"]) * v)]
    lamp_now = list(saved["lamp"]) if saved else [start[0], start[1], max(.01, min(1, start[2] * gain))]
    note, original, hint = saved["note"] if saved else "", False, ""
    uneven = bool(saved and saved.get("uneven"))

    while True:
        hh, ss, level = start if original else lamp_now
        lamp.want = (rgb_of(hh, ss), max(1, min(100, round(level * 100))))
        text = f"  {name} ({done} of {len(COLORS)} done): "
        text += "ORIGINAL (space to go back)" if original else describe(lamp_now, start)
        text += "   (TV lights uneven)" if uneven else ""
        text += f"   {hint}" if hint else ""
        problem = lamp.problem or ("" if govee.connected else f"Govee: {govee.status}")
        status(text + (f"   [{problem}]" if problem else ""))
        try:
            key = (await asyncio.wait_for(keyboard.keys.get(), 1)).lower()
        except TimeoutError:
            govee.show(np.tile(shown, (_n_out(cfg), 1)))
            continue
        hint = ""
        if key == " ":
            original = not original
            continue
        if key in ("left", "right", "up", "down", "+", "=", "-", "_"):
            original = False
        if key in ("left", "right"):
            if lamp_now[1] < .02:
                hint = "No color to shift yet: press up first"
            else:
                lamp_now[0] = (lamp_now[0] + (3 if key == "right" else -3)) % 360
        elif key in ("up", "down"):
            if key == "up" and lamp_now[1] >= 1:
                hint = "Already as deep as the lamp goes"
            elif key == "down" and lamp_now[1] <= 0:
                hint = "Already white, as pale as it goes"
            lamp_now[1] = min(1.0, max(0.0, lamp_now[1] + (.04 if key == "up" else -.04)))
        elif key in ("+", "=", "-", "_"):
            lamp_now[2] = min(1.0, max(.01, lamp_now[2] * (1.15 if key in "+=" else 1 / 1.15)))
        elif key == "r":
            lamp_now, original = list(start), False
        elif key == "m":
            uneven = not uneven
        elif key == "n":
            print()
            note = await keyboard.line("  Note: ")
        elif key in ("\n", "c"):
            verdict = "match" if key == "\n" else "closest"
            status(f"  {name}: {verdict}, {describe(lamp_now, start)}")
            print()
            return "next", {"verdict": verdict, "note": note, "uneven": uneven, "start": start, "lamp": lamp_now,
                            "govee_rgb": [int(round(float(x))) for x in shown[0]],
                            "lamp_rgb": rgb_of(*lamp_now[:2]), "peak": round(peak, 3)}
        elif key in ("s", "b", "q"):
            print()
            return {"s": "next", "b": "back", "q": "quit"}[key], None


VIEWS = [(name, rgb, level) for name, rgb in (("orange", (255, 64, 0)), ("pale red", (255, 128, 128)))
         for level in (1.0, .5)]
LOOKS = {"e": "even", "a": "areas", "s": "spots"}


async def tv_check(cfg):
    """Show colors on the TV lights alone, to see why one color can look like several."""
    print("Connecting to the Govee lights...")
    govee, n, answers = make_output(cfg), _n_out(cfg), []

    async def ask(keyboard, keys, text, colors):
        while True:
            status(text)
            govee.show(colors)
            try:
                key = (await asyncio.wait_for(keyboard.keys.get(), 1)).lower()
            except TimeoutError:
                continue
            if key in keys:
                return key

    try:
        govee.start()
        await wait_for_govee(govee)
        print("""
  Every section is sent exactly the same color. For each one, press:
    e   it's one even color
    a   some areas of the strip are a different color from others
    s   it's separate little spots of color all the way along
    q   quit
""")
        with Keyboard() as keyboard:
            for k, (name, rgb, level) in enumerate(VIEWS, 1):
                colors = np.tile(np.array(rgb, dtype=np.float32) * level, (n, 1))
                text = f"  {k} of {len(VIEWS)}: {name}, {'full' if level == 1 else 'half'} brightness (e/a/s): "
                key = await ask(keyboard, "easq", text, colors)
                if key == "q":
                    return
                print(LOOKS[key])
                answers.append({"color": name, "level": level, "looks": LOOKS[key]})

            print(f"""
  Now each of the {n} sections lights up orange by itself. Press:
    y   it looks orange      n   it doesn't      q   quit
""")
            sections = {}
            for k in range(n):
                colors = np.zeros((n, 3), dtype=np.float32)
                colors[k] = (255, 64, 0)
                key = await ask(keyboard, "ynq", f"  Section {k + 1} of {n} (y/n): ", colors)
                if key == "q":
                    break
                print({"y": "orange", "n": "not orange"}[key])
                sections[k + 1] = key == "y"
            answers.append({"sections_orange": sections})
    finally:
        if answers:
            with open(os.path.join(SUPPORT_DIR, "tv_check.json"), "w") as f:
                json.dump(answers, f, indent=1)
            print("\nSaved.")
        if govee.connected:
            govee.power(False)
            await asyncio.sleep(.5)
        govee.stop()


async def wait_for_govee(govee):
    for _ in range(450):
        if govee.connected:
            govee.power(True)
            return
        await asyncio.sleep(.1)
    raise CyncError(f"Couldn't connect to the Govee lights: {govee.status}")


async def session(cfg, home, results):
    print("Connecting to the lamp and the Govee lights (up to a minute)...")
    lamp, govee = Lamp(home, cfg["room_addresses"]), make_output(cfg)
    runner = None
    try:
        govee.start()
        for attempt in range(3):
            try:
                await lamp.connect()
                break
            except CyncError as e:
                await lamp.mesh.close()
                if attempt == 2 or "setup" in str(e):
                    raise
        await wait_for_govee(govee)
        runner = asyncio.create_task(lamp.run())
        print(KEYS_HELP)

        order = [c for c in COLORS if c[0] not in results]
        i, gain = 0, 1.0
        with Keyboard() as keyboard:
            while 0 <= i < len(order):
                color = order[i]
                what, result = await match(color, results.get(color[0]), lamp, govee,
                                           keyboard, cfg, len(results), gain)
                if result:
                    results[color[0]] = result
                    save_results(results)
                    gain = min(2.0, max(.05, result["lamp"][2] / max(.01, result["start"][2])))
                if what == "quit":
                    break
                i = max(0, i - 1) if what == "back" else i + 1
    finally:
        if runner:
            runner.cancel()
            await asyncio.gather(runner, return_exceptions=True)
        print("\nSwitching the lamp back to white and the Govee lights off...")
        await lamp.finish()
        if govee.connected:
            govee.power(False)
            await asyncio.sleep(.5)
        govee.stop()


def main():
    args = sys.argv[1:]
    if set(args) - {"--list", "--start-over", "--tv-check"}:
        sys.exit(__doc__)
    results = load_results()
    if "--list" in args:
        return show_list(results)
    if not sys.stdin.isatty():
        sys.exit("Run this in the Terminal app, since it reads the arrow keys.")
    if subprocess.run(["pgrep", "-x", "GoveeColor"], capture_output=True).returncode == 0:
        sys.exit("GoveeColor is using the lights. Quit it from its menu, then run this again.")
    if "--tv-check" in args:
        try:
            return asyncio.run(tv_check(load_config()))
        except KeyboardInterrupt:
            return
        except CyncError as e:
            sys.exit(f"{e}. Close the Govee phone app and try again.")
    home = load_home()
    if not home:
        sys.exit("The lamp isn't set up yet. Run ./scripts/cync_bluetooth_test.sh first.")
    if "--start-over" in args and results:
        os.replace(RESULTS, RESULTS + ".old")  # kept, just in case
        results = {}
    if all(c[0] in results for c in COLORS):
        print("Every color is done already. To redo them, add --start-over.\n")
        return show_list(results)
    try:
        asyncio.run(session(load_config(), home, results))
    except KeyboardInterrupt:
        pass
    except CyncError as e:
        sys.exit(f"{e}. Close the Cync and Govee phone apps, check both lights have power, and try again.")
    print()
    show_list(results)
    if results:
        print("\nSaved. Run this again to carry on where you left off.")


if __name__ == "__main__":
    main()
