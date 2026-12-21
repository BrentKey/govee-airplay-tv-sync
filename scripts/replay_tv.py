"""Play a recording from record_tv.sh through GoveeColor and the TV lights, without the TV.

For comparing settings on a scene you know. Quit GoveeColor first. Uses your settings, plus:
  --before      as GoveeColor was before the dark-show fix (no boost, old glow and grouping)
  --start N     start N seconds in          --speed X   play faster or slower
"""

import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import numpy as np  # noqa: E402

from goveecolor import ble, capture  # noqa: E402
from goveecolor import color as C  # noqa: E402
from goveecolor.config import SUPPORT_DIR, load_config  # noqa: E402
from goveecolor.engine import Engine  # noqa: E402

RECORDING = os.path.join(SUPPORT_DIR, "tv_recording.npz")


class Playback:
    """Stands in for the TV display: hands out the recorded frames on their schedule."""

    def __init__(self, frames, times, start, speed):
        self.frames, self.times, self.speed = frames, times, speed
        self.offset = start
        self.began = None
        self.stopped_error = None
        self.display_info = (0, 128, 72, False, "recording")
        self.done = False

    def start(self):
        self.began = time.monotonic()

    def position(self):
        return self.offset + (time.monotonic() - self.began) * self.speed

    def latest(self):
        k = int(np.searchsorted(self.times, self.position(), side="right")) - 1
        if k + 1 >= len(self.times):
            self.done = True
        k = max(0, min(k, len(self.times) - 1))
        return self.frames[k], self.began + (self.times[k] - self.offset) / self.speed

    def stop(self):
        pass


def use_old_behavior():
    """GoveeColor as it was before: for side-by-side comparisons."""
    class OldGlow(C.Glow):
        def apply(self, colors, floor, dt):
            n = len(colors)
            if self.memory is None or len(self.memory) != n:
                self.memory = np.tile(self.WARM, (n, 1))
            peak = colors.max(axis=1)
            bright = peak > max(floor * 2, 24)
            a = 1.0 - np.exp(-dt / self.memory_time)
            self.memory[bright] += (colors[bright] - self.memory[bright]) * a
            if floor <= 0:
                return colors
            out = colors.copy()
            dark = peak < floor
            if dark.any():
                base = np.where((peak[dark] > 12)[:, None], colors[dark], self.memory[dark])
                out[dark] = base / np.maximum(base.max(axis=1, keepdims=True), 1e-3) * floor
            return out

    def old_packet(self, target):
        err = np.abs(target - self._shown).max(axis=1)
        worst = int(err.argmax())
        if err[worst] <= 2:
            return None
        close = np.abs(target - target[worst]).max(axis=1) <= self.tol
        group = close & (err > 2)
        group[worst] = True
        mask = 0
        for i in np.nonzero(group)[0]:
            mask |= 1 << int(i)
        color = target[group].mean(axis=0)
        self._shown[group] = color
        return ble.color_pkt(np.clip(color, 0, 255), "segments", mask)

    C.Glow = OldGlow
    if hasattr(ble.BleLights, "_next_color_packet"):
        ble.BleLights._next_color_packet = old_packet


def main(args, output=None):
    opts = {"--start": 0.0, "--speed": 1.0}
    before = "--before" in args
    args = [a for a in args if a != "--before"]
    while args:
        if args[0] not in opts or len(args) < 2:
            sys.exit(__doc__)
        opts[args[0]] = float(args[1])
        args = args[2:]
    if not os.path.exists(RECORDING):
        sys.exit("No recording yet. Make one with ./scripts/record_tv.sh while a show plays.")
    data = np.load(RECORDING)
    frames, times = data["frames"], data["times"]

    cfg = load_config()  # a copy: nothing here is saved
    cfg.update(mode="sync", room_mode="none", delay_ms=0)
    if before:
        cfg["dark_boost"] = 1.0
        use_old_behavior()
    playback = Playback(frames, times, opts["--start"], opts["--speed"])
    capture.DisplayCapture = lambda *a, **k: playback
    capture.has_permission = lambda: True

    print(f"Playing {times[-1]:.0f} s of recording {'as before the fix' if before else 'with the fix'}"
          " (Ctrl-C stops). Connecting to the TV lights...")
    engine = Engine(cfg, output=output)
    engine.start(wait=45)
    engine.output.power(True)
    try:
        while not playback.done:
            pos = playback.position()
            print(f"\r  {int(pos // 60)}:{int(pos % 60):02d} of {int(times[-1] // 60)}:"
                  f"{int(times[-1] % 60):02d} ", end="", flush=True)
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        print("\nTurning the TV lights off.")
        engine.output.power(False)
        time.sleep(0.5)
        engine.stop()


if __name__ == "__main__":
    main(sys.argv[1:])
