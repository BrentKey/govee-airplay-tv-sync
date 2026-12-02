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


def crop_letterbox(img, level=18):
    """Trim black bars (letterbox / pillarbox) so the edge zones sample real picture."""
    lum = img.max(axis=2)
    rows = np.where(lum.max(axis=1) > level)[0]
    cols = np.where(lum.max(axis=0) > level)[0]
    if len(rows) < img.shape[0] * 0.3 or len(cols) < img.shape[1] * 0.3:
        return img  # mostly black frame: don't crop to a sliver
    return img[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]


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
    """Make averaged screen colors look good on LEDs: saturation, gamma, black cutoff."""
    c = np.clip(colors / 255.0, 0, 1)
    lum = (c * _LUMA).sum(axis=1, keepdims=True)
    c = np.clip(lum + (c - lum) * cfg["saturation"], 0, 1)
    c = c ** cfg["gamma"] * 255.0
    c[c.max(axis=1) < cfg["min_level"]] = 0
    return c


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
