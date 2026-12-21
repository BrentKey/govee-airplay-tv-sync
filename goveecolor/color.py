"""Screen geometry and color processing: edge zones, letterbox trimming, grading, blur."""

import numpy as np


def build_zones(layout):
    """Return [(side, index, count)] in strip order, walking around the screen.

    Clockwise as seen from the front: left side goes up, top goes left->right,
    right side goes down, bottom goes right->left.
    """
    ring = ["left", "top", "right", "bottom"]
    corner_start = {"bottom-left": 0, "top-left": 1, "top-right": 2, "bottom-right": 3}
    start = corner_start[layout["start"]]
    if layout["clockwise"]:
        order = ring[start:] + ring[:start]
    else:  # from the same corner, go along the other side first
        order = [ring[(start - 1 - i) % 4] for i in range(4)]
    zones = []
    for side in order:
        n = int(layout.get(side, 0))
        idxs = range(n) if layout["clockwise"] else reversed(range(n))
        zones += [(side, i, n) for i in idxs]
    return zones


def detect_borders(img, level=18):
    """Return (top, bottom, left, right) bar sizes in pixels, or None if the frame is too dark
    to tell (a dark scene must not be mistaken for a giant black bar)."""
    lum = img.max(axis=2)
    rows = np.where(lum.max(axis=1) > level)[0]
    cols = np.where(lum.max(axis=0) > level)[0]
    h, w = lum.shape
    if len(rows) < h * 0.3 or len(cols) < w * 0.3:
        return None
    return (int(rows[0]), int(h - 1 - rows[-1]), int(cols[0]), int(w - 1 - cols[-1]))


class BorderTracker:
    """Black-bar cropping that doesn't flicker (approach from Hyperion's BlackBorderProcessor).

    A new border is only adopted after it has been seen consistently for `stable_frames`
    frames; a few disagreeing frames don't reset that count, and dark frames are ignored.
    """

    def __init__(self, stable_frames=45, max_inconsistent=8, tolerance=1):
        self.stable_frames = stable_frames
        self.max_inconsistent = max_inconsistent
        self.tol = tolerance
        self.current = (0, 0, 0, 0)
        self.candidate = None
        self.count = 0
        self.inconsistent = 0

    def _same(self, a, b):
        return a is not None and b is not None and all(abs(x - y) <= self.tol for x, y in zip(a, b))

    def update(self, img):
        b = detect_borders(img)
        if b is not None:
            if self._same(b, self.current):
                self.candidate, self.count, self.inconsistent = None, 0, 0
            elif self._same(b, self.candidate):
                self.count += 1
                self.inconsistent = 0
                if self.count >= self.stable_frames:
                    self.current, self.candidate, self.count = b, None, 0
            else:
                self.inconsistent += 1
                if self.candidate is None or self.inconsistent > self.max_inconsistent:
                    self.candidate, self.count, self.inconsistent = b, 1, 0
        return self.crop(img)

    def crop(self, img):
        t, btm, l, r = self.current
        h, w = img.shape[:2]
        if t + btm >= h * 0.7 or l + r >= w * 0.7:
            return img
        return img[t:h - btm, l:w - r]


def crop_letterbox(img, level=18):
    """One-shot crop (no memory); used by tests and tools."""
    b = detect_borders(img, level)
    if b is None:
        return img
    t, btm, l, r = b
    return img[t:img.shape[0] - btm, l:img.shape[1] - r]


def zone_colors(img, zones, depth):
    """Average color of the picture next to each zone. img: (H, W, 3) RGB."""
    h, w, _ = img.shape
    dh = max(1, int(h * depth))
    dw = max(1, int(w * depth))
    out = np.zeros((len(zones), 3), dtype=np.float32)
    for k, (side, i, n) in enumerate(zones):
        if side in ("top", "bottom"):
            j = i if side == "top" else n - 1 - i
            x0, x1 = int(w * j / n), max(int(w * (j + 1) / n), int(w * j / n) + 1)
            region = img[:dh, x0:x1] if side == "top" else img[h - dh:, x0:x1]
        else:
            j = n - 1 - i if side == "left" else i
            y0, y1 = int(h * j / n), max(int(h * (j + 1) / n), int(h * j / n) + 1)
            region = img[y0:y1, :dw] if side == "left" else img[y0:y1, w - dw:]
        if region.size:
            out[k] = region.reshape(-1, 3).mean(axis=0)
    return out


_LUMA = np.array([0.299, 0.587, 0.114], dtype=np.float32)


