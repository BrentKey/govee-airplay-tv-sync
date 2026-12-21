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
SOFT_WHITE = np.array([255, 170, 90], dtype=np.float32)  # Scene Mood, when no color stands out
SOFTENER = np.array([255, 200, 150], dtype=np.float32)   # mixed in to make colors gentler
WHITE_TEMP, WHITE_LEVEL = 35, 80  # "white" after the TV lights stop, both 1..100


SCREEN_MODES = ("scene", "mood", "left", "contrast", "dim")  # need the TV picture
FOLLOW_MODES = SCREEN_MODES + ("match",)            # "match" needs the TV lights instead


# ---------------------------------------------------------------------------- colors ----

def vivid(color):
    """Scale a color so its strongest channel is 255; None if it's basically black."""
    peak = float(np.max(color))
    return None if peak < 14 else np.asarray(color, dtype=np.float32) * (255.0 / peak)


def turn_hue(color, turn):
    h, s, v = colorsys.rgb_to_hsv(*(float(c) / 255 for c in color))
    rgb = colorsys.hsv_to_rgb((h + turn) % 1, s, v)
    return np.array(rgb, dtype=np.float32) * 255


def hue_angle(colors):
    r, g, b = colors[..., 0], colors[..., 1], colors[..., 2]
    return np.arctan2(np.sqrt(3.0) * (g - b), 2 * r - g - b)


def hue_gap(a, b):
    return np.abs((a - b + np.pi) % (2 * np.pi) - np.pi)


HUES = np.arange(24) * (2 * np.pi / 24)


def strongest_hue(hue, weight, previous):
    score = (weight[:, None] * np.clip(1 - hue_gap(hue[:, None], HUES) / 0.7, 0, 1)).sum(axis=0)
    if previous is not None:  # so evenly matched colors don't keep trading places
        score = score * np.where(hue_gap(HUES, previous) < 0.4, 1.4, 1.0)
    return float(HUES[int(score.argmax())])


def top_colors(zones, previous=(None, None)):
    """The picture's two most noticeable colors: (first, second, (their hues), second's share).

    Averaging everything would turn a half-red, half-blue scene magenta, so this finds the
    strongest hue and averages only areas near it. The second color is None, with a share of 0,
    if nothing is clearly different from the first. share is how much of the picture's
    colorfulness it accounts for (0..1). previous: the last hues, which get a bonus.
    """
    chroma = np.ptp(zones, axis=1)
    if chroma.mean() < 8:  # nearly black and white
        return zones.mean(axis=0), None, (None, None), 0.0
    hue = hue_angle(zones)
    first_hue = strongest_hue(hue, chroma, previous[0])
    near = np.where(hue_gap(hue, first_hue) < 0.8, chroma, 0)
    first = (zones * near[:, None]).sum(axis=0) / max(near.sum(), 1e-6)
    far = np.where(hue_gap(hue, first_hue) > 1.0, chroma, 0)
    if far.sum() < 0.1 * chroma.sum():
        return first, None, (first_hue, None), 0.0
    second_hue = strongest_hue(hue, far, previous[1])
    far = np.where(hue_gap(hue, second_hue) < 0.8, far, 0)
    second = (zones * far[:, None]).sum(axis=0) / max(far.sum(), 1e-6)
    return first, second, (first_hue, second_hue), float(far.sum() / chroma.sum())


class Lasting:
    """A value that only changes once the new one has held for a while."""

    def __init__(self, value, same=lambda a, b: a == b):
        self.value, self.same = value, same
        self.waiting = None

    def update(self, new, seconds, dt):
        if self.same(new, self.value):
            self.value, self.waiting = new, None  # (may have drifted a little)
        elif self.waiting is None or not self.same(new, self.waiting[0]):
            self.waiting = [new, dt]
        else:
            self.waiting[1] += dt
        if self.waiting and self.waiting[1] >= seconds:
            self.value, self.waiting = self.waiting[0], None
        return self.value


