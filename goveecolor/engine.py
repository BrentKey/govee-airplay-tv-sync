"""The lighting engine: turns the current mode + settings into colors and keeps the light updated.

    engine = Engine(cfg)      # cfg is a dict (see config.py); edit it live, the engine follows
    engine.start()
    engine.cfg["mode"] = "effect"
    engine.stop()
"""

import collections
import threading
import time

import numpy as np

from . import color as C
from .effects import make_effect


# ------------------------------------------------------------------------------- outputs ------

class BleOutput:
    def __init__(self, cfg, mode=None, verbose=False):
        from . import ble

        self.ble = ble
        self.lights = ble.BleLights(
            name_filter=cfg["ble_name"],
            segments=cfg["ble_segments"],
            color_mode=mode or cfg["ble_color_mode"],
            packets_per_sec=cfg["ble_packets_per_sec"],
            tolerance=cfg["ble_group_tolerance"],
            verbose=verbose,
        )

    @property
    def status(self):
        return self.lights.status

    @property
    def connected(self):
        return self.lights.connected

    def start(self, wait=0):
        self.lights.start(wait)

    def power(self, on):
        self.lights.send_raw(self.ble.power_pkt(on), sticky="power")
        if on:
            self.lights.send_raw(self.ble.brightness_pkt(255), sticky="brightness")

    def raw(self, pkt):
        self.lights.send_raw(pkt)

    def show(self, colors):
        self.lights.set_target(colors)

    def stop(self):
        self.lights.close()


class LanOutput:
    def __init__(self, cfg):
        from . import lan

        if not cfg["device_ip"]:
            raise RuntimeError("No device_ip in the config. Run: python -m goveecolor discover")
        self.cfg = cfg
        self.dev = lan.GoveeDevice(cfg["device_ip"])
        self.last = None
        self.last_keepalive = 0.0
        self.last_send = 0.0
        self.status = f"LAN: {cfg['device_ip']}"
        self.connected = True

    def start(self, wait=0):
        pass

    def power(self, on):
        self.dev.turn(on)
        if on:
            self.dev.razer(True)
            self.last_keepalive = time.monotonic()

    MAX_COLORS = 64  # a LAN frame's length is one byte: 2 + 3 * colors must stay under 256

    def show(self, colors):
        from .ble import _bin_weights

        now = time.monotonic()
        colors = np.asarray(colors, dtype=np.float32)
        if len(colors) > self.MAX_COLORS:
            colors = _bin_weights(len(colors), self.MAX_COLORS) @ colors
        colors = colors.astype(int)
        if self.last is None or len(colors) != len(self.last) \
                or np.abs(colors - self.last).max() > 1 or now - self.last_send > 1.0:
            self.dev.segments(colors.tolist(), gradient=self.cfg["gradient"])
            self.last, self.last_send = colors, now
        if now - self.last_keepalive > 20:  # re-enable before the device's 60s timeout
            self.dev.razer(True)
            self.last_keepalive = now

    def stop(self):
        try:
            self.dev.razer(False)
        finally:
            self.dev.close()


class NullOutput:
    status = "Preview (no light)"
    connected = True

    def start(self, wait=0): pass
    def power(self, on): pass
    def show(self, colors): self.last = np.asarray(colors)
    def stop(self): pass


def make_output(cfg, verbose=False):
    return BleOutput(cfg, verbose=verbose) if cfg["transport"] == "ble" else LanOutput(cfg)


# ------------------------------------------------------------------------------- engine -------

