<p align="center">
  <img src="assets/icon.png" width="128" alt="GoveeColor icon">
</p>

<h1 align="center">GoveeColor</h1>

<p align="center">
  Ambient TV lighting for Govee light strips, driven by your Mac.<br>
  No camera. No cloud. A menu bar app that reads the edges of what's playing and paints your lights to match.
</p>

---

Govee's TV backlight kits use a camera pointed at the screen to pick colors, which is hard to
calibrate and often wrong. GoveeColor skips the camera: if your Mac sends video to the TV
(e.g. AirPlay to an Apple TV as an extended display), it already knows exactly what's on screen.
It reads the edges of that display about 30 times a second and sends matching colors straight to
the light strip behind the TV over Bluetooth, while you keep using your Mac's own screen normally.

- **Sync with TV:** samples the edges of the TV display ~30 times a second and streams the colors to the strip
- **Solid colors:** candlelight, warm/soft/cool white, a palette of colors, or any custom color
- **Effects:** Aurora, Ocean, Sunset, Fireplace, Rainbow, Color Cycle, Breathe
- **Live controls** in the menu: brightness, smoothness, blur, saturation, sync delay, effect speed
- **Talks to the light directly** over Bluetooth (or LAN for models with "LAN Control")
- Handles widescreen black bars, reconnects on its own, turns the strip off when you quit mid-sync

## How it works

```
Mac ──AirPlay (extended display)──▶ Apple TV ──HDMI──▶ TV
 │
 └─ ScreenCaptureKit: a tiny 160px-wide copy of the TV display, 30 fps (scaled on the GPU)
      → per-LED edge zones (black bars trimmed, with hysteresis so the crop doesn't flicker)
      → dark scene boost → spike filter → saturation / gamma → sync delay → minimum glow
      → blur → smoothing (slow fade-out, brightness speed limit)
      → Bluetooth LE: one packet per group of same-colored segments ──▶ Govee light
        (or LAN: UDP "razer" per-segment frames)
```

The strip is modeled at LED resolution (e.g. 18 + 36 + 18 + 36 LEDs) and averaged down to the
segments the light accepts (15 on the H6199 over Bluetooth). Bluetooth packets set one color on a
group of segments, so each frame sends only what changed, biggest changes first.

## What you need