class SceneColors:
    """Picks the bulbs' colors from the picture, ignoring changes that don't last."""

    def __init__(self):
        self.hues = (None, None)
        self.rest_hues = (None, None)
        self.main = None  # the main hue, once it has lasted
        self.two = Lasting(False)

    def update(self, mode, center, zones, sides, cfg, dt):
        """((color, level) for the outer bulbs, the same for the center bulb).

        zones: (N, 3) colors of the picture; sides: which side each zone is on. color is
        full-strength RGB, or None to keep the last color. level is 0..1.
        """
        base = float(cfg["room_brightness"])
        if mode == "dim":
            mid = {"opposite": turn_hue(WARM, 0.5)}.get(center, WARM)
            return (WARM, base), (mid, base)
        pick = zones
        if mode == "left":
            mask = np.array([side == "left" for side in sides])
            pick = zones[mask] if mask.any() else zones
        outer, second, self.hues, share = top_colors(pick, self.hues)
        if mode == "left":  # the second color comes from the rest of the picture
            a, b, self.rest_hues, rest_share = top_colors(zones, self.rest_hues)
            second, share = None, 0.0
            first_hue = hue_angle(outer)
            for c, part in ((a, 1 - rest_share), (b, rest_share)):
                if c is not None and np.ptp(c) > 8 and hue_gap(hue_angle(c), first_hue) > 1.0:
                    second, share = c, part
                    break
        peak = min(1.0, float(outer.max()) / 255)

        # A brief flash of another color isn't worth changing for: keep the last color.
        hue = self.hues[0]
        if self.main is None:
            self.main = Lasting(hue, lambda a, b: a == b or (
                a is not None and b is not None and hue_gap(a, b) < 0.5))
        self.main.update(hue, min(2.0, float(cfg["room_fade"]) / 3), dt)
        hold = mode != "match" and self.main.waiting is not None

        # Two colors only when the second is a real part of the picture, is bright enough to
        # notice, and lasts. It's harder to start than to keep, so it doesn't come and go.
        enough, bright = (0.15, 0.25) if self.two.value else (0.25, 0.4)
        fits = second is not None and share >= enough and np.max(second) >= bright * outer.max()
        two = self.two.update(bool(fits), 2.0, dt)
        if not two:
            second = outer
        # (if two colors are showing but this frame has no second one, keep the last)

        if mode == "match":
            level = float(cfg["brightness"]) * peak
        else:  # follow the scene's brightness, but gently
            level = base * (0.4 + 0.6 * peak)
        if mode == "contrast":
            outer = turn_hue(outer, 0.5)
            second = None if second is None else turn_hue(second, 0.5)
        mid = {"second": second, "opposite": turn_hue(outer, 0.5), "warm": WARM}.get(center, outer)
        outer, mid = (None if c is None else vivid(c) for c in (outer, mid))
        if hold:
            outer = None
            mid = mid if center == "warm" else None
        return (outer, level), (mid, level)


def soften(color, amount):
    return vivid(color) * (1 - amount) + SOFTENER * amount