class Engine:
    def __init__(self, cfg, output=None, verbose=False):
        self.cfg = cfg
        self.output = output or make_output(cfg, verbose)
        self.capture_status = ""
        self.output_error = ""
        self.last_colors = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="goveecolor-engine")
        self._cap = None
        self._cap_retry_at = 0.0
        self._permission_requested = False
        self.needs_permission = False
        self._mode = None
        self._effect = None
        self._effect_name = None
        self._effect_t = 0.0

    # ---- public ----
    def start(self, wait=0):
        self.output.start(wait)
        self._thread.start()
        return self

    def stop(self, timeout=5):
        self._stop.set()
        self._thread.join(timeout)
        self._stop_capture()
        self.output.stop()

    @property
    def status(self):
        s = self.output.status
        if self.output_error:
            return f"{s} · {self.output_error}"
        if self.cfg["mode"] == "sync" and self.capture_status:
            s = f"{s} · {self.capture_status}" if self.output.connected else s
        return s

    # ---- capture management ----
    def _start_capture(self):
        from . import capture

        if time.monotonic() < self._cap_retry_at:
            return
        # Check silently first: calling ScreenCaptureKit without permission makes macOS
        # show its dialog on every attempt. Ask once per launch, then just poll.
        if not capture.has_permission():
            if not self._permission_requested:
                self._permission_requested = True
                capture.request_permission()
            self.needs_permission = True
            self.capture_status = ("Screen Recording permission needed: enable GoveeColor in "
                                   "System Settings, then quit and reopen GoveeColor")
            self._cap_retry_at = time.monotonic() + 3
            return
        self.needs_permission = False
        try:
            cap = capture.DisplayCapture(self.cfg["display"] or None, width=160,
                                         fps=self.cfg["fps"], allow_main=False)
            cap.start()
            self._cap = cap
            did, w, h, _, name = cap.display_info
            self.capture_status = f"Watching {name or 'display ' + str(did)}"
        except capture.NoDisplay as e:
            self.capture_status = str(e)
            self._cap_retry_at = time.monotonic() + 3
        except Exception as e:
            msg = str(e)
            if "TCC" in msg or "declined" in msg:
                msg = "Screen Recording permission needed (System Settings > Privacy & Security)"
            self.capture_status = msg.split("\n")[0]
            self._cap_retry_at = time.monotonic() + 5

    def _stop_capture(self):
        if self._cap is not None:
            self._cap.stop()
            self._cap = None
        self.capture_status = ""

    def restart_capture(self):
        """Call after changing the display setting."""
        self._cap_retry_at = 0.0
        self._restart_capture = True

    # ---- main loop ----
    def _run(self):
        zones = None
        layout_key = None
        current = None
        pending = collections.deque()
        target = None
        last_t = time.monotonic()
        last_frame_t = 0.0
        self._restart_capture = False

        while not self._stop.is_set():
            cfg = self.cfg
            now = time.monotonic()
            dt, last_t = now - last_t, now
            period = 1.0 / max(5, cfg["fps"])

            key = tuple(sorted(cfg["layout"].items()))
            if key != layout_key:
                layout_key = key
                zones = C.build_zones(cfg["layout"])
                current, target = None, None
                pending.clear()

            mode = cfg["mode"]
            if mode != self._mode:
                self._enter_mode(mode)
                pending.clear()
            if mode == "off":
                time.sleep(0.1)
                continue

            n = len(zones)
            if mode == "sync":
                if self._restart_capture or (self._cap and self._cap.stopped_error):
                    self._restart_capture = False
                    self._stop_capture()
                if self._cap is None:
                    self._start_capture()
                if self._cap is None:
                    target = np.zeros((n, 3), dtype=np.float32)  # TV gone: fade out
                else:
                    img, ft = self._cap.latest()
                    if img is not None and ft != last_frame_t:
                        last_frame_t = ft
                        src = C.crop_letterbox(img) if cfg["skip_letterbox"] else img
                        cols = C.grade_screen(C.zone_colors(src, zones, cfg["edge_depth"]), cfg)
                        pending.append((ft, cols))
                    delay = cfg["delay_ms"] / 1000.0
                    while pending and now - pending[0][0] >= delay:
                        target = pending.popleft()[1]
            elif mode == "color":
                target = np.tile(np.asarray(cfg["color"], dtype=np.float32), (n, 1))
            elif mode == "effect":
                if self._effect is None or self._effect_name != cfg["effect"]:
                    self._effect_name = cfg["effect"]
                    self._effect = make_effect(cfg["effect"])
                self._effect_t += dt * float(cfg["effect_speed"])
                target = self._effect.render(self._effect_t, n, cfg).astype(np.float32)

            if target is not None:
                shaped = C.finish(C.ring_blur(target, float(cfg["blur"])), cfg)
                if current is None or len(current) != len(shaped):
                    current = shaped.copy() if mode != "sync" else np.zeros_like(shaped)
                # smoothing is tuned per 30fps tick; scale so fade speed doesn't depend on fps
                keep = max(0.0, min(0.97, float(cfg["smoothing"])))
                alpha = 1.0 - keep ** (dt * 30.0)
                current += (shaped - current) * alpha
                out = np.clip(current, 0, 255)
                self.last_colors = out
                try:
                    self.output.show(out)
                    self.output_error = ""
                except Exception as e:  # LAN socket errors etc: keep running
                    self.output_error = f"Output error: {e}"

            time.sleep(max(0.0, period - (time.monotonic() - now)))

    def _enter_mode(self, mode):
        prev, self._mode = self._mode, mode
        if mode != "sync":
            self._stop_capture()
        if mode == "off":
            self.output.power(False)
        elif prev in (None, "off"):
            self.output.power(True)
