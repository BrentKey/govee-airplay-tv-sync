"""Menu bar app: pick a mode (Sync with TV / Solid Color / Effects / Off) and tune the look live."""

import os
import plistlib
import subprocess

import rumps
from AppKit import (NSApp, NSColorPanel, NSColorSpace, NSImage, NSColor, NSBundle)
from Foundation import NSObject
import objc

from . import __version__
from .config import CONFIG_PATH, load_config, save_config
from .effects import EFFECTS
from .engine import Engine
from .room import FOLLOW_MODES

COLOR_PRESETS = [
    ("Candlelight", (255, 110, 15)),
    ("Warm White", (255, 150, 55)),
    ("Soft White", (255, 190, 120)),
    ("Cool White", (210, 225, 255)),
    None,
    ("Red", (255, 0, 0)),
    ("Orange", (255, 70, 0)),
    ("Amber", (255, 130, 0)),
    ("Green", (0, 255, 30)),
    ("Teal", (0, 200, 140)),
    ("Blue", (0, 40, 255)),
    ("Indigo", (70, 0, 255)),
    ("Purple", (160, 0, 255)),
    ("Pink", (255, 30, 110)),
]

DEPTHS = [("Narrow (edges only)", 0.06), ("Medium", 0.12), ("Wide", 0.22), ("Very wide", 0.35)]

ROOM_FOLLOW = [("scene", "Scene Mood (Changes Rarely)"), ("mood", "Whole Picture"),
               ("left", "Left Edge of the Picture"),
               ("contrast", "Opposite Colors"), ("match", "Match the TV Lights"),
               ("dim", "Dim While the TV Is On")]
ROOM_WHITES = [("Warm White", 10), ("Soft White", 30), ("Neutral White", 60), ("Daylight", 100)]
ROOM_CENTERS = [("same", "Same as the Others"), ("second", "A Second Color When It Fits"),
                ("opposite", "Opposite Color"), ("warm", "Always Warm")]
ROOM_AFTERS = [("white", "Switch to White"), ("off", "Turn Off"), ("keep", "Stay As It Is")]

ICONS = {"sync": "tv", "color": "lightbulb.fill", "effect": "sparkles", "off": "lightbulb.slash"}
LAUNCH_AGENT = os.path.expanduser("~/Library/LaunchAgents/io.github.goveecolor.plist")


class _ColorTarget(NSObject):
    """Receives live updates from the macOS color picker."""

    def initWithCallback_(self, cb):
        self = objc.super(_ColorTarget, self).init()
        if self is None:
            return None
        self.cb = cb
        return self

    def colorChanged_(self, panel):
        c = panel.color().colorUsingColorSpace_(NSColorSpace.sRGBColorSpace())
        if c is not None:
            self.cb([round(c.redComponent() * 255), round(c.greenComponent() * 255),
                     round(c.blueComponent() * 255)])


def _bundle_path():
    path = NSBundle.mainBundle().bundlePath()
    return path if path.endswith(".app") else None


