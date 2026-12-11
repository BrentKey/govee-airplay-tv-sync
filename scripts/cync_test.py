"""Test whether Cync lights can be controlled from this Mac, and how quickly.

Run with ./scripts/cync_test.sh. Nothing is saved: not the password, not the sign-in token.

Every network wait here has a timeout because pycync itself waits forever when no light
answers (for example, when every Cync device is Bluetooth-only).
"""

import asyncio
import colorsys
import getpass
import hashlib
import json
import logging
import ssl
import sys
import termios
import time

import aiohttp
import pycync.tcp.tcp_manager as tcp
from pycync import Auth, Cync, CyncLight, User
from pycync.const import GE_CORP_ID, REST_API_BASE_URL
from pycync.devices.capabilities import CyncCapability as Cap
from pycync.exceptions import CyncError

# Cync's control server uses an expired certificate for the wrong name (*.xlink.cloud, the
# company that runs it), so normal verification always fails and pycync silently turns it off.
# Instead, only talk to a server presenting this exact certificate (seen December 2026).
CERT_SHA256 = "86b739ef2ba4029b75a933560d4f8697063bcd0d16608eaed02e7286e3ebcf78"

TIMEOUT = 25
RATES = [1, 2, 4]  # color changes per second; Room Mood needs about 1
_cert_mismatch = False


class Stop(Exception):
    """A problem with a message meant for the user."""


_original_log_in = tcp.CyncTcpProtocol._log_in


def _pinned_log_in(self):
    """Check the certificate before sending the sign-in token."""
    global _cert_mismatch
    cert = self._transport.get_extra_info("ssl_object").getpeercert(binary_form=True)
    if hashlib.sha256(cert).hexdigest() != CERT_SHA256:
        _cert_mismatch = True
        self._transport.abort()
        return
    _original_log_in(self)


tcp.CyncTcpProtocol._log_in = _pinned_log_in


async def ask(prompt, flush=False):
    """input() that Ctrl-C can interrupt and that doesn't block the Cync connection."""
    if flush and sys.stdin.isatty():  # drop Enter presses from before the question
        termios.tcflush(sys.stdin, termios.TCIFLUSH)
    print(prompt, end="", flush=True)
    loop = asyncio.get_running_loop()
    done = loop.create_future()
    loop.add_reader(sys.stdin, lambda: done.done() or done.set_result(sys.stdin.readline()))
    try:
        line = await done
    finally:
        loop.remove_reader(sys.stdin)
    if not line:
        raise Stop("Input ended.")
    return line.strip()


async def yes(prompt):
    return (await ask(prompt + " [y/n] ")).lower().startswith("y")


async def wait_until(test, seconds):
    end = time.monotonic() + seconds
    while not test():
        if time.monotonic() > end or _cert_mismatch:
            return False
        await asyncio.sleep(0.2)
    return True


async def post(session, path, **fields):
    """POST to Cync's sign-in API. Returns (ok, reply, reason); never prints what was sent."""
    body = json.dumps({"corp_id": GE_CORP_ID, **fields})
    async with session.post(f"{REST_API_BASE_URL}/v2/{path}", data=body) as resp:
        try:
            reply = await resp.json(content_type=None) or {}
        except ValueError:
            reply = {}
        if resp.status == 200:
            return True, reply, ""
        error = reply.get("error", {}) if isinstance(reply, dict) else {}
        reason = f"{error.get('msg', 'no reason given')} (code {error.get('code', '?')}, HTTP {resp.status})"
        return False, reply, reason


async def sign_in(session, email, password):
    """Like pycync's Auth.login, but shows Cync's reason. pycync treats any refusal, wrong
    passwords included, as "needs an emailed code"."""
    ok, info, reason = await post(session, "user_auth", email=email, password=password)
    if not ok:
        print(f"Cync's first answer: {reason}")
        if "length" in reason:
            raise Stop("That password isn't a length Cync allows, so it can't be your Cync password.")
        sent, _, why = await post(session, "two_factor/email/verifycode", email=email, local_lang="en-us")
        if not sent:
            raise Stop(f"Cync wouldn't email a code: {why}")
        for tries_left in (1, 0):
            code = await ask("Enter the newest code Cync emailed you: ")
            code = "".join(c for c in code if c.isalnum())
            ok, info, reason = await post(session, "user_auth/two_factor", email=email, password=password,
                                          two_factor=code, resource=1)
            if ok:
                break
            print(f"Cync refused it: {reason}")
            if not tries_left or "password" in reason.lower():
                raise Stop("Sign-in didn't work. Nothing was saved.")
    user = User(info["access_token"], info["refresh_token"], info["authorize"], info["user_id"],
                expire_in=info["expire_in"])
    return Auth(session, user=user)


def has(light, cap):
    return light.supports_capability(cap)


