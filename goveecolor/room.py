"""Room lights: Cync bulbs elsewhere in the room, used with or without the TV lights.

They can follow the TV picture, stay a chosen color, or change color on their own. RoomLights
runs a background thread that fades to the right colors and keeps the Bluetooth connection.
The bulbs get only a couple of updates a second, so this is for mood, not fast action.
"""

import asyncio
import colorsys
import threading
import time

import numpy as np

from .cync import BRIGHTNESS, COLOR, POWER, CyncError, Mesh, load_home
from .effects import make_effect

WARM = np.array([255, 120, 40], dtype=np.float32)
WHITE_TEMP, WHITE_LEVEL = 35, 80  # "white" after the TV lights stop, both 1..100


SCREEN_MODES = ("mood", "left", "contrast", "dim")  # need the TV picture
FOLLOW_MODES = SCREEN_MODES + ("match",)            # "match" needs the TV lights instead


# ---------------------------------------------------------------------------- colors ----

def vivid(color):
    """Scale a color so its strongest channel is 255; None if it's basically black."""
    peak = float(np.max(color))
    return None if peak < 8 else np.asarray(color, dtype=np.float32) * (255.0 / peak)


def turn_hue(color, turn):
    h, s, v = colorsys.rgb_to_hsv(*(float(c) / 255 for c in color))
    rgb = colorsys.hsv_to_rgb((h + turn) % 1, s, v)
    return np.array(rgb, dtype=np.float32) * 255


def hue_angle(colors):
    r, g, b = colors[..., 0], colors[..., 1], colors[..., 2]
    return np.arctan2(np.sqrt(3.0) * (g - b), 2 * r - g - b)


def hue_gap(a, b):
    return np.abs((a - b + np.pi) % (2 * np.pi) - np.pi)


def top_colors(zones, previous=None):
    """The two most noticeable colors of the picture: (first, second, first's hue).

    Averaging everything would turn a half-red, half-blue scene magenta, so this finds the
    strongest hue and averages only areas near it. `previous` (the last hue) gets a bonus, so
    two evenly matched colors don't keep trading places.
    """
    chroma = np.ptp(zones, axis=1)
    if chroma.mean() < 8:  # nearly black and white
        mean = zones.mean(axis=0)
        return mean, mean, None
    hue = hue_angle(zones)
    centers = np.arange(24) * (2 * np.pi / 24)
    score = (chroma[:, None] * np.clip(1 - hue_gap(hue[:, None], centers) / 0.7, 0, 1)).sum(axis=0)
    if previous is not None:
        score = score * np.where(hue_gap(centers, previous) < 0.4, 1.4, 1.0)
    best = centers[int(score.argmax())]
    near = np.where(hue_gap(hue, best) < 0.8, chroma, 0)
    first = (zones * near[:, None]).sum(axis=0) / max(near.sum(), 1e-6)
    far = np.where(hue_gap(hue, best) > 1.0, chroma, 0)
    if far.sum() > 0.12 * chroma.sum():
        other = centers[int((far[:, None] * np.clip(
            1 - hue_gap(hue[:, None], centers) / 0.7, 0, 1)).sum(axis=0).argmax())]
        far = np.where(hue_gap(hue, other) < 0.8, far, 0)
        second = (zones * far[:, None]).sum(axis=0) / max(far.sum(), 1e-6)
    else:
        second = turn_hue(first, 1 / 12)
    return first, second, best


