"""Test controlling Cync lights over Bluetooth, with no Wi-Fi involved.

Run with ./scripts/cync_bluetooth_test.sh. The first run signs in to Cync (needs internet) to
get the lights' Bluetooth keys, and saves those keys, never the password, to KEYS below,
readable only by you. After that no sign-in or internet is needed. --forget deletes them.
"""

import asyncio
import getpass
import json
import os
import sys

import aiohttp
from bleak import BleakClient, BleakScanner
from bleak.exc import BleakError
from pycync.const import REST_API_BASE_URL
from pycync.devices.capabilities import DEVICE_CAPABILITIES, CyncCapability as Cap
from pycync.exceptions import CyncError

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from goveecolor.cync import (BRIGHTNESS, COLOR, CONTROL, KEYS, NOTIFY, PAIR, POWER, VENDOR, aes,
                             is_status, login_key, possible_addresses, seal, unseal)
from cync_test import Stop, ask, color_test, sign_in, yes

# ------------------------------------------------------------------------- light keys ----

def save_keys(homes):
    os.makedirs(os.path.dirname(KEYS), exist_ok=True)
    fd = os.open(KEYS, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        os.fchmod(f.fileno(), 0o600)
        json.dump(homes, f, indent=2)


async def fetch_keys(email, password):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as http:
        auth = await sign_in(http, email, password)
        homes = []
        for home in await auth._send_user_request(
                f"{REST_API_BASE_URL}/v2/user/{auth.user.user_id}/subscribe/devices"):
            if home.get("source") != 5 or not home.get("access_key") or not home.get("mac"):
                continue
            info = await auth._send_user_request(
                f"{REST_API_BASE_URL}/v2/product/{home['product_id']}/device/{home['id']}/property")
            lights, macs = [], []
            for b in info.get("bulbsArray", []):
                macs += [b[k] for k in ("mac", "wifiMac") if isinstance(b.get(k), str)]
                caps = DEVICE_CAPABILITIES.get(b.get("deviceType"), ())
                if Cap.RGB_COLOR in caps and "deviceID" in b:
                    lights.append({"id": int(b["deviceID"]) % 1000, "name": b.get("displayName", "Light")})
            if lights:
                homes.append({"mesh": home["mac"], "key": str(home["access_key"]),
                              "lights": lights, "macs": macs})
    if not homes:
        raise Stop("No color lights with Bluetooth keys were found on this account.")
    save_keys(homes)
    return homes


# ------------------------------------------------------------------------- the lights ----

class Mesh:
    """One Bluetooth connection to any bulb, which relays commands to the others."""

    def __init__(self, home):
        self.home = home
        self.client = self.sk = self.addr = None
        self.count = int.from_bytes(os.urandom(2), "little") | 1
        self.packets, self.state, self.first = [], {}, {}
        self.guesses = []  # possible addresses, best first, when replies don't settle it

    async def connect(self):
        print("Looking for your lights over Bluetooth (10 seconds)...")
        found = await BleakScanner.discover(10, return_adv=True)
        mesh = self.home["mesh"].lower()
        candidates = []
        for dev, adv in found.values():
            name = (adv.local_name or dev.name or "").lower()
            if VENDOR in adv.manufacturer_data or (name and (name == mesh or mesh.startswith(name) and len(name) > 5)):
                candidates.append((adv.rssi, dev, adv.manufacturer_data.get(VENDOR, b"")))
        candidates.sort(key=lambda c: -c[0])
        print(f"Saw {len(found)} Bluetooth devices, {len(candidates)} that could be Cync.")
        if not candidates:
            raise Stop("\nRESULT: no Cync lights seen over Bluetooth. Check they're on, close the Cync "
                       "app on your\nphone, and move the Mac closer.")
        reasons = []
        for rssi, dev, data in candidates[:6]:
            why = await self._try(dev, data)
            if why is None:
                print(f"Connected (signal {rssi} dBm).")
                return
            reasons.append(f"signal {rssi} dBm: {why}")
            await self.close()
        raise Stop("\nRESULT: found possible Cync lights but couldn't control them:\n  " + "\n  ".join(reasons))

    async def _try(self, dev, data):
        """None if it worked, otherwise the reason."""
        self.sk = self.addr = None
        self.packets.clear()
        self.guesses = []
        try:
            async with asyncio.timeout(30):
                self.client = BleakClient(dev)
                await self.client.connect()
                if not all(self.client.services.get_characteristic(u) for u in (NOTIFY, CONTROL, PAIR)):
                    return "doesn't have the expected Cync Bluetooth controls"
                key, mine = login_key(self.home["mesh"], self.home["key"]), os.urandom(8)
                await self.client.write_gatt_char(
                    PAIR, b"\x0c" + mine + aes(mine.ljust(16, b"\0"), key)[:8], response=True)
                await asyncio.sleep(0.3)
                reply = bytes(await self.client.read_gatt_char(PAIR))
                if len(reply) < 9 or reply[0] != 0x0D:
                    return f"refused the key (answer {reply[:1].hex() or 'empty'})"
                self.sk = aes(key, mine + reply[1:9])
                try:
                    await self.client.start_notify(NOTIFY, self._on_notify)
                except BleakError:  # bulbs lack the setting macOS wants; updates may come anyway
                    pass
                await self.client.write_gatt_char(NOTIFY, b"\x01", response=True)
                advertised = [data[2:6] + b"\0\0"] if len(data) >= 6 else []
                options = possible_addresses(self.home["macs"], advertised)
                for _ in range(16):
                    await asyncio.sleep(0.25)
                    if not self.client.is_connected:
                        return "accepted the key, then disconnected"
                    try:  # updates may only be available by asking
                        self._on_notify(None, await self.client.read_gatt_char(NOTIFY))
                    except BleakError:
                        pass
                    for addr in options:
                        if any(is_status(unseal(self.sk, addr, p)) for p in self.packets):
                            self.addr = addr
                            for p in self.packets:
                                self._read_status(p)
                            await asyncio.sleep(1.5)
                            return None
                # No readable replies. Only the first four address bytes matter for sending.
                adv = advertised[0][:4] if advertised else None
                unique = list({o[:4]: o for o in options}.values())
                self.guesses = sorted(unique, key=lambda o: o[:4] != adv)
                return None
        except TimeoutError:
            return "timed out"
        except (BleakError, OSError) as e:
            return f"Bluetooth error: {e}"

    def _on_notify(self, _, data):
        if self.addr:
            self._read_status(bytes(data))
        elif len(self.packets) < 50:
            self.packets.append(bytes(data))

    def _read_status(self, packet):
        p = unseal(self.sk, self.addr, packet)
        if is_status(p):
            for r in (p[10:14], p[14:18]):
                if r[1]:  # online
                    self.state[r[0]] = (r[2], r[3])
                    self.first.setdefault(r[0], (r[2], r[3]))

    async def find_address(self):
        """With no status replies, find the address by asking which colors showed up. The bulb
        ignores commands made with a wrong address, so trying several at once is harmless."""
        colors = [("GREEN", (0, 255, 0)), ("RED", (255, 0, 0)), ("BLUE", (0, 0, 255))]
        turn = 0

        async def works(options):
            nonlocal turn
            name, color = colors[turn % 3]
            turn += 1
            for self.addr in options:
                await self.rgb(self.home["lights"], color)
            await asyncio.sleep(1)
            return await yes(f"  Did any of the lights turn {name}?")

        print(f"\nThe lights don't send status updates this Mac can read ({len(self.packets)} unreadable "
              f"replies),\nso watch them and answer a few questions.\n")
        best, rest = self.guesses[:1], self.guesses[1:]
        if best and await works(best):
            self.addr = best[0]
            return
        if not rest or not await works(rest):
            raise Stop(f"\nRESULT: the lights accepted the key but ignored every command "
                       f"({len(self.guesses)} addresses tried).")
        while len(rest) > 1:
            half = rest[:len(rest) // 2]
            rest = half if await works(half) else rest[len(half):]
        self.addr = rest[0]

    async def send(self, light_id, command, data):
        if not self.client.is_connected:
            raise Stop("The Bluetooth connection dropped.")
        self.count = self.count % 0xFFFF + 1
        char = self.client.services.get_characteristic(CONTROL)
        await asyncio.wait_for(self.client.write_gatt_char(
            char, seal(self.sk, self.addr, self.count, light_id, command, data),
            response="write-without-response" not in char.properties), 5)
        await asyncio.sleep(0.04)

    async def rgb(self, lights, color):
        for light in lights:
            await self.send(light["id"], COLOR, [4, *color])

    async def restore(self, lights):
        for light in lights:
            saved = self.first.get(light["id"])
            if not saved:
                continue
            level, color = saved
            if level >= 128:  # color mode; bulbs report color coarsely, as 8 bits
                await self.send(light["id"], COLOR, [4, (color >> 5) * 255 // 7,
                                                     (color >> 2 & 7) * 255 // 7, (color & 3) * 255 // 3])
            elif 1 <= color <= 100:
                await self.send(light["id"], COLOR, [5, color])
            await asyncio.sleep(0.3)
            if level & 127:
                await self.send(light["id"], BRIGHTNESS, [level & 127])
            else:
                await self.send(light["id"], POWER, [0, 0, 0])
            await asyncio.sleep(0.3)

    async def close(self):
        if self.client:
            try:
                await asyncio.wait_for(self.client.disconnect(), 5)
            except Exception:
                pass


async def choose(lights):
    while True:
        text = await ask("\nWhich numbers are the corner lights? (Enter for all): ")
        try:
            picks = [int(t) for t in text.replace(",", " ").split()] or range(1, len(lights) + 1)
            if min(picks) < 1:
                raise ValueError
            return [lights[p - 1] for p in sorted(set(picks))]
        except (ValueError, IndexError):
            print("Please type numbers from the list.")


async def run(email, password, homes):
    if homes is None:
        homes = await fetch_keys(email, password)
        print("Got your lights' Bluetooth keys. You won't need to sign in again.\n")
    home = max(homes, key=lambda h: len(h["lights"]))
    mesh, chosen = Mesh(home), []
    try:
        await mesh.connect()
        if mesh.addr is None:
            await mesh.find_address()
        print("\nYour color lights:\n")
        for i, light in enumerate(home["lights"], 1):
            print(f"  {i}. {light['name']}: {'answering' if light['id'] in mesh.first else 'no answer yet'}")
        chosen = await choose(home["lights"])
        unknown = [x["name"] for x in chosen if x["id"] not in mesh.first]
        if unknown and not await yes("No answer from " + ", ".join(unknown) +
                                     ", so it won't be put back afterward. Continue?"):
            chosen = []
            return
        for light in chosen:
            await mesh.send(light["id"], POWER, [1, 0, 0])
        await asyncio.sleep(0.5)
        await color_test(mesh, chosen)
    finally:
        if chosen:
            try:
                await mesh.restore(chosen)
                print("\nPut the lights back roughly how they were." if mesh.first else
                      "\nThe lights are left as they are; set them in the Cync app.")
            except Exception:
                print("\nCouldn't put the lights back; set them in the Cync app.")
        await mesh.close()


def main():
    if not sys.stdin.isatty():
        sys.exit("Run this in a Terminal window.")
    if "--forget" in sys.argv:
        if os.path.exists(KEYS):
            os.remove(KEYS)
        sys.exit("Deleted the saved light keys.")
    print("Cync Bluetooth test\n\nClose the Cync app on your phone first.\n")
    homes = email = password = None
    try:
        if os.path.exists(KEYS):
            with open(KEYS) as f:
                homes = json.load(f)
        else:
            print("Sign in to Cync once to get your lights' Bluetooth keys. The keys are saved on this\n"
                  "Mac; your password isn't, and it won't show as you type.\n")
            email = input("Cync email: ").strip()
            password = getpass.getpass("Cync password: ")
        asyncio.run(run(email, password, homes))
    except Stop as e:
        sys.exit(str(e))
    except (CyncError, aiohttp.ClientError) as e:
        sys.exit(f"Couldn't talk to Cync ({type(e).__name__}). Does this Mac have internet right now?")
    except (BleakError, OSError) as e:
        sys.exit(f"Bluetooth problem: {e}\nCheck Bluetooth is on and allowed for Terminal in System "
                 "Settings > Privacy & Security > Bluetooth.")
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nStopped.")


if __name__ == "__main__":
    main()