| | |
|---|---|
| **Mac** | macOS 13 (Ventura) or later with Bluetooth. Apple silicon or Intel. Developed on macOS 15 (Sequoia). |
| **Govee light** | A Govee TV backlight / LED strip that can be controlled over Bluetooth. Tested with the **H6199** (DreamView T1 TV Backlight). The kit's camera isn't used and can stay unplugged. Other models: see [Devices](#devices). |
| **TV connection** | The TV must be showing a **display of your Mac**. Any of these work: AirPlay to an **Apple TV** (what this was built for), AirPlay to a smart TV that supports AirPlay, or an **HDMI cable** from the Mac. Use it as a *separate* (extended) display so your Mac screen stays free. |
| **What you play** | Anything the Mac shows on that display: VLC, IINA, QuickTime, YouTube in a browser, games, etc. |
| **To build** | Python 3.10 or newer (tested with 3.14). macOS doesn't include a recent Python: install one from [python.org](https://www.python.org/downloads/macos/) or with `brew install python`. |

### What it can't sync

- **Apps running on the Apple TV / smart TV itself** (its own Netflix, YouTube, etc. apps). The Mac never sees that video; only what your Mac sends to the TV can be synced.
- **Copy-protected streams played on the Mac** (Netflix, Disney+, Apple TV+, etc.). macOS blacks these out in screen captures, so the lights would go dark. Use a solid color or an effect for those.

### Setting up AirPlay as a separate display

1. Click **Control Center** in the Mac's menu bar → **Screen Mirroring** → pick your Apple TV.
2. Choose **Use As Separate Display** (or, in System Settings → Displays, set the Apple TV display
   to **Extended display** rather than mirroring).
3. Drag your video player window onto the TV display and make it full screen there.

## Install

```bash
git clone -b cync-room-lights https://github.com/BrentKey/govee-airplay-tv-sync.git
cd govee-airplay-tv-sync
./scripts/create_signing_cert.sh      # once: a local signing certificate (see below)
./scripts/build_app.sh --install      # builds dist/GoveeColor.app and copies it to /Applications
open /Applications/GoveeColor.app
```

The build script makes its own virtualenv (`.build-venv`), installs the dependencies and
[py2app](https://py2app.readthedocs.io), builds the app and signs it.

**Why the signing certificate:** macOS remembers Bluetooth and Screen Recording permissions per
code signature. `create_signing_cert.sh` adds a self-signed "GoveeColor Local Signing" certificate
to your login keychain (it changes no trust settings), and every build is signed with it, so
rebuilding keeps your permissions. Without it, builds are signed ad-hoc and each rebuild asks again.

### First launch

1. **Close the Govee Home app on your phone.** The light accepts one Bluetooth connection at a time.
   GoveeColor finds the light on its own; there's nothing to pair in System Settings.
2. Allow **Bluetooth** when macOS asks.
3. Choose **Sync with TV**. macOS asks for **Screen & System Audio Recording**: allow it in
   System Settings, then quit and reopen GoveeColor (macOS requires a relaunch).
4. Look for the TV icon in the menu bar. The first line of the menu shows the connection status.

Turn on **Launch at Login** in the menu to have it start with your Mac.

## The menu

| Item | What it does |
|---|---|
| **Sync with TV** | Follow the TV display's edges. |
| **Solid Color** | Presets, or **Custom Color...** for the macOS color picker (live preview as you drag). |
| **Effects** | Ambient animations. **Speed** slider at the bottom. **Breathe** pulses your current solid color. |
| **Off** | Turns the strip off. |
| **Brightness** | Overall brightness for every mode. |
| **Smoothness** | Seconds to settle on a new color (0.05–3 s). Higher = calmer. |
| **Blur** | Blends neighboring areas. 0% = sharp regions, 100% = the whole strip one color. |
| **Sync Settings → Saturation** | Punch up (or tone down) colors taken from the screen. |
| **Sync Settings → Delay** | AirPlay shows video a little after the Mac does. If the lights change *before* the TV, raise this (100–300 ms is typical). |
| **Sync Settings → Dark Scene Boost** | Brightens shows that are dark at the edges of the picture, so they don't sit at Minimum Glow in dull colors. Far left = off. |
| **Sync Settings → Minimum Glow** | Dark scenes keep this much light, in the colors the scene recently had, instead of going black. |
| **Sync Settings → Dark Fade** | How slowly lights fade when the picture gets darker, so bright-to-dark cuts aren't jarring. |
| **Sync Settings → Brightness Speed Limit** | Caps how fast brightness can change, so flashes and strobing can't make the lights flicker. Lower = calmer; far right = off. |
| **Sync Settings → Sample Area** | How far into the picture each zone looks. Wider = calmer, more averaged colors. |
| **Sync Settings → Ignore Black Bars** | Skips letterbox/pillarbox bars so the top and bottom lights aren't dark during widescreen movies. |
| **Sync Settings → TV Display** | Which display to follow. Automatic = the first non-built-in display. |
| **Reconnect Light** | Drop and re-open the Bluetooth connection. |
| **Open Settings File** | Opens `config.json` for the settings that aren't in the menu. |

Settings are saved to `~/Library/Application Support/GoveeColor/config.json` and the app resumes
the last mode on launch.

## Tuning the sync look

Every frame (about 30 times a second) goes through the same steps, and each slider controls one
of them:

1. **Sample Area** decides which part of the picture is read.
2. **Blur** blends neighbouring areas together.
3. **Smoothness**, **Dark Fade** and **Brightness Speed Limit** decide how fast the lights move
   toward the new colors.

The picture is read as one zone per LED and then averaged down to the sections your light
accepts. The H6199 takes **15 sections** over Bluetooth, about 7 LEDs each. Keep that in mind for
Blur below.

### Sample Area: how far into the picture it looks

Each zone takes the average color of a strip of picture right next to it, at the screen edge.
Sample Area sets how deep that strip goes. The default, 12%, means each zone averages the outer
12% of the picture beside it.

- **Smaller** (about 6–8%): matches what's at the very edge, but jumps more. A small object
  passing the edge can change the color.
- **Larger** (about 18–25%): pulls in more of the picture, so it's calmer and shows more of the
  overall mood, but is less tied to that side of the screen.

### Blur: how much neighbouring areas blend

Each zone is mixed with its neighbours around the frame, with closer neighbours counting more.
**0** keeps every area separate, and **100%** makes the whole strip one averaged color.

The slider is curved to give fine control at the low end. Because each light section already
averages several LEDs, low values (below about 40%) make little visible difference on lights with
few sections, such as the H6199. At **50–70%**, colors flow softly around the TV; for example, a
bright left side bleeds into the top. Raise it if the separate sections look blocky or busy.

### Smoothness: how quickly colors catch up

When the picture changes, the lights glide to the new color instead of jumping. The value is in
seconds. At **0.4 s** (the default), a change is about two-thirds done after 0.4 s and nearly
finished after about 0.9 s.

- **Lower** (0.1–0.2 s): snappy and closely tied to the action, but can look flickery.
- **Higher** (1–3 s): calm and ambient, but scene cuts lag behind.

Smoothness applies to every change, both color and brightness.

### Brightness Speed Limit: stops strobing

This is a hard cap on how fast **brightness** can change, separate from color. At the default
(1.5), a section can go from fully dark to full brightness in no less than about two-thirds of a
second, however sudden the change on screen.

It exists because smoothing alone doesn't stop strobing. With low Smoothness, lightning, gunfire
or a flash to white would still flash the lights. The speed limit flattens those flashes and
still lets color changes stay quick. Lower it (0.5–1) for very gentle lights in action movies.
The far right turns it off.

### Dark scenes: Dark Scene Boost, Dark Fade and Minimum Glow

- **Dark Scene Boost** works like a camera's auto exposure. When a show is dark at the edges of
  the picture, as moody dramas often are, it brightens it by up to the amount set (default 3x)
  before anything else. It changes over several seconds, so it follows the show rather than
  each shot, and backs off within a second when a bright scene starts. Bright shows aren't
  affected.
- **Dark Fade** sets a separate, slower time (default 1.5 s) used only when an area is getting
  *darker*. A cut to a dark scene eases down instead of snapping off. Brightening still uses
  Smoothness.
- **Minimum Glow** means dark scenes never go fully off. Areas keep a dim glow in the color the
  scene recently had, instead of going black or grey. Areas that are nearly black blend
  toward that recent color, rather than switching to it.

### Where to start

| If it looks... | Try |
|---|---|
| Too twitchy or flashy | Smoothness 0.6–0.8 s, or Brightness Speed Limit about 1 |
| Laggy, behind the action | Smoothness about 0.2 s, and keep the speed limit on |
| Blocky or busy | Blur about 50%, or Sample Area 18–20% |
| Colors don't match that side of the screen | Sample Area about 8%, less Blur |
| Dull or too dark in dark shows | More Dark Scene Boost |
| Too dark in night scenes | More Minimum Glow, a longer Dark Fade |
| Changing before the picture does | More Delay |

Every slider takes effect immediately, so it's easiest to tune with a video playing.

## Room lights (Cync bulbs)

Optional: Cync (C by GE) full-color bulbs elsewhere in the room, used **with or without** the TV
lights. Your Mac controls them **over Bluetooth**, so they don't need Wi-Fi or a hub. Tested with
Cync Direct Connect full-color A19 bulbs. Newer models that use a different mesh won't work.

### Set up

1. Turn the bulbs on and close the Cync app on your phone.
2. In the Terminal app, run `./scripts/cync_bluetooth_test.sh` (needs Python 3.13 or newer). Sign
   in to Cync once, with internet, to fetch the bulbs' Bluetooth keys. Your password isn't saved;
   the keys go in `~/Library/Application Support/GoveeColor/cync.json`. The script then tests the
   bulbs. Run it with `--forget` to delete the keys.
3. Pick something in the menu's **Room Lights** section. If its status says *Finish Lamp Setup*,
   choose that in **Room Settings** and answer the color questions. The answers are remembered.

### Menu

| Item | What it does |
|---|---|
| **On / Off** | Just the room lights. On goes back to whatever they were last doing. |
| **Follow the TV** | See below. Works even when the TV lights are off. |
| **Solid Color** | **All Bulbs**, or **Left & Right** and **Center** separately. |
| **Changing Colors** | Slow color effects. |
| **Room Brightness** | Separate from the TV lights' brightness. |
| **Room Settings** | Fade time, the center bulb, and what happens when the TV stops or you quit. |
| **Everything Off** | TV lights and room lights. |

**Follow the TV** has six styles:

- **Scene Mood:** one calm look per scene, in a softer version of its main color. It ignores cuts
  and flashes, changes only when the picture's overall color really shifts, and keeps its
  brightness nearly steady. The slider sets the shortest time between changes.
- **Whole Picture:** drifts slowly to the picture's main color.
- **Left Edge of the Picture:** for a lamp to the left of the TV.
- **Opposite Colors:** the opposite of the main color.
- **Match the TV Lights:** whatever the TV lights are doing, at their brightness.
- **Dim While the TV Is On:** a dim, warm color.

**Center Bulb** (in Room Settings) applies to any bulb with "center" in its Cync name. While
following the TV or changing colors, it can match the others, show the opposite color, or stay
warm. **A Second Color When It Fits** gives it the picture's second color when there clearly is
one, and otherwise matches the others.

**Fade** sets how gradually the bulbs change. Raise it if that's distracting. It doesn't affect
**Scene Mood**, which always changes slowly, or **Match the TV Lights**, which always keeps up.

To use the Cync app instead, choose **Room Settings > Let the Cync App Control It**.

## Setting up your strip

The defaults match an H6199 behind a TV: the strip starts at the **bottom-left** corner (seen from
the front), runs up the left side, across the top, down the right side and back along the bottom,
with 18 / 36 / 18 / 36 LEDs per side. For another strip, count the LEDs on each side, note the
corner where the strip's cable starts and which way it runs, and edit `layout` in the settings
file (**Open Settings File** in the menu):

```json
"layout": { "start": "bottom-left", "clockwise": true, "left": 18, "top": 36, "right": 18, "bottom": 36 }
```

Then check it with the command-line tools below (`sides` paints each side its own color).

## Command-line tools

Run these from the repo with any Python environment that has `requirements.txt` installed:

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m goveecolor discover    # find your light, save it to the settings
.venv/bin/python -m goveecolor test        # check which color commands your light accepts
.venv/bin/python -m goveecolor sides       # left/top/right/bottom = red/green/blue/magenta
.venv/bin/python -m goveecolor map         # segments in 4 repeating colors, to count them
.venv/bin/python -m goveecolor swatches    # reference colors, to tune white_balance
.venv/bin/python -m goveecolor displays    # list displays
.venv/bin/python -m goveecolor run         # run without the menu bar (Ctrl-C to stop)
.venv/bin/python -m goveecolor preview     # sync without a light; colors print in the terminal
.venv/bin/python app.py                    # run the menu bar app from source
```

When run from a terminal, the *terminal app* needs the Bluetooth and Screen Recording permissions.

## Settings reference

Everything in `config.json` (the menu covers the common ones):

| Key | Default | Meaning |
|---|---|---|
| `mode` | `"sync"` | `sync`, `color`, `effect` or `off` |
| `color` | warm white | Solid color as `[R, G, B]` |
| `effect` / `effect_speed` | `aurora` / `1.0` | Effect name and speed multiplier |
| `brightness` | `1.0` | 0 to 1 |
| `smooth_time` | `0.4` | Seconds to settle on a new color |
| `fade_out_time` | `1.5` | Sync: seconds for zones getting darker |
| `max_brightness_change` | `1.5` | Sync: max brightness change per second (1 = full range); 0 = off |
| `spike_filter` | `0.4` | Sync: damp one-frame flashes (0 = off, 0.7 = strong) |
| `dark_boost` | `3.0` | Sync: brighten dark shows by up to this many times (1 = off) |
| `min_glow` | `0.06` | Sync: minimum light in dark scenes (0 to 0.3), in the scene's recent hue |
| `blur` | `0.15` | 0 (sharp) to 1 (one color) |
| `saturation` | `1.25` | Sync: color boost |
| `gamma` | `1.6` | Sync: higher = darker midtones (LEDs otherwise look too bright) |
| `white_balance` | `[1, 1, 1]` | R/G/B multipliers so LED colors match the screen (lower G if orange looks yellow) |
| `delay_ms` | `0` | Sync: hold colors back to line up with AirPlay's latency |
| `edge_depth` | `0.12` | Sync: fraction of the picture each edge zone samples |
| `skip_letterbox` | `true` | Sync: ignore black bars |
| `display` | `""` | Display name to follow; blank = first non-main display |
| `layout` | see above | Strip start corner, direction and LEDs per side |
| `transport` | `"ble"` | `ble` or `lan` |
| `ble_name` | `""` | Bluetooth name/address of the light; blank = first Govee light found |
| `ble_segments` | `15` | Segments the light accepts over Bluetooth |
| `ble_color_mode` | `"segments"` | `segments` (per-segment), or `02` / `0d` for single-color-only models |
| `ble_packets_per_sec` | `40` | Bluetooth send budget; lower if the light stutters |
| `ble_group_tolerance` | `18` | Segments with colors this close share one packet (less for dim colors) |
| `device_ip` | `""` | LAN: the light's IP (`discover` fills it in) |

## Troubleshooting

| Problem | Fix |
|---|---|
| *Light not found* | Fully close the Govee phone app (it holds the Bluetooth link). Stay within ~10 m. Try **Reconnect Light**. |
| *Screen Recording permission needed* | System Settings → Privacy & Security → Screen & System Audio Recording → enable GoveeColor, then quit and reopen it. |
| Permission is on but the app still asks | The toggle belongs to a build with a different signature (e.g. ad-hoc builds, or before you created the signing certificate). Quit GoveeColor, run `tccutil reset ScreenCapture io.github.goveecolor`, reopen it and allow again. |
| *TV display isn't connected* | Start AirPlay to the Apple TV and pick **Use as Separate Display**. |
| Lights go black with streaming services | macOS hides DRM-protected video from capture. Use a solid color or an effect. |
| Lights run ahead of the picture | Raise **Delay** in Sync Settings. |
| Flickery or too busy in fast scenes | See [Tuning the sync look](#tuning-the-sync-look). Raise **Smoothness**, lower **Brightness Speed Limit**, raise **Blur**, or pick a wider **Sample Area**. |
| Lights go dark in night scenes | Raise **Minimum Glow** and/or **Dark Fade**. |
| Dull, brownish colors in dark shows | Raise **Dark Scene Boost**. |
| Colors are a bit off | Run `python -m goveecolor swatches` and adjust `white_balance`. |

## Devices

| Model | Status |
|---|---|
| H6199 (DreamView T1) | Tested over Bluetooth: 15 segments, `segments` color mode |
| Other Govee TV backlights and RGBIC strips | Likely to work if they use the same Bluetooth protocol, which many recent Govee lights do. Run `python -m goveecolor test`: if steps 3–5 change the lights, it works. Set `ble_segments` to your light's segment count. Reports welcome! |
| Older single-color Govee strips | May work in whole-strip mode (`"ble_color_mode": "02"` or `"0d"`), all LEDs one color. |
| Models with **LAN Control** in the Govee app | Supported via `"transport": "lan"` (per-segment "razer" protocol over Wi-Fi); less tested. |

If you try another model, please open an issue with the model number and what `test` showed.

Protocol notes are in [docs/PROTOCOL.md](docs/PROTOCOL.md).

## Credits

The smoothing, flash limiting, minimum glow and black-bar hysteresis are modeled on ideas from
[Hyperion.ng](https://github.com/hyperion-project/hyperion.ng) and
[HyperHDR](https://github.com/awawa-dev/HyperHDR). The Govee protocols are undocumented and were reverse-engineered by the community. This project
leans on the work of [homebridge-govee](https://github.com/homebridge-plugins/homebridge-govee),
[lasswellt/govee-homeassistant](https://github.com/lasswellt/govee-homeassistant),
[LumiSync](https://github.com/Minlor/LumiSync) and the OpenRGB Govee effort.

Cync Bluetooth control builds on [cync2mqtt](https://github.com/juanboro/cync2mqtt),
[python-dimond](https://github.com/google/python-dimond) and
[python-laurel](https://github.com/google/python-laurel) (Apache 2.0; see `goveecolor/cync.py`).

GoveeColor is an independent project and is not affiliated with or endorsed by Govee or Cync. It uses
unofficial, reverse-engineered protocols; use it at your own risk.

## License

[MIT](LICENSE)