class SceneMood:
    """One calm look per scene, for the "scene" mode.

    It remembers which hues have filled the last several seconds, and moves to a new look only
    when that is clearly different, has settled, and the last change was long enough ago. Between
    changes nothing moves.
    """

    def __init__(self):
        self.mass = np.zeros(24)          # how much of each hue there has been lately
        self.sums = np.zeros((24, 3))     # the same, as color * mass
        self.weight = 0.0                 # how much has been seen (rises to 1)
        self.bright = None                # recent brightness, 0..1
        self.look = None                  # (color or None for no color, second color or None)
        self.waiting = None               # [a different look, for how long]
        self.since = float("inf")         # seconds since the last change; the first may be early
        self.dim = None                   # the brightness the bulbs are set for
        self.dim_since = 0.0

    def update(self, center, zones, cfg, dt):
        """The same shape as SceneColors.update."""
        hold = max(5.0, float(cfg["room_scene_hold"]))
        memory, settle = np.clip(hold / 7, 4, 20), np.clip(hold / 10, 3, 12)
        dt = min(dt, 2.0)
        self.since += dt
        self.dim_since += dt
        self._remember(zones, memory, dt)

        new = self._pick(center == "second")
        if self.look is None:
            self.look = new
        elif self._same(new, self.look):
            self.waiting = None
        elif self.waiting is None or not self._same(new, self.waiting[0]):
            self.waiting = [new, 0.0]
        else:
            self.waiting = [new, self.waiting[1] + dt]
            if self.waiting[1] >= settle and self.since >= hold:
                self.look, self.waiting, self.since = new, None, 0.0

        # Brightness barely moves, and only for a lasting difference.
        if self.dim is None or (abs(self.bright - self.dim) > 0.3 and self.dim_since >= hold / 3):
            self.dim, self.dim_since = self.bright, 0.0
        level = float(cfg["room_brightness"]) * (0.75 + 0.25 * self.dim)

        amount = float(np.clip(cfg["room_scene_softness"], 0, 1))
        main, second = self.look
        outer = SOFT_WHITE if main is None else soften(main, amount)
        mid = outer
        if center == "second" and second is not None:
            mid = soften(second, amount)
        elif center == "opposite" and main is not None:
            mid = soften(turn_hue(main, 0.5), amount)
        elif center == "warm":
            mid = SOFT_WHITE
        return (outer, level), (mid, level)

    def _remember(self, zones, memory, dt):
        peak = float(zones.max(axis=1).mean())
        keep = float(np.exp(-dt / memory))
        now = min(1.0, peak / 160)
        self.bright = now if self.bright is None else self.bright * keep + now * (1 - keep)
        if peak < 14:  # a black screen says nothing about color, so keep what came before
            return
        # Relative to the frame's own brightness, so an explosion counts no more than any frame.
        chroma = np.ptp(zones, axis=1) / (peak * len(zones))
        bins = np.round(hue_angle(zones) / (2 * np.pi) * 24).astype(int) % 24
        mass, sums = np.zeros(24), np.zeros((24, 3))
        np.add.at(mass, bins, chroma)
        np.add.at(sums, bins, zones / peak * chroma[:, None])
        self.mass = self.mass * keep + mass * (1 - keep)
        self.sums = self.sums * keep + sums * (1 - keep)
        self.weight = self.weight * keep + (1 - keep)

    def _pick(self, want_second):
        """The look that suits the last while. The current one gets the benefit of the doubt."""
        if self.weight <= 0:
            return None, None
        shown, shown_second = self.look or (None, None)
        total = self.mass.sum()
        main = strongest_hue(HUES, self.mass, None if shown is None else float(hue_angle(shown)))
        near = hue_gap(HUES, main) < 0.8
        colorful, share = (0.25, 0.45) if shown is None else (0.18, 0.35)
        if total / self.weight < colorful or self.mass[near].sum() < share * total:
            return None, None
        color = self.sums[near].sum(axis=0) / self.mass[near].sum()
        second = None
        if want_second:
            far = np.where(hue_gap(HUES, main) > 1.0, self.mass, 0)
            if far.sum() > 0:
                hue = strongest_hue(HUES, far, None if shown_second is None
                                    else float(hue_angle(shown_second)))
                far = np.where(hue_gap(HUES, hue) < 0.8, far, 0)
                if far.sum() > (0.3 if shown_second is None else 0.18) * total:
                    second = vivid(self.sums.T @ far / far.sum() * 1000)
        return vivid(color * 1000), second

    @staticmethod
    def _same(a, b):
        return all((x is None) == (y is None) and (
            x is None or hue_gap(hue_angle(x), hue_angle(y)) < 0.7) for x, y in zip(a, b))


def chosen_color(value):
    """A color setting: [r, g, b], or {"white": 1..100} for the bulbs' real white (as an int)."""
    if isinstance(value, dict):
        return int(np.clip(value.get("white", 30), 1, 100))
    return vivid(value) if max(value) >= 14 else WARM


