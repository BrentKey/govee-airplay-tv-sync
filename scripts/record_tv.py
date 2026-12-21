"""Record the TV picture, small, for working out why the TV lights look the way they do.

Saves what GoveeColor sees (128 pixels wide, like the app) to tv_recording.npz in GoveeColor's
support folder, so it can be played back through the app's color processing. It stays on this
Mac. Run in the Terminal app while something plays:  ./scripts/record_tv.sh [seconds]
"""

import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import numpy as np  # noqa: E402

from goveecolor import capture  # noqa: E402
from goveecolor.config import SUPPORT_DIR, load_config  # noqa: E402

OUT = os.path.join(SUPPORT_DIR, "tv_recording.npz")


def main():
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 300
    if not capture.has_permission():
        capture.request_permission()
        sys.exit("\nThe Terminal app needs Screen Recording permission: System Settings > Privacy & "
                 "Security > Screen & System Audio Recording > turn on Terminal.\nThen quit Terminal "
                 "(Cmd+Q), reopen it, and run this again.")
    cap = capture.DisplayCapture(load_config()["display"] or None, width=128, fps=30, allow_main=False)
    print(f"Recording {cap.display_info[4] or 'the TV'} for {seconds:.0f} s. Ctrl-C stops early.")
    cap.start()
    frames, times, last = [], [], 0.0
    start = time.monotonic()
    try:
        while time.monotonic() - start < seconds:
            img, t = cap.latest()
            if img is not None and t != last:
                last = t
                frames.append(img)
                times.append(t - start)
            left = seconds - (time.monotonic() - start)
            print(f"\r  {len(frames)} frames, {max(0, left):.0f} s to go ", end="", flush=True)
            time.sleep(0.01)
    except KeyboardInterrupt:
        pass
    finally:
        cap.stop()
    if not frames:
        sys.exit("\nNo picture came through. Is AirPlay showing on the TV?")
    np.savez_compressed(OUT, frames=np.stack(frames), times=np.array(times))
    print(f"\nSaved {len(frames)} frames ({times[-1]:.0f} s) to {OUT}")


if __name__ == "__main__":
    main()