def scene_colors(mode, center, zones, sides, cfg, previous=None):
    """For modes that follow something: ((color, level) for the outer bulbs, the same for the center bulb, the main hue).

    zones: (N, 3) colors the TV lights are showing; sides: which side each zone is on.
    color is full-strength RGB, or None to keep the last hue. level is 0..1.
    """
    hue = None
    base = float(cfg["room_brightness"])
    if mode == "dim":
        outer, level = WARM, base
        second = WARM
    else:
        pick = zones
        if mode == "left":
            mask = np.array([s == "left" for s in sides])
            pick = zones[mask] if mask.any() else zones
        outer, second, hue = top_colors(pick, previous)
        if mode == "left":  # the second color comes from the rest of the picture
            second = max(top_colors(zones)[:2], key=lambda c: float(hue_gap(
                hue_angle(np.asarray(c)), hue_angle(np.asarray(outer)))))
        peak = min(1.0, float(outer.max()) / 255)
        if mode == "match":
            level = float(cfg["brightness"]) * peak
        else:  # follow the scene's brightness, but gently
            level = base * (0.4 + 0.6 * peak)
        if mode == "contrast":
            outer, second = turn_hue(outer, 0.5), turn_hue(second, 0.5)
    mid = {"second": second, "opposite": turn_hue(outer, 0.5), "warm": WARM}.get(center, outer)
    return (vivid(outer), level), (vivid(mid), level), hue


def chosen_color(value):
    """A color setting: [r, g, b], or {"white": 1..100} for the bulbs' real white (as an int)."""
    if isinstance(value, dict):
        return int(np.clip(value.get("white", 30), 1, 100))
    return vivid(value) if max(value) >= 8 else WARM


