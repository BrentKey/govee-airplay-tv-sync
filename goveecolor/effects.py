"""Built-in lighting effects for when you're not syncing to the screen.

Each effect renders colors for `n` zones around the TV (in strip order) at time `t` seconds.
Output is float RGB 0-255, shape (n, 3). Effects are deliberately slow and soft: this is
ambient light behind a TV, not a party strip.
"""

import numpy as np

TAU = 2 * np.pi


def _hsv(h, s=1.0, v=1.0):
    h = np.asarray(h, dtype=np.float32) % 1.0
    i = np.floor(h * 6).astype(int) % 6
    f = h * 6 - np.floor(h * 6)
    p, q, t = v * (1 - s), v * (1 - s * f), v * (1 - s * (1 - f))
    v = np.full_like(h, v)
    r = np.choose(i, [v, q, p, p, t, v])
    g = np.choose(i, [t, v, v, q, p, p])
    b = np.choose(i, [p, p, t, v, v, q])
    return np.stack([r, g, b], axis=-1) * 255.0


def _palette(stops, x):
    """Cyclic gradient through `stops` (list of RGB) at positions x in [0, 1)."""
    stops = np.asarray(stops, dtype=np.float32)
    k = len(stops)
    x = (np.asarray(x) % 1.0) * k
    i = np.floor(x).astype(int) % k
    f = (x - np.floor(x))[..., None]
    f = f * f * (3 - 2 * f)  # smoothstep between stops
    return stops[i] * (1 - f) + stops[(i + 1) % k] * f


def _wave(p, t, k, w, phase=0.0):
    return 0.5 + 0.5 * np.sin(TAU * (p * k + t * w) + phase)


class Effect:
    name = ""
    label = ""

    def render(self, t, n, cfg):
        raise NotImplementedError


class Rainbow(Effect):
    name, label = "rainbow", "Rainbow"

    def render(self, t, n, cfg):
        p = np.arange(n) / n
        return _hsv(p + t * 0.03)


class ColorCycle(Effect):
    name, label = "cycle", "Color Cycle"

    def render(self, t, n, cfg):
        return np.tile(_hsv(np.array([t * 0.015]))[0], (n, 1))


class Aurora(Effect):
    name, label = "aurora", "Aurora"
    stops = [(0, 90, 60), (10, 200, 90), (0, 140, 160), (60, 30, 200), (150, 20, 170), (20, 170, 120)]

    def render(self, t, n, cfg):
        p = np.arange(n) / n
        x = 0.35 * _wave(p, t, 1, 0.011) + 0.4 * _wave(p, t, 2, -0.017, 1.3) + p * 0.5 + t * 0.004
        glow = 0.35 + 0.65 * _wave(p, t, 3, 0.023, 0.7) * _wave(p, t, 1, -0.009, 2.1)
        return _palette(self.stops, x) * glow[:, None]


class Ocean(Effect):
    name, label = "ocean", "Ocean"
    stops = [(0, 40, 140), (0, 110, 200), (0, 170, 170), (20, 60, 220), (0, 130, 150)]

    def render(self, t, n, cfg):
        p = np.arange(n) / n
        x = p + 0.3 * _wave(p, t, 2, 0.02) + t * 0.006
        glow = 0.45 + 0.55 * _wave(p, t, 4, 0.05) * _wave(p, t, 1, -0.013, 1.0)
        return _palette(self.stops, x) * glow[:, None]


class Sunset(Effect):
    name, label = "sunset", "Sunset"
    stops = [(255, 90, 0), (255, 40, 40), (200, 20, 90), (120, 20, 150), (255, 60, 20)]

    def render(self, t, n, cfg):
        p = np.arange(n) / n
        x = p + 0.25 * _wave(p, t, 1, 0.008) + t * 0.004
        return _palette(self.stops, x) * (0.75 + 0.25 * _wave(p, t, 2, 0.015))[:, None]


class Fireplace(Effect):
    name, label = "fire", "Fireplace"

    def __init__(self):
        self.rng = np.random.default_rng()
        self.nodes = None
        self.last_t = None

    def render(self, t, n, cfg):
        k = 24  # flicker "flames" around the ring, interpolated across zones
        if self.nodes is None:
            self.nodes = self.rng.uniform(0.4, 1.0, k)
        dt = 0.05 if self.last_t is None else min(0.2, max(0.0, t - self.last_t))
        self.last_t = t
        target = self.rng.uniform(0.25, 1.0, k)
        self.nodes += (target - self.nodes) * min(1.0, dt * 6)
        pos = np.arange(n) / n * k
        i = np.floor(pos).astype(int) % k
        f = pos - np.floor(pos)
        heat = self.nodes[i] * (1 - f) + self.nodes[(i + 1) % k] * f
        r = 255 * (0.55 + 0.45 * heat)
        g = 255 * (0.08 + 0.30 * heat ** 1.5)
        b = 255 * 0.01 * heat
        return np.stack([r, g, b], axis=1) * (0.45 + 0.55 * heat)[:, None]


class Breathe(Effect):
    name, label = "breathe", "Breathe (solid color)"

    def render(self, t, n, cfg):
        level = 0.2 + 0.8 * (0.5 + 0.5 * np.sin(TAU * t / 7.0)) ** 1.6
        return np.tile(np.asarray(cfg["color"], dtype=np.float32) * level, (n, 1))


EFFECTS = [Aurora, Ocean, Sunset, Fireplace, Rainbow, ColorCycle, Breathe]
EFFECT_LABELS = {e.name: e.label for e in EFFECTS}


def make_effect(name):
    for cls in EFFECTS:
        if cls.name == name:
            return cls()
    return Aurora()