class Session:
    def __init__(self, cync):
        self.cync = cync
        self.client = cync._command_client
        self.manager = self.client._tcp_manager
        self.state = {}     # unique_id -> (is_on, brightness, color_mode, rgb), as first reported
        cync.set_update_callback(self._on_update)

    def _on_update(self, devices):
        for uid, d in devices.items():
            if isinstance(d, CyncLight):
                self.state.setdefault(uid, (d._is_on, d._brightness, d._color_temp, d._rgb))

    async def connect(self):
        print("Connecting to your lights...")
        ok = await wait_until(lambda: self.manager._login_acknowledged, TIMEOUT)
        if _cert_mismatch:
            raise Stop("Cync's server identity isn't the one expected, so the test stopped before "
                       "sending your sign-in token.\nCync may have renewed its certificate; "
                       "if so, CERT_SHA256 in this script needs updating.")
        if not ok:
            raise Stop("Signed in, but Cync's control server didn't respond. Close the Cync phone "
                       "app completely and try again.")
        await wait_until(lambda: any(d.wifi_connected for d in self.cync.get_devices()), TIMEOUT)
        await asyncio.sleep(3)  # let slower devices answer too
        hubs = []
        for home in self.cync.get_homes():
            hub = self.hub(home)
            if hub:
                hubs.append(hub)
        for hub in hubs:
            await asyncio.wait_for(self.manager.update_mesh_devices([hub]), 5)
        if hubs:
            await asyncio.sleep(4)

    def hub(self, home):
        return next((d for d in home.get_flattened_device_list()
                     if d.wifi_connected and has(d, Cap.CAN_ACT_AS_WIFI_PROXY)), None)

    def reachable_homes(self):
        return {h.home_id for h in self.cync.get_homes() if self.hub(h)}

    async def send(self, action):
        if not self.manager._login_acknowledged:
            raise Stop("The connection to Cync dropped. Is the Cync app open on your phone?")
        await asyncio.wait_for(action, 5)

    async def rgb(self, lights, color):
        for light in lights:
            await self.send(light.set_rgb(color))

    async def restore(self, lights):
        for light in lights:
            saved = self.state.get(light.unique_id)
            if not saved:
                continue
            is_on, brightness, mode, rgb = saved
            await self.send(light.turn_on())
            if mode == 254 and has(light, Cap.RGB_COLOR):
                await self.send(light.set_rgb(rgb))
            elif 1 <= mode <= 100 and has(light, Cap.CCT_COLOR):
                await self.send(light.set_color_temp(mode))
            if 1 <= brightness <= 100 and has(light, Cap.DIMMING):
                await self.send(light.set_brightness(brightness))
            if not is_on:
                await asyncio.sleep(0.5)
                await self.send(light.turn_off())
        await asyncio.sleep(1)


def list_lights(s):
    devices = s.cync.get_devices()
    lights = [d for d in devices if isinstance(d, CyncLight)]
    homes = s.reachable_homes()
    print(f"\nFound {len(devices)} Cync device(s), {len(lights)} of them lights:\n")
    for i, d in enumerate(lights, 1):
        kind = ("full color" if has(d, Cap.RGB_COLOR) else
                "white only" if has(d, Cap.DIMMING) else "unknown type")
        how = ("Wi-Fi" if d.wifi_connected else
               "through a Wi-Fi bridge" if d.parent_home_id in homes else "NOT REACHABLE")
        seen = "" if d.unique_id in s.state or how == "NOT REACHABLE" else ", hasn't reported (off at the switch?)"
        print(f"  {i:2}. {d.name}: {kind}, {how}{seen}   [type {d.device_type_id}]")
    if not lights:
        raise Stop("No lights that pycync recognizes are on this account.")
    if not homes:
        raise Stop("\nRESULT: none of your Cync devices answered over Wi-Fi. They're either offline, "
                   "switched off,\nor all Bluetooth-only (which would need one Wi-Fi Cync device "
                   "as a bridge).")
    return lights, [d for d in lights if d.parent_home_id in homes]


async def choose(all_lights, usable):
    while True:
        text = await ask("\nWhich numbers are the corner lights? (for example 1 or 1,2; Enter to quit): ")
        if not text:
            return []
        try:
            picks = sorted({int(t) for t in text.replace(",", " ").split()})
            if picks[0] < 1:
                raise ValueError
            chosen = [all_lights[p - 1] for p in picks]
        except (ValueError, IndexError):
            print("Please type numbers from the list.")
            continue
        bad = [d.name for d in chosen if d not in usable]
        if bad:
            print("Can't reach: " + ", ".join(bad))
            continue
        return chosen


async def time_change(s, lights, color, name):
    """Seconds from sending a color to the person pressing Enter (includes their reaction)."""
    if sys.stdin.isatty():
        termios.tcflush(sys.stdin, termios.TCIFLUSH)
    start = time.monotonic()
    await s.rgb(lights, color)
    await ask(f"    Press Enter the moment they turn {name}... ")
    return time.monotonic() - start