def effect_colors(zones, center, cfg):
    """Color-changing modes: the same shape as SceneColors.update."""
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
        self._base = None       # room_brightness, as of the last step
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

    def _looks(self, mode, picker, dt):
        """What to show: (outer bulbs, center bulb), or None if there's nothing to follow."""
        cfg = self.cfg
        if not self._active(mode):
            return None
        if mode == "color":
            level = float(cfg["room_brightness"])
            return ((chosen_color(cfg["room_color"]), level),
                    (chosen_color(cfg["room_color_center"]), level))
        if mode == "effect":
            name = cfg["room_effect"]
            if self._effect is None or self._effect[0] != name:
                self._effect = [name, make_effect(name), time.monotonic() % 1000]
            self._effect[2] += dt * float(cfg["room_effect_speed"])
            zones = self._effect[1].render(self._effect[2], 36, cfg).astype(np.float32)
            return effect_colors(zones, cfg["room_center"], cfg)
        scene = self._scene(mode)
        if scene and mode == "scene":
            return picker.update(cfg["room_center"], scene[0], cfg, dt)
        return scene and picker.update(mode, cfg["room_center"], *scene, cfg, dt)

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
        powered, picker, repeat_at = False, None, None
        was_mode, mode_began = cfg["room_mode"], float("-inf")
        refreshed = last = time.monotonic()
        while not self._stopping:
            mode = cfg["room_mode"]
            if mode == "none":
                self._engaged = False  # leave the bulbs as they are, for the Cync app
                return
            now = time.monotonic()
            dt, last = now - last, now
            if picker is None or mode != was_mode:
                picker = SceneMood() if mode == "scene" else SceneColors()
            if mode != was_mode:
                was_mode, mode_began = mode, now
            looks = self._looks(mode, picker, dt)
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
            if repeat_at and now >= repeat_at:  # a scene change just finished: make sure it stuck
                again, repeat_at = True, None
            if again:
                refreshed = now
            outer, mid = looks
            changed = await self._step(lights, center, outer, mid, current, shown, dt, again)
            if mode == "scene" and changed and not again:
                repeat_at = now + 1.5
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
        """Fade each bulb one step toward its color, sending only what changed. True if any did."""
        mode = self.cfg["room_mode"]
        # Match keeps up with the TV lights; scene changes take about 9 s; the other modes drift,
        # at the Fade setting.
        tau = {"match": 0.5, "color": 0.2, "scene": 4.5}.get(mode) or max(0.1, float(self.cfg["room_fade"]))
        gentle = mode not in ("match", "color")  # two stages, below, of half each
        a = 1.0 - float(np.exp(-dt / (tau / 2 if gentle else tau)))
        base, was_base = float(self.cfg["room_brightness"]), self._base
        self._base = base
        rescale = base / was_base if mode == "scene" and was_base else 1.0  # slider: no slow fade
        colors, levels = [], []
        for light in lights:
            lid = light["id"]
            color, level = mid if center and center in light["name"].lower() else outer
            level *= 100
            was = current.get(lid)  # (halfway color, halfway level, color, level)
            if was is None:
                start = WARM if color is None else color
                was = (start, level, start, level)
            half, half_level, now_color, now_level = was
            half_level, now_level = half_level * rescale, now_level * rescale
            if mode == "color" or isinstance(color, int) or (color is not None and isinstance(half, int)):
                half = now_color = color  # picked colors change at once
            else:
                # Chasing a point that is itself fading starts gently instead of with a jump.
                if color is not None:
                    half = half + (color - half) * a if gentle else color
                if isinstance(now_color, int) or isinstance(half, int):
                    now_color = half
                else:
                    now_color = now_color + (half - now_color) * a
            half_level = half_level + (level - half_level) * a if gentle else level
            now_level += (half_level - now_level) * a
            current[lid] = (half, half_level, now_color, now_level)
            color, level = now_color, now_level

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
        return bool(colors or levels)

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