class GoveeColorApp(rumps.App):
    def __init__(self):
        super().__init__("GoveeColor", title=None, quit_button=None)
        self.cfg = load_config()
        self.engine = Engine(self.cfg)
        self._dirty = False
        self._color_target = None
        self._build_menu()
        self._sync_checks()
        self.engine.start()

    # ------------------------------------------------------------------ menu construction ---
    def _label(self, text):
        return rumps.MenuItem(text)  # no callback = greyed-out label

    def _slider(self, value, lo, hi, cb):
        return rumps.SliderMenuItem(value=value, min_value=lo, max_value=hi, callback=cb,
                                    dimensions=(220, 22))

    def _build_menu(self):
        cfg = self.cfg
        self.status_item = self._label("Starting...")
        self.login_item = rumps.MenuItem("Launch at Login", callback=self._toggle_login)

        self.sync_item = rumps.MenuItem("Sync with TV", callback=lambda _: self._set_mode("sync"))

        self.color_menu = rumps.MenuItem("Solid Color")
        self.color_items = {}
        for preset in COLOR_PRESETS:
            if preset is None:
                self.color_menu.add(rumps.separator)
                continue
            name, rgb = preset
            item = rumps.MenuItem(name, callback=lambda _, rgb=rgb: self._set_color(rgb))
            self.color_items[tuple(rgb)] = item
            self.color_menu.add(item)
        self.color_menu.add(rumps.separator)
        self.custom_color_item = rumps.MenuItem("Custom Color...", callback=self._pick_color)
        self.color_menu.add(self.custom_color_item)

        self.effect_menu = rumps.MenuItem("Effects")
        self.effect_items = {}
        for e in EFFECTS:
            item = rumps.MenuItem(e.label, callback=lambda _, n=e.name: self._set_effect(n))
            self.effect_items[e.name] = item
            self.effect_menu.add(item)
        self.effect_menu.add(rumps.separator)
        self.speed_label = self._label("Speed")
        self.effect_menu.add(self.speed_label)
        self.effect_menu.add(self._slider(cfg["effect_speed"] * 100, 20, 300, self._on_speed))

        self.off_item = rumps.MenuItem("Off", callback=lambda _: self._set_mode("off"))

        self.brightness_label = self._label("Brightness")
        self.smooth_label = self._label("Smoothness")
        self.blur_label = self._label("Blur")

        # sync settings submenu
        self.sync_menu = rumps.MenuItem("Sync Settings")
        self.sat_label = self._label("Saturation")
        self.delay_label = self._label("Delay")
        self.sync_menu.add(self.sat_label)
        self.sync_menu.add(self._slider(cfg["saturation"] * 100, 50, 200, self._on_saturation))
        self.sync_menu.add(self.delay_label)
        self.sync_menu.add(self._slider(cfg["delay_ms"], 0, 1000, self._on_delay))
        self.boost_label = self._label("Dark Scene Boost")
        self.sync_menu.add(self.boost_label)
        self.sync_menu.add(self._slider(cfg["dark_boost"] * 10, 10, 40, self._on_boost))
        self.glow_label = self._label("Minimum Glow")
        self.sync_menu.add(self.glow_label)
        self.sync_menu.add(self._slider(cfg["min_glow"] * 100, 0, 30, self._on_glow))
        self.fade_label = self._label("Dark Fade")
        self.sync_menu.add(self.fade_label)
        self.sync_menu.add(self._slider(cfg["fade_out_time"] * 10, 2, 50, self._on_fade))
        self.limit_label = self._label("Brightness Speed Limit")
        self.sync_menu.add(self.limit_label)
        lim = cfg["max_brightness_change"]
        self.sync_menu.add(self._slider(60 if lim <= 0 else lim * 10, 3, 60, self._on_limit))
        self.sync_menu.add(rumps.separator)
        self.depth_menu = rumps.MenuItem("Sample Area")
        self.depth_items = {}
        for name, d in DEPTHS:
            item = rumps.MenuItem(name, callback=lambda _, d=d: self._set("edge_depth", d))
            self.depth_items[d] = item
            self.depth_menu.add(item)
        self.sync_menu.add(self.depth_menu)
        self.letterbox_item = rumps.MenuItem("Ignore Black Bars", callback=self._toggle_letterbox)
        self.sync_menu.add(self.letterbox_item)
        self.display_menu = rumps.MenuItem("TV Display")
        self.sync_menu.add(self.display_menu)
        self.sync_menu.add(rumps.separator)
        self.sync_menu.add(rumps.MenuItem("Screen Recording Permission...",
                                          callback=self._open_permission))
        self._refresh_displays()
        self._build_room_menu()

        self.menu = [
            self.status_item,
            self.sync_item,
            self.color_menu,
            self.effect_menu,
            self.off_item,
            self.brightness_label,
            self._slider(cfg["brightness"] * 100, 2, 100, self._on_brightness),
            self.smooth_label,
            self._slider(cfg["smooth_time"] * 100, 5, 300, self._on_smoothing),
            self.blur_label,
            self._slider(cfg["blur"] * 100, 0, 100, self._on_blur),
            self.sync_menu,
            rumps.separator,
            *self.room_section,
            rumps.separator,
            rumps.MenuItem("Everything Off", callback=self._everything_off),
            rumps.MenuItem("Reconnect Light", callback=self._reconnect),
            rumps.MenuItem("Open Settings File", callback=self._open_config),
            self.login_item,
            rumps.separator,
            rumps.MenuItem(f"GoveeColor {__version__}"),
            rumps.MenuItem("Quit GoveeColor", callback=self._quit, key="q"),
        ]
        # Menu items are filed by title, so these could only be named the same as the TV
        # lights' items once they were in the menu.
        for item, title in ((self.room_color_menu, "Solid Color"), (self.room_off_item, "Off"),
                            (self.room_settings, "Room Settings")):
            item.title = title
        self._update_labels()

    def _build_room_menu(self):
        cfg = self.cfg
        self.room_items = {}     # (setting, value) -> item
        self.room_colors = []    # (settings it changes, value, item)
        self.room_status = self._label("Room lights")

        def choices(parent, key, options):
            for value, label in options:
                item = rumps.MenuItem(label, callback=lambda _, k=key, v=value: self._set(k, v))
                self.room_items[key, value] = item
                parent.add(item)

        self.room_on_item = rumps.MenuItem("On", callback=self._room_on)
        self.room_off_item = rumps.MenuItem("Room Off", callback=lambda _: self._set_room("off"))

        self.room_follow_menu = rumps.MenuItem("Follow the TV")
        for mode, label in ROOM_FOLLOW:
            item = rumps.MenuItem(label, callback=lambda _, m=mode: self._set_room(m))
            self.room_items["room_mode", mode] = item
            self.room_follow_menu.add(item)
        self.room_follow_menu.add(rumps.separator)
        self.room_hold_label = self._label("Scene Mood")
        self.room_follow_menu.add(self.room_hold_label)
        self.room_follow_menu.add(
            self._slider(cfg["room_scene_hold"], 15, 180, self._on_room_hold))

        self.room_color_menu = rumps.MenuItem("Room Solid Color")
        for title, keys in (("All Bulbs", ("room_color", "room_color_center")),
                            ("Left & Right", ("room_color",)), ("Center", ("room_color_center",))):
            group = rumps.MenuItem(title)
            for name, temp in ROOM_WHITES:
                self._add_room_color(group, name, {"white": temp}, keys)
            group.add(rumps.separator)
            for preset in COLOR_PRESETS[COLOR_PRESETS.index(None) + 1:]:
                self._add_room_color(group, preset[0], list(preset[1]), keys)
            group.add(rumps.separator)
            group.add(rumps.MenuItem("Custom Color...",
                                     callback=lambda _, k=keys: self._pick_room_color(k)))
            self.room_color_menu.add(group)

        self.room_effect_menu = rumps.MenuItem("Changing Colors")
        for e in EFFECTS:
            if e.name != "breathe":  # that one pulses the TV lights' color
                item = rumps.MenuItem(e.label, callback=lambda _, n=e.name: self._set_room_effect(n))
                self.room_items["room_effect", e.name] = item
                self.room_effect_menu.add(item)
        self.room_effect_menu.add(rumps.separator)
        self.room_speed_label = self._label("Room Speed")
        self.room_effect_menu.add(self.room_speed_label)
        self.room_effect_menu.add(
            self._slider(cfg["room_effect_speed"] * 100, 20, 500, self._on_room_speed))

        self.room_bright_label = self._label("Room Brightness")

        self.room_settings = settings = rumps.MenuItem("Room Lights Settings")
        self.room_fade_label = self._label("Room Fade")
        settings.add(self.room_fade_label)
        settings.add(self._slider(cfg["room_fade"] * 10, 3, 150, self._on_room_fade))
        center = rumps.MenuItem("Center Bulb (Follow & Changing)")
        choices(center, "room_center", ROOM_CENTERS)
        settings.add(center)
        after = rumps.MenuItem("When the TV Stops or GoveeColor Quits")
        choices(after, "room_after", ROOM_AFTERS)
        settings.add(after)
        settings.add(rumps.separator)
        self.room_items["room_mode", "none"] = rumps.MenuItem(
            "Let the Cync App Control It", callback=lambda _: self._set_room("none"))
        settings.add(self.room_items["room_mode", "none"])
        settings.add(rumps.MenuItem("Finish Lamp Setup...", callback=self._room_setup))

        self.room_section = [
            self.room_status, self.room_on_item, self.room_off_item, self.room_follow_menu,
            self.room_color_menu, self.room_effect_menu, self.room_bright_label,
            self._slider(cfg["room_brightness"] * 100, 2, 100, self._on_room_brightness),
            settings,
        ]

    def _add_room_color(self, parent, name, value, keys):
        item = rumps.MenuItem(name, callback=lambda _: self._set_room_color(keys, value))
        self.room_colors.append((keys, value, item))
        parent.add(item)

    def _refresh_displays(self):
        from . import capture
        displays = []
        if capture.has_permission():  # listing displays without permission triggers the dialog
            try:
                displays = capture.list_displays()
            except Exception:
                pass
        if self.display_menu._menu is not None:
            self.display_menu.clear()
        self.display_items = {}
        auto = rumps.MenuItem("Automatic (first external display)",
                              callback=lambda _: self._set_display(""))
        self.display_items[""] = auto
        self.display_menu.add(auto)
        for did, w, h, main, name in displays:
            label = f"{name or 'Display ' + str(did)}  ({w}x{h}{', main' if main else ''})"
            key = name or str(did)
            item = rumps.MenuItem(label, callback=lambda _, k=key: self._set_display(k))
            self.display_items[key] = item
            self.display_menu.add(item)
        self.display_menu.add(rumps.separator)
        self.display_menu.add(rumps.MenuItem("Refresh List", callback=lambda _: self._refresh_displays()))
        self._sync_checks()

    # ------------------------------------------------------------------ state -> menu --------
    def _update_labels(self):
        c = self.cfg
        self.brightness_label.title = f"Brightness  {round(c['brightness'] * 100)}%"
        self.smooth_label.title = f"Smoothness  {c['smooth_time']:.2f} s"
        boost = c["dark_boost"]
        self.boost_label.title = f"Dark Scene Boost  {'off' if boost <= 1 else f'up to {boost:.1f}x'}"
        self.glow_label.title = f"Minimum Glow  {round(c['min_glow'] * 100)}%  (dark scenes)"
        self.fade_label.title = f"Dark Fade  {c['fade_out_time']:.1f} s  (bright to dark)"
        rate = c["max_brightness_change"]
        self.limit_label.title = ("Brightness Speed Limit  off" if rate <= 0 else
                                  f"Brightness Speed Limit  {rate:.1f}/s  (lower = calmer)")
        self.blur_label.title = f"Blur  {round(c['blur'] * 100)}%"
        self.speed_label.title = f"Speed  {c['effect_speed']:.1f}x"
        self.sat_label.title = f"Saturation  {round(c['saturation'] * 100)}%"
        self.room_bright_label.title = f"Room Brightness  {round(c['room_brightness'] * 100)}%"
        self.room_fade_label.title = f"Fade  {c['room_fade']:.1f} s"
        self.room_hold_label.title = (
            f"Scene Mood Changes  at most every {round(c['room_scene_hold'])} s")
        self.room_speed_label.title = f"Speed  {c['room_effect_speed']:.1f}x"
        self.delay_label.title = f"Delay  {int(c['delay_ms'])} ms  (raise if lights run ahead)"

    def _sync_checks(self):
        c = self.cfg
        mode = c["mode"]
        self.sync_item.state = mode == "sync"
        self.off_item.state = mode == "off"
        self.color_menu.state = mode == "color"
        self.effect_menu.state = mode == "effect"
        for rgb, item in self.color_items.items():
            item.state = mode == "color" and list(rgb) == list(c["color"])
        self.custom_color_item.state = mode == "color" and tuple(c["color"]) not in self.color_items
        for name, item in self.effect_items.items():
            item.state = mode == "effect" and name == c["effect"]
        for d, item in self.depth_items.items():
            item.state = abs(d - c["edge_depth"]) < 1e-6
        self.letterbox_item.state = bool(c["skip_letterbox"])
        for key, item in getattr(self, "display_items", {}).items():
            item.state = key == c["display"]
        for (key, value), item in getattr(self, "room_items", {}).items():
            item.state = c[key] == value and (key != "room_effect" or c["room_mode"] == "effect")
        if hasattr(self, "room_on_item"):
            room = c["room_mode"]
            self.room_on_item.state = room not in ("none", "off")
            self.room_off_item.state = room == "off"
            self.room_follow_menu.state = room in FOLLOW_MODES
            self.room_color_menu.state = room == "color"
            self.room_effect_menu.state = room == "effect"
            for keys, value, item in self.room_colors:
                item.state = room == "color" and all(c[k] == value for k in keys)
        self.login_item.state = os.path.exists(LAUNCH_AGENT)
        self._set_icon()

    def _set_icon(self):
        try:
            img = NSImage.imageWithSystemSymbolName_accessibilityDescription_(
                ICONS.get(self.cfg["mode"], "tv"), "GoveeColor")
            img.setTemplate_(True)
            button = self._nsapp.nsstatusitem.button()
            button.setImage_(img)
            button.setTitle_("")
        except AttributeError:  # status item not created yet (before run())
            self.title = "GC"

    @rumps.timer(1)
    def _tick(self, _):
        if not getattr(self, "_icon_done", False):
            self._icon_done = True
            self._set_icon()
        status = self.engine.status
        room_status = self.engine.room.status or "Starting..."
        if self.engine.needs_permission:
            needed = "Needs Screen Recording permission (Sync Settings)"
            if self.cfg["mode"] == "sync":
                status = needed
            if self.engine.room.wants_screen:
                room_status = needed
        self.status_item.title = f"TV LIGHTS (Govee): {status}"
        self.room_status.title = f"ROOM LIGHTS (Cync): {room_status}"
        if self._dirty:
            self._dirty = False
            save_config(self.cfg)

    # ------------------------------------------------------------------ actions -------------
    def _changed(self):
        self._dirty = True
        self._update_labels()
        self._sync_checks()

    def _set(self, key, value):
        self.cfg[key] = value
        self._changed()

    def _set_mode(self, mode):
        self._set("mode", mode)

    def _set_color(self, rgb):
        self.cfg["color"] = list(rgb)
        self._set_mode("color")

    def _set_effect(self, name):
        self.cfg["effect"] = name
        self._set_mode("effect")

    def _set_display(self, key):
        self._set("display", key)
        self.engine.restart_capture()

    def _pick_color(self, _):
        def on_color(rgb):
            self.cfg["color"] = rgb
            self.cfg["mode"] = "color"
            self._changed()

        self._open_picker(self.cfg["color"], on_color)

    def _open_picker(self, start, on_color):
        """Show the macOS color picker; on_color runs for each color while dragging."""
        self._color_target = _ColorTarget.alloc().initWithCallback_(on_color)
        panel = NSColorPanel.sharedColorPanel()
        panel.setTarget_(None)  # so setting the color doesn't reach the previous user
        r, g, b = start
        panel.setColor_(NSColor.colorWithSRGBRed_green_blue_alpha_(r / 255, g / 255, b / 255, 1.0))
        panel.setTarget_(self._color_target)
        panel.setAction_("colorChanged:")
        panel.setContinuous_(True)
        panel.setShowsAlpha_(False)
        NSApp.activateIgnoringOtherApps_(True)
        panel.makeKeyAndOrderFront_(None)
        on_color(list(start))

    # ---- room lights ----
    def _set_room(self, mode):
        if mode not in ("none", "off"):
            self.cfg["room_last"] = mode
        self._set("room_mode", mode)

    def _room_on(self, _):
        self._set_room(self.cfg["room_last"])

    def _set_room_color(self, keys, value):
        for k in keys:
            self.cfg[k] = value
        self._set_room("color")

    def _set_room_effect(self, name):
        self.cfg["room_effect"] = name
        self._set_room("effect")

    def _pick_room_color(self, keys):
        start = self.cfg[keys[0]]
        if not isinstance(start, list):
            start = [255, 147, 41]
        self._open_picker(start, lambda rgb: self._set_room_color(keys, rgb))

    def _on_room_speed(self, s):
        self._set("room_effect_speed", round(s.value / 10) / 10)

    def _everything_off(self, _):
        if self.cfg["room_mode"] != "none":
            self.cfg["room_mode"] = "off"
        self._set_mode("off")

    def _on_brightness(self, s):
        self._set("brightness", round(s.value) / 100)

    def _on_smoothing(self, s):
        self._set("smooth_time", round(s.value) / 100)

    def _on_boost(self, s):
        self._set("dark_boost", round(s.value) / 10)

    def _on_glow(self, s):
        self._set("min_glow", round(s.value) / 100)

    def _on_fade(self, s):
        self._set("fade_out_time", round(s.value) / 10)

    def _on_limit(self, s):
        v = round(s.value) / 10
        self._set("max_brightness_change", 0.0 if v >= 6.0 else v)

    def _on_blur(self, s):
        self._set("blur", round(s.value) / 100)

    def _on_speed(self, s):
        self._set("effect_speed", round(s.value / 10) / 10)

    def _on_saturation(self, s):
        self._set("saturation", round(s.value) / 100)

    def _on_delay(self, s):
        self._set("delay_ms", int(round(s.value / 10) * 10))

    def _on_room_brightness(self, s):
        self._set("room_brightness", round(s.value) / 100)

    def _on_room_hold(self, s):
        self._set("room_scene_hold", round(s.value / 5) * 5)

    def _on_room_fade(self, s):
        self._set("room_fade", round(s.value) / 10)

    def _room_setup(self, _):
        """Ask which colors show up, to find the Bluetooth address commands need. Only needed
        when the bulbs don't report it; trying wrong ones does nothing."""
        room = self.engine.room
        NSApp.activateIgnoringOtherApps_(True)
        if not room.needs_setup:
            rumps.alert("Lamp Setup", "Nothing to finish right now. If the lamp isn't working, pick "
                        "a color for it, wait for the status in the menu's Room Lights section, "
                        f"then try again.\n\nStatus: {room.status}")
            return
        colors = [("GREEN", (0, 255, 0)), ("RED", (255, 0, 0)), ("BLUE", (0, 0, 255))]
        asked = 0

        def works(addresses):
            nonlocal asked
            name, rgb = colors[asked % 3]
            asked += 1
            if not room.try_addresses(addresses, rgb):
                raise ConnectionError
            return rumps.alert("Lamp Setup", f"Did any of the bulbs turn {name}?",
                               ok="Yes", cancel="No") == 1

        options = list(room.mesh.guesses)
        try:
            if not works(options):
                rumps.alert("Lamp Setup", "The lamp isn't responding. Check it's switched on, close "
                            "the Cync app, and try again.")
                return
            while len(options) > 1:
                cut = 1 if asked == 1 else len(options) // 2  # the first is the likeliest
                options = options[:cut] if works(options[:cut]) else options[cut:]
        except ConnectionError:
            rumps.alert("Lamp Setup", "The lamp disconnected. Try again in a moment.")
            return
        room.use_address(options[0])
        self._changed()

    def _toggle_letterbox(self, _):
        self._set("skip_letterbox", not self.cfg["skip_letterbox"])

    def _reconnect(self, _):
        self.engine.stop()
        self.engine = Engine(self.cfg)
        self.engine.start()

    def _open_permission(self, _):
        from . import capture
        capture.open_permission_settings()

    def _open_config(self, _):
        save_config(self.cfg)
        subprocess.Popen(["open", "-t", CONFIG_PATH])

    def _toggle_login(self, _):
        if os.path.exists(LAUNCH_AGENT):
            os.remove(LAUNCH_AGENT)
        else:
            app = _bundle_path()
            if not app:
                rumps.alert("Launch at Login",
                            "This only works from the built GoveeColor.app (see README: Build the app).")
                return
            os.makedirs(os.path.dirname(LAUNCH_AGENT), exist_ok=True)
            with open(LAUNCH_AGENT, "wb") as f:
                plistlib.dump({"Label": "io.github.goveecolor",
                               "ProgramArguments": ["/usr/bin/open", "-a", app],
                               "RunAtLoad": True}, f)
        self._sync_checks()

    def _quit(self, _):
        save_config(self.cfg)  # saved first, so the next launch resumes this mode
        self.cfg["mode"] = "off"  # quitting turns the light off
        self.engine.room.hand_back()
        import time
        time.sleep(0.4)  # let the engine send power-off before disconnecting
        self.engine.room.wait_released(3)  # and put the room lights back
        self.engine.stop()
        rumps.quit_application()


def main():
    GoveeColorApp().run()


if __name__ == "__main__":
    main()