def grade_screen(colors, cfg):
    """Make averaged screen colors look good on LEDs: saturation and gamma."""
    c = np.clip(colors / 255.0, 0, 1)
    lum = (c * _LUMA).sum(axis=1, keepdims=True)
    c = np.clip(lum + (c - lum) * cfg["saturation"], 0, 1)
    return c ** cfg["gamma"] * 255.0


class SpikeFilter:
    """Light averaging of incoming frames so one-frame flashes (muzzle flashes, subtitles,
    cuts to white) don't hit the lights at full strength. `amount` 0 = off, 0.6 = strong."""

    def __init__(self):
        self.state = None

    def update(self, colors, amount):
        if self.state is None or self.state.shape != colors.shape or amount <= 0:
            self.state = colors.copy()
        else:
            self.state = self.state * amount + colors * (1.0 - amount)
        return self.state


class DarkBoost:
    """Lifts dark shows, like a camera's auto exposure, before saturation and gamma.

    A show that's dark at the edges of the picture otherwise sits at Minimum Glow the whole
    time, in dull colors. The boost rises over several seconds, so it follows the show rather
    than each shot, and falls within a second, so a cut to a bright scene isn't too bright.
    """

    TARGET = 110  # the brightness (0-255) most of the picture's edge should reach

    def __init__(self):
        self.gain = 1.0

    def update(self, colors, most, dt):
        if most <= 1:
            self.gain = 1.0
            return colors
        level = float(np.percentile(colors.max(axis=1), 75))
        want = float(np.clip(self.TARGET / max(level, 1.0), 1.0, most))
        tau = 8.0 if want > self.gain else 0.7
        self.gain += (want - self.gain) * (1.0 - np.exp(-dt / tau))
        return np.clip(colors * self.gain, 0, 255)


class Glow:
    """Minimum glow for dark scenes (like Hyperion's "colored backlight", but hue-aware).

    Zones darker than the floor are lifted to it. They keep their own hue, blending toward the
    hue they had recently as they get closer to black. (Blending, not switching: zones
    hovering at the switch point used to flicker between two colors.)
    """

    WARM = np.array([255, 140, 60], dtype=np.float32)

    def __init__(self, memory_time=4.0):
        self.memory = None
        self.memory_time = memory_time

    def apply(self, colors, floor, dt):
        n = len(colors)
        if self.memory is None or len(self.memory) != n:
            self.memory = np.tile(self.WARM, (n, 1))
        peak = colors.max(axis=1)
        hues = colors / np.maximum(peak, 1e-3)[:, None]  # full-strength versions
        # Learn even from dim zones (more from brighter ones), so a dark show's own colors
        # replace the warm default.
        a = 1.0 - np.exp(-dt / self.memory_time)
        learn = np.clip((peak - 6) / 18, 0, 1)[:, None]
        self.memory += (hues * 255 - self.memory) * a * learn
        if floor <= 0:
            return colors
        out = colors.copy()
        dark = peak < floor
        if dark.any():
            own = np.clip((peak[dark] - 3) / 15, 0, 1)[:, None]
            memory = self.memory[dark] / np.maximum(self.memory[dark].max(axis=1, keepdims=True), 1e-3)
            base = own * hues[dark] + (1 - own) * memory
            out[dark] = base / np.maximum(base.max(axis=1, keepdims=True), 1e-3) * floor
        return out


def finish(colors, cfg):
    """Final per-output adjustments shared by every mode: white balance and brightness."""
    wb = np.asarray(cfg["white_balance"], dtype=np.float32)
    return np.clip(colors * wb * float(cfg["brightness"]), 0, 255)


_blur_cache = {}


def ring_blur(colors, amount):
    """Blend each zone with its neighbours around the ring. amount 0..1 (1 = one color)."""
    n = len(colors)
    if amount <= 0.01 or n < 3:
        return colors
    if amount >= 0.99:
        return np.tile(colors.mean(axis=0), (n, 1))
    key = (n, round(amount, 2))
    w = _blur_cache.get(key)
    if w is None:
        sigma = max(0.5, (amount ** 2) * n / 3)  # squared: fine control at the low end
        idx = np.arange(n)
        d = np.abs(idx[:, None] - idx[None, :])
        d = np.minimum(d, n - d)  # distance around the ring
        w = np.exp(-0.5 * (d / sigma) ** 2).astype(np.float32)
        w /= w.sum(axis=1, keepdims=True)
        _blur_cache[key] = w
    return w @ colors