async def dim_test(s, lights):
    print("\nThese lights don't all do color, so this only tests dimming: low, full, low.")
    for level in (15, 100, 15):
        for light in lights:
            await s.send(light.set_brightness(level))
        await asyncio.sleep(3)
    ok = await yes("Did the lights dim and brighten?")
    print("\nRESULT: " + ("dimming works, so Movie Dim is possible. Color modes aren't."
                          if ok else "they didn't respond."))


async def color_test(s, lights):
    print("\n1. Basic colors: red, green, blue.")
    for name, color in (("red", (255, 0, 0)), ("green", (0, 255, 0)), ("blue", (0, 0, 255))):
        print(f"   {name}")
        await s.rgb(lights, color)
        await asyncio.sleep(3)
    if not await yes("Did they show all three colors?"):
        print("\nRESULT: the lights were found, but color control didn't work.")
        return

    print("\n2. Delay for a single change.")
    await s.rgb(lights, (255, 0, 0))
    await asyncio.sleep(3)
    base = await time_change(s, lights, (0, 0, 255), "BLUE")
    print(f"    {base:.1f}s, including your reaction time")

    print("\n3. Faster changes. The color drifts, then turns BLUE.")
    best, results = None, []
    for rate in RATES:
        print(f"\n   {rate} change(s) a second, for 6 seconds...")
        n, start = 6 * rate, time.monotonic()
        for i in range(n):  # red to green: a gentle drift that never looks like the final blue
            hue = (i / max(n - 1, 1)) / 3
            await s.rgb(lights, tuple(int(v * 255) for v in colorsys.hsv_to_rgb(hue, 1, 1)))
            await asyncio.sleep(max(0, start + (i + 1) / rate - time.monotonic()))
        delay = await time_change(s, lights, (0, 0, 255), "BLUE")
        smooth = await yes("    Did it keep up without freezing or skipping?")
        results.append((rate, delay, smooth))
        if not smooth or delay > base + 1.0:
            break
        best = rate
        await asyncio.sleep(1)

    print("\nRESULT")
    print(f"  Lights tested:   {len(lights)}")
    print(f"  Single change:   {base:.1f}s")
    for rate, delay, smooth in results:
        print(f"  {rate}/second:        {delay:.1f}s after, {'kept up' if smooth else 'did not keep up'}")
    if best:
        print(f"  Fastest that worked: {best} change(s) a second. Room Mood should work.")
    else:
        print("  Couldn't keep up with 1 change a second. Slow fades or Movie Dim might still work.")


async def run(email, password):
    ctx = ssl.create_default_context()  # verification is replaced by the pinned check above
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as http:
        auth = await sign_in(http, email, password)  # normal, fully verified HTTPS
        cync = await Cync.create(auth, ctx, ctx)
        s, chosen = Session(cync), []
        try:
            await s.connect()
            everything, usable = list_lights(s)
            chosen = await choose(everything, usable)
            if not chosen:
                return
            unknown = [d.name for d in chosen if d.unique_id not in s.state]
            if unknown and not await yes("Couldn't read the current setting of " + ", ".join(unknown) +
                                         ", so it won't be put back afterward. Continue?"):
                chosen = []
                return
            for light in chosen:
                await s.send(light.turn_on())
            if all(has(d, Cap.RGB_COLOR) for d in chosen):
                await color_test(s, chosen)
            elif all(has(d, Cap.DIMMING) for d in chosen):
                await dim_test(s, chosen)
            else:
                print("\nRESULT: these lights don't support dimming or color through pycync.")
        finally:
            if chosen:
                try:
                    await s.restore(chosen)
                    print("\nPut the lights back how they were.")
                except Exception:
                    print("\nCouldn't put the lights back; set them in the Cync app.")
            try:
                await asyncio.wait_for(cync.shut_down(), 3)
            except Exception:
                pass


def main():
    if not sys.stdin.isatty():  # otherwise getpass would show the password
        sys.exit("Run this in a Terminal window.")
    logging.getLogger("pycync").setLevel(logging.CRITICAL)
    print("Cync light test\n\nClose the Cync app on your phone first (only one can connect at a time).\n"
          "Sign in with your Cync account. Nothing is saved, and the password won't show as you type.\n")
    try:
        email = input("Cync email: ").strip()
        password = getpass.getpass("Cync password: ")
        asyncio.run(run(email, password))
    except Stop as e:
        sys.exit(str(e))
    except (CyncError, aiohttp.ClientError, TimeoutError) as e:
        sys.exit(f"Couldn't talk to Cync ({type(e).__name__}). Check your internet connection and sign-in.")
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nStopped.")


if __name__ == "__main__":
    main()