def effect_colors(zones, center, cfg):
    """Color-changing modes: the same shape as scene_colors, without the hue."""
    outer, second = zones[0], zones[len(zones) // 2]
    mid = {"second": second, "opposite": turn_hue(outer, 0.5), "warm": WARM}.get(center, outer)
    base = float(cfg["room_brightness"])
    return tuple((vivid(c), base * (0.35 + 0.65 * min(1.0, float(np.max(c)) / 255)))
                 for c in (outer, mid))


# --------------------------------------------------------------------------- control ----

class RoomLights:
    def __init__(self, cfg):
        self.cfg = cfg
        self.status = ""
        self.needs_setup = False
        self.mesh = None
        self._seen = {}         # "screen" / "lights" -> (time, zones, sides), as last shown
        self._handing_back = False
        self._effect = None     # (name, effect, its clock)
        self._engaged = False   # we've taken over the bulbs and haven't handed them back
        self._off_done = cfg["room_mode"] == "off"  # don't switch the lamp off at launch
        self._stopping = False
        self._loop = self._task = None
        self._thread = threading.Thread(target=self._run, daemon=True, name="goveecolor-room")

    # ---- called from other threads ----
    def start(self):
        self._thread.start()

    @property
    def wants_screen(self):
        """True if the TV picture is needed, even with the TV lights off."""
        return self.cfg["room_mode"] in SCREEN_MODES

    def see(self, source, zones, sides):
        """Report what the "screen" or the TV "lights" are showing."""
        self._seen[source] = (time.monotonic(), zones, sides)

    def hand_back(self):
        """GoveeColor is quitting."""
        self._handing_back = True

    def wait_released(self, seconds):
        """Wait for the bulbs to be handed back, for quitting."""
        end = time.monotonic() + seconds
        while self._engaged and self.mesh and self.mesh.connected and time.monotonic() < end:
            time.sleep(0.05)

    def stop(self, timeout=6):
        self._stopping = True
        if self._loop and self._task:
            try:
                self._loop.call_soon_threadsafe(self._task.cancel)
            except RuntimeError:
                pass
        if self._thread.is_alive():
            self._thread.join(timeout)

    def try_addresses(self, addresses, color):
        """Setup: send a color using each possible address. Returns False if not connected."""
        async def go():
            for addr in addresses:
                for light in self.mesh.home["lights"]:
                    await self.mesh.send(light["id"], COLOR, [4, *color], addr=addr)
            await asyncio.sleep(0.6)
        try:
            asyncio.run_coroutine_threadsafe(go(), self._loop).result(20)
            return True
        except Exception:
            return False

    def use_address(self, addr):
        self.cfg["room_addresses"] = {**self.cfg["room_addresses"], self.mesh.device_id: addr.hex()}
        self.mesh.addr = addr
        self.needs_setup = False

    # ---- background thread ----
    def _scene(self, mode):
        """(zones, sides) to follow, or None if there's been nothing for a few seconds."""
        seen = self._seen.get("lights" if mode == "match" else "screen")
        if seen is None or time.monotonic() - seen[0] > 3:
            return None
        return seen[1:]

    def _active(self, mode):
        if self._handing_back or mode in ("none", "off"):
            return False
        return mode not in FOLLOW_MODES or self._scene(mode) is not None

    def _looks(self, mode, hue, dt):
        """What to show: (outer bulbs, center bulb, hue), or None if there's nothing to follow."""
        cfg = self.cfg
        if not self._active(mode):
            return None
        if mode == "color":
            level = float(cfg["room_brightness"])
            return ((chosen_color(cfg["room_color"]), level),
                    (chosen_color(cfg["room_color_center"]), level), None)
        if mode == "effect":
            name = cfg["room_effect"]
            if self._effect is None or self._effect[0] != name:
                self._effect = [name, make_effect(name), time.monotonic() % 1000]
            self._effect[2] += dt * float(cfg["room_effect_speed"])
            zones = self._effect[1].render(self._effect[2], 36, cfg).astype(np.float32)
            return (*effect_colors(zones, cfg["room_center"], cfg), None)
        scene = self._scene(mode)
        return scene and scene_colors(mode, cfg["room_center"], *scene, cfg, hue)

    def _run(self):
        try:
            asyncio.run(self._main())
        except asyncio.CancelledError:
            pass

    async def _main(self):
        self._loop, self._task = asyncio.get_running_loop(), asyncio.current_task()
        wait, failures = 2.0, 0
        try:
            while not self._stopping:
                mode = self.cfg["room_mode"]
                if mode != "off":
                    self._off_done = False
                wanted = not self._off_done if mode == "off" else self._active(mode)
                try:
                    if not wanted and not (self._engaged and self.mesh and self.mesh.connected):
                        await self._drop()
                        self._engaged = False
                        self.status = {"none": "Not controlled", "off": "Off"}.get(
                            mode, "Waiting for the TV lights" if mode == "match" else "No TV picture to follow")
                        await asyncio.sleep(0.2)
                        continue
                    if not (self.mesh and self.mesh.connected):
                        await self._drop()
                        home = load_home()
                        if not home:
                            self.status = "Not set up yet (see README)"
                            await asyncio.sleep(1)
                            continue
                        self.status = "Looking for the lamp..."
                        self.mesh = Mesh(home, self.cfg["room_addresses"])
                        await self.mesh.connect()
                        self.needs_setup = self.mesh.addr is None
                    wait = 2.0
                    if self.needs_setup:
                        self.status = "Choose Room Settings > Finish Lamp Setup"
                        await asyncio.sleep(0.2)
                        continue
                    self.status = "Connected"
                    failures = 0
                    await self._session()
                except Exception as e:  # lamp off, Bluetooth off, not permitted...
                    await self._drop()
                    self.status = str(e).splitlines()[0][:60] if str(e) else type(e).__name__
                    failures += 1
                    if mode == "off" and failures >= 3:
                        self._off_done = True  # don't switch it off much later, as a surprise
                    await self._pause(wait, mode)
                    wait = min(wait * 2, 30)
        finally:
            await self._drop()

    async def _pause(self, seconds, mode):
        """Sleep, unless another mode is picked."""
        end = time.monotonic() + seconds
        while time.monotonic() < end and self.cfg["room_mode"] == mode:
            await asyncio.sleep(0.2)

    async def _drop(self):
        self.needs_setup = False
        mesh, self.mesh = self.mesh, None
        if mesh:
            await mesh.close()

    async def _session(self):
        """Drive the bulbs until the mode or connection changes."""
        mesh, cfg = self.mesh, self.cfg
        lights = mesh.home["lights"]
        center = str(cfg["room_center_name"]).lower()
        shown = {}    # light id -> (rgb, level) last sent
        current = {}  # light id -> [rgb, level] mid-fade
        powered, hue = False, None
        was_mode, mode_began = cfg["room_mode"], float("-inf")
        refreshed = last = time.monotonic()
        while not self._stopping:
            mode = cfg["room_mode"]
            if mode == "none":
                self._engaged = False  # leave the bulbs as they are, for the Cync app
                return
            now = time.monotonic()
            dt, last = now - last, now
            looks = self._looks(mode, hue, dt)
            if mode != was_mode:
                was_mode, mode_began = mode, now
            if looks is None and mode in FOLLOW_MODES and not self._handing_back \
                    and now - mode_began < 6 and mesh.connected:
                await asyncio.sleep(0.1)  # just picked: the TV picture takes a moment to start
                continue
            if looks is None:
                await self._release(lights, "off" if mode == "off" else cfg["room_after"])
                return
            if not mesh.connected:
                raise CyncError("Lamp disconnected")
            self._engaged = True
            settings = self._settings()
            if not powered:
                for light in lights:
                    await mesh.send(light["id"], POWER, [1, 0, 0])
                powered = True
            # Repeat everything now and then: the mesh occasionally loses a command.
            again = now - refreshed > 15
            if again:
                refreshed = now
            outer, mid, hue = looks
            await self._step(lights, center, outer, mid, current, shown, dt, again)
            rate = max(0.5, min(4.0, float(cfg["room_updates_per_sec"])))
            end = now + 1 / rate
            await asyncio.sleep(0.15)  # don't flood the mesh while a color is being dragged
            while time.monotonic() < end and settings == self._settings() and self._active(mode):
                await asyncio.sleep(0.05)

    def _settings(self):
        """Changing any of these should show right away. (Sliders wait for the next update.)"""
        return [self.cfg[k] for k in ("room_mode", "room_color", "room_color_center",
                                      "room_effect", "room_center")]

    async def _step(self, lights, center, outer, mid, current, shown, dt, again):
        """Fade each bulb one step toward its color, sending only what changed."""
        mode = self.cfg["room_mode"]
        tau = {"match": 0.5, "color": 0.2}.get(mode) or max(0.1, float(self.cfg["room_fade"]))
        a = 1.0 - float(np.exp(-dt / tau))
        colors, levels = [], []
        for light in lights:
            lid = light["id"]
            color, level = mid if center and center in light["name"].lower() else outer
            level *= 100
            was = current.get(lid)
            if was is None:
                was = (WARM if color is None else color, level)
            if color is None:
                color = was[0]
            elif mode != "color" and not isinstance(color, int) and not isinstance(was[0], int):
                color = was[0] + (color - was[0]) * a  # fade; picked colors change at once
            level = was[1] + (level - was[1]) * a
            current[lid] = (color, level)

            if isinstance(color, int):
                command = (5, color)
            else:
                command = (4, *(int(v) for v in np.clip(np.round(color), 0, 255)))
            pct = int(np.clip(round(level), 1, 100))
            old = shown.get(lid)
            if not again and old and len(old[0]) == len(command) and \
                    max(abs(x - y) for x, y in zip(old[0], command)) < (5 if command[0] == 4 else 1):
                command = old[0]
            else:
                colors.append((lid, command))
            if not again and old and abs(pct - old[1]) < 2:
                pct = old[1]
            else:
                levels.append((lid, pct))
            shown[lid] = (command, pct)
        # All colors, then all levels, so the bulbs change as close together as possible.
        for lid, command in colors:
            await self.mesh.send(lid, COLOR, command)
        for lid, pct in levels:
            await self.mesh.send(lid, BRIGHTNESS, [pct])

    async def _release(self, lights, after):
        """Hand the bulbs back: to white, off, or as they are."""
        for _ in range(2):  # sent twice, since this is the last word
            for light in lights:
                if after == "off":
                    await self.mesh.send(light["id"], POWER, [0, 0, 0])
                elif after == "white":
                    await self.mesh.send(light["id"], COLOR, [5, WHITE_TEMP])
                    await self.mesh.send(light["id"], BRIGHTNESS, [WHITE_LEVEL])
        self._engaged = False
        if self.cfg["room_mode"] == "off":
            self._off_done = True
