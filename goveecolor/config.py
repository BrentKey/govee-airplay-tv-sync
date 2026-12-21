"""Settings, stored as JSON in ~/Library/Application Support/GoveeColor/config.json.

Set GOVEECOLOR_CONFIG=/path/to/config.json to use a different file.
"""

import copy
import json
import os
import threading

APP_NAME = "GoveeColor"
SUPPORT_DIR = os.path.expanduser(f"~/Library/Application Support/{APP_NAME}")
CONFIG_PATH = os.environ.get("GOVEECOLOR_CONFIG") or os.path.join(SUPPORT_DIR, "config.json")

DEFAULT_CONFIG = {
    # ---- what the lights are doing ----
    "mode": "sync",             # "off" | "sync" (follow the TV) | "color" | "effect"
    "color": [255, 147, 41],    # solid color for "color" mode (and Breathe effect)
    "effect": "aurora",         # see goveecolor/effects.py
    "effect_speed": 1.0,        # 0.2 (slow) .. 3 (fast)

    # ---- look ----
    "brightness": 1.0,          # 0..1
    "saturation": 1.25,         # sync mode: >1 punches up colors (screen averages look washed out)
    "gamma": 1.6,               # sync mode: >1 darkens midtones; LEDs look too bright otherwise
    "white_balance": [1.0, 1.0, 1.0],  # R, G, B multipliers so LED colors match the screen
    "smooth_time": 0.4,         # seconds to (mostly) settle on a new color; higher = calmer
    "fade_out_time": 1.5,       # sync: seconds for zones getting DARKER (slow fade into dark scenes)
    "max_brightness_change": 1.5,  # sync: max brightness change per second (1 = full range); 0 = off
    "spike_filter": 0.4,        # sync: damp one-frame flashes (0 = off, 0.7 = strong)
    "dark_boost": 3.0,          # sync: lift dark shows up to this many times (1 = off)
    "min_glow": 0.06,           # sync: dark scenes keep at least this much light (0..0.3), in the scene's hue
    "blur": 0.15,               # blend neighbouring areas: 0 = sharp, 1 = whole strip one color

    # ---- screen sync ----
    "display": "",              # display name (e.g. "Living Room"); blank = first non-main display
    "delay_ms": 0,              # hold colors back to match AirPlay's lag to the TV
    "edge_depth": 0.12,         # how far into the picture (fraction) each edge zone looks
    "skip_letterbox": True,     # ignore black bars on widescreen movies
    "fps": 30,

    # ---- room lights (Cync color bulbs over Bluetooth; see goveecolor/room.py) ----
    "room_mode": "none",        # none (leave alone) | off | color | effect, or following the TV:
                                # scene | mood | left | contrast | match | dim
    "room_last": "color",       # the mode On goes back to
    "room_color": {"white": 30},         # "color" mode: [r, g, b] or {"white": 1 warm .. 100 cool}
    "room_color_center": {"white": 30},  # the same, for the center bulb
    "room_effect": "cycle",     # "effect" mode; see goveecolor/effects.py
    "room_effect_speed": 1.0,
    "room_center": "same",      # center bulb in other modes: same | second | opposite | warm
    "room_center_name": "center",  # which bulb that is: any with this in its Cync name
    "room_brightness": 0.35,    # 0..1
    "room_scene_hold": 45,      # "scene" mode: change at most this often, in seconds
    "room_scene_softness": 0.25,  # "scene" mode: 0 = the scene's full color .. 1 = soft white
    "room_fade": 2.0,           # seconds to (mostly) settle on a new color
    "room_after": "white",      # when there is nothing to follow, or on quitting: white | off | keep
    "room_updates_per_sec": 2,  # lower it if the bulbs fall behind
    "room_addresses": {},       # filled in by Finish Lamp Setup, if it's needed

    # ---- strip layout (LEDs per side, in the order the strip runs) ----
    "layout": {
        "start": "bottom-left",  # where the strip begins: bottom-left|bottom-right|top-left|top-right
        "clockwise": True,       # direction it runs, seen from the FRONT of the TV
        "left": 18,
        "top": 36,
        "right": 18,
        "bottom": 36,
    },

    # ---- connection ----
    "transport": "ble",         # "ble" (Bluetooth) or "lan" (models with "LAN Control" in the app)
    "ble_name": "",             # Bluetooth name/address; blank = first Govee light found
    "ble_segments": 15,         # sections the light exposes over Bluetooth (H6199: 15)
    "ble_color_mode": "segments",  # "segments" (per-section) | "02" | "0d" (whole strip one color)
    "ble_packets_per_sec": 40,  # Bluetooth send budget; lower it if the light stutters
    "ble_group_tolerance": 18,  # sections within this color distance share one packet (less when dim)
    "device_ip": "",            # LAN only
    "gradient": True,           # LAN only: let the strip blend between zones
}

_lock = threading.Lock()


def _merge(base, user):
    out = copy.deepcopy(base)
    for k, v in user.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = {**out[k], **v}
        else:
            out[k] = v
    return out


OBSOLETE_KEYS = ("smoothing", "min_level")  # replaced by smooth_time / min_glow in 0.2


def load_config(path=None):
    path = path or CONFIG_PATH
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if os.path.exists(path):
        with open(path) as f:
            cfg = _merge(cfg, json.load(f))
    for key in OBSOLETE_KEYS:
        cfg.pop(key, None)
    return cfg


def save_config(cfg, path=None):
    path = path or CONFIG_PATH
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with _lock:
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(cfg, f, indent=2)
            f.write("\n")
        os.replace(tmp, path)


def migrate_legacy(legacy_path):
    """Copy settings from the old repo-local config.json the first time the new location is used."""
    if os.path.exists(CONFIG_PATH) or not os.path.exists(legacy_path):
        return False
    with open(legacy_path) as f:
        old = json.load(f)
    save_config(_merge(DEFAULT_CONFIG, old))
    return True
