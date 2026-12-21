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
from .room import RoomLights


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
        self.lights.set_power(on)
        if on:
            for kind, pkt in self.ble.full_brightness_pkts(self.lights.mode).items():
                self.lights.send_raw(pkt, sticky=kind)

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


# ------------------------------------------------------------------------------- smoothing ----

_LUMA = np.array([0.299, 0.587, 0.114], dtype=np.float32)


def smooth_step(current, target, dt, cfg, sync):
    """Move `current` toward `target`, frame-rate independent.

    - Exponential approach with time constant `smooth_time` (seconds).
    - Sync mode: zones getting darker use the slower `fade_out_time`, so bright -> dark
      scene changes fade instead of cutting to black.
    - Sync mode: the brightness change per second is capped at `max_brightness_change`
      (fraction of full range), so flashes and hard cuts can't strobe. The whole RGB step is
      scaled, keeping the hue path consistent (HyperHDR's y_limit idea).
    """
    tau_up = max(0.02, float(cfg["smooth_time"]))
    diff = target - current
    if sync:
        tau_down = max(tau_up, float(cfg["fade_out_time"]))
        darker = (diff @ _LUMA) < 0
        tau = np.where(darker, tau_down, tau_up)[:, None]
    else:
        tau = tau_up
    step = diff * (1.0 - np.exp(-dt / tau))
    cap = float(cfg["max_brightness_change"]) if sync else 0.0
    if cap > 0:
        dl = np.abs(step @ _LUMA)
        limit = cap * 255.0 * dt
        scale = np.where(dl > limit, limit / np.maximum(dl, 1e-6), 1.0)
        step = step * scale[:, None]
    return current + step


# ------------------------------------------------------------------------------- engine -------

class Engine:
    def __init__(self, cfg, output=None, verbose=False):
        self.cfg = cfg
        self.output = output or make_output(cfg, verbose)
        # Room lights only run alongside a real light, not in previews.
        self.room = None if isinstance(self.output, NullOutput) else RoomLights(cfg)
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
        if self.room:
            self.room.start()
        self._thread.start()
        return self

    def stop(self, timeout=5):
        self._stop.set()
        self._thread.join(timeout)
        self._stop_capture()
        if self.room:
            self.room.stop()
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
        target = screen = None
        last_t = time.monotonic()
        last_frame_t = 0.0
        self._restart_capture = False
        borders = C.BorderTracker()
        spikes = C.SpikeFilter()
        glow = C.Glow()
        boost = C.DarkBoost()

        while not self._stop.is_set():
            cfg = self.cfg
            now = time.monotonic()
            dt, last_t = now - last_t, now
            period = 1.0 / max(5, cfg["fps"])

            key = tuple(sorted(cfg["layout"].items()))
            if key != layout_key:
                layout_key = key
                zones = C.build_zones(cfg["layout"])
                current = target = screen = None
                pending.clear()
                spikes, glow, boost = C.SpikeFilter(), C.Glow(), C.DarkBoost()

            mode = cfg["mode"]
            if mode != self._mode:
                self._enter_mode(mode)
                pending.clear()
            n = len(zones)
            sides = [z[0] for z in zones]

            # The TV picture: for the TV lights, the room lights, or both.
            want_screen = mode == "sync" or bool(self.room and self.room.wants_screen)
            if want_screen:
                if self._restart_capture or (self._cap and self._cap.stopped_error):
                    self._restart_capture = False
                    self._stop_capture()
                if self._cap is None:
                    self._start_capture()
                if self._cap is None:
                    screen = np.zeros((n, 3), dtype=np.float32)  # TV gone: fade out
                else:
                    img, ft = self._cap.latest()
                    if img is not None and ft != last_frame_t:
                        frame_dt = min(ft - last_frame_t, 0.5) if last_frame_t else 0.0
                        last_frame_t = ft
                        src = borders.update(img) if cfg["skip_letterbox"] else img
                        cols = C.zone_colors(src, zones, cfg["edge_depth"])
                        cols = boost.update(cols, float(cfg["dark_boost"]), frame_dt)
                        cols = spikes.update(cols, float(cfg["spike_filter"]))
                        pending.append((ft, C.grade_screen(cols, cfg)))
                    delay = cfg["delay_ms"] / 1000.0
                    while pending and now - pending[0][0] >= delay:
                        screen = pending.popleft()[1]
                    if self.room and screen is not None:
                        self.room.see("screen", screen, sides)
            else:
                self._stop_capture()
                screen = None
                pending.clear()

            if mode == "off":
                current = None
                time.sleep(0.05 if want_screen else 0.1)
                continue

            if mode == "sync":
                target = screen
                if target is not None:
                    target = glow.apply(target, float(cfg["min_glow"]) * 255.0, dt)
            elif mode == "color":
                target = np.tile(np.asarray(cfg["color"], dtype=np.float32), (n, 1))
            elif mode == "effect":
                if self._effect is None or self._effect_name != cfg["effect"]:
                    self._effect_name = cfg["effect"]
                    self._effect = make_effect(cfg["effect"])
                self._effect_t += dt * float(cfg["effect_speed"])
                target = self._effect.render(self._effect_t, n, cfg).astype(np.float32)

            if target is not None:
                if self.room:
                    self.room.see("lights", target, sides)
                shaped = C.finish(C.ring_blur(target, float(cfg["blur"])), cfg)
                if current is None or len(current) != len(shaped):
                    current = shaped.copy() if mode != "sync" else np.zeros_like(shaped)
                current = smooth_step(current, shaped, dt, cfg, sync=mode == "sync")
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
        if mode == "off":
            self.output.power(False)
        elif prev in (None, "off"):
            self.output.power(True)
