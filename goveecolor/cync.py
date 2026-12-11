"""Cync (C by GE) color bulbs over Bluetooth: no Wi-Fi, hub or cloud needed once set up.

The bulbs form a Telink mesh. Connecting to any one of them is enough: it relays commands to
the rest. The mesh name and key come from the Cync account once (scripts/cync_bluetooth_test.sh)
and live in KEYS, readable only by the user.

The mesh encryption is adapted from cync2mqtt, python-dimond and python-laurel: Copyright 2018
Google LLC; contains code derived from python-tikteck, Copyright 2016 Matthew Garrett. Licensed
under the Apache License 2.0 (https://www.apache.org/licenses/LICENSE-2.0). Modified: rewritten
for macOS, which hides Bluetooth addresses and so needs the address worked out another way.
"""

import asyncio
import json
import os

from Crypto.Cipher import AES

from .config import SUPPORT_DIR

KEYS = os.path.join(SUPPORT_DIR, "cync.json")
NOTIFY, CONTROL, PAIR = (f"00010203-0405-0607-0809-0a0b0c0d19{n}" for n in ("11", "12", "14"))
VENDOR = 0x0211
POWER, BRIGHTNESS, COLOR, STATUS = 0xD0, 0xD2, 0xE2, 0xDC


def load_home():
    """The saved mesh with the most lights, or None if not set up."""
    try:
        with open(KEYS) as f:
            return max(json.load(f), key=lambda h: len(h["lights"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None


# ------------------------------------------------------------------- mesh encryption ----

def aes(key, data):
    return AES.new(bytes(key)[::-1], AES.MODE_ECB).encrypt(bytes(data)[::-1])[::-1]


def xor(a, b):
    return bytes(x ^ y for x, y in zip(a, b))


def login_key(name, password):
    return xor(*(s.encode("latin-1")[:16].ljust(16, b"\0") for s in (name, password)))


def seal(sk, addr, count, target, command, data):
    """One encrypted 20-byte command. addr is the connected bulb's address, last byte first."""
    seq = count.to_bytes(3, "little")
    body = (target.to_bytes(2, "little") + bytes([command]) + VENDOR.to_bytes(2, "little")
            + bytes(data)).ljust(15, b"\0")
    nonce = (addr[:4] + b"\x01" + seq + b"\x0f").ljust(16, b"\0")
    check = aes(sk, xor(aes(sk, nonce), body + b"\0"))
    stream = aes(sk, (b"\0" + addr[:4] + b"\x01" + seq).ljust(16, b"\0"))
    return seq + check[:2] + xor(body, stream)


def unseal(sk, addr, packet):
    stream = aes(sk, (b"\0" + addr[:3] + packet[:5]).ljust(16, b"\0"))
    return packet[:7] + xor(packet[7:], stream)


def is_status(p):
    return len(p) >= 19 and p[7] == STATUS and p[8:10] == VENDOR.to_bytes(2, "little")


def possible_addresses(macs, advertised):
    """Addresses to try, last byte first. Accounts may list a bulb's Wi-Fi address, which is
    usually a digit or two from its Bluetooth one."""
    out = list(advertised)
    for mac in macs:
        try:
            base = int(mac.replace(":", ""), 16)
        except ValueError:
            continue
        for d in (0, 1, -1, 2, -2, 3, -3):
            if 0 <= base + d < 1 << 48:
                out += [(base + d).to_bytes(6, "little"), (base + d).to_bytes(6, "big")]
    return list(dict.fromkeys(out))


# ------------------------------------------------------------------------ connection ----

class CyncError(Exception):
    """A connection problem, with a message fit for the menu."""


class Mesh:
    def __init__(self, home, known=None):
        self.home = home
        self.known = known or {}  # Bluetooth id -> address found by the setup questions
        self.client = self.sk = self.addr = self.device_id = None
        self.guesses = []         # possible addresses, when none is certain
        self.count = int.from_bytes(os.urandom(2), "little") | 1
        self.packets = []

    @property
    def connected(self):
        return self.client is not None and self.client.is_connected

    async def connect(self):
        from bleak import BleakScanner

        found = await BleakScanner.discover(8, return_adv=True)
        name = self.home["mesh"].lower()
        candidates = []
        for dev, adv in found.values():
            seen = (adv.local_name or dev.name or "").lower()
            if VENDOR in adv.manufacturer_data or (len(seen) > 5 and name.startswith(seen)):
                candidates.append((dev.address not in self.known, -adv.rssi, dev,
                                   adv.manufacturer_data.get(VENDOR, b"")))
        if not candidates:
            raise CyncError("Lamp not found (is it on? is the Cync app open?)")
        fallback = None
        for _, _, dev, data in sorted(candidates, key=lambda c: c[:2])[:6]:
            if await self._try(dev, data):
                if self.addr:
                    return
                fallback = fallback or (dev, data)
            await self.close()
        if not fallback or not await self._try(*fallback):
            raise CyncError("Couldn't connect to the lamp")

    async def _try(self, dev, data):
        from bleak import BleakClient
        from bleak.exc import BleakError

        self.sk = self.addr = None
        self.guesses, self.packets = [], []
        self.device_id = dev.address
        try:
            async with asyncio.timeout(25):
                self.client = BleakClient(dev)
                await self.client.connect()
                if not all(self.client.services.get_characteristic(u) for u in (NOTIFY, CONTROL, PAIR)):
                    return False
                key, mine = login_key(self.home["mesh"], self.home["key"]), os.urandom(8)
                await self.client.write_gatt_char(
                    PAIR, b"\x0c" + mine + aes(mine.ljust(16, b"\0"), key)[:8], response=True)
                await asyncio.sleep(0.3)
                reply = bytes(await self.client.read_gatt_char(PAIR))
                if len(reply) < 9 or reply[0] != 0x0D:
                    return False
                self.sk = aes(key, mine + reply[1:9])
                return await self._find_address(dev, data, BleakError)
        except (TimeoutError, BleakError, OSError):
            return False

    async def _find_address(self, dev, data, BleakError):
        if dev.address in self.known:
            self.addr = bytes.fromhex(self.known[dev.address])
            return True
        advertised = [data[2:6] + b"\0\0"] if len(data) >= 6 else []
        listed = {a[:4] for a in (possible_addresses([m], [])[0] for m in self.home["macs"]
                                  if len(m.replace(":", "")) == 12)}
        if advertised and advertised[0][:4] in listed:
            self.addr = advertised[0]  # the bulb announces an address the account also lists
            return True
        options = possible_addresses(self.home["macs"], advertised)
        try:
            await self.client.start_notify(NOTIFY, lambda _, d: self.packets.append(bytes(d)))
        except BleakError:  # bulbs lack the setting macOS wants; updates may come anyway
            pass
        await self.client.write_gatt_char(NOTIFY, b"\x01", response=True)
        for _ in range(12):
            await asyncio.sleep(0.25)
            try:
                self.packets.append(bytes(await self.client.read_gatt_char(NOTIFY)))
            except BleakError:
                pass
            for addr in options:
                if any(is_status(unseal(self.sk, addr, p)) for p in self.packets):
                    self.addr = addr
                    return True
        unique = list({o[:4]: o for o in options}.values())
        self.guesses = unique  # the advertised one, if any, comes first
        return self.connected

    async def send(self, light_id, command, data, addr=None):
        if not self.connected:
            raise CyncError("Lamp disconnected")
        self.count = self.count % 0xFFFF + 1
        char = self.client.services.get_characteristic(CONTROL)
        await asyncio.wait_for(self.client.write_gatt_char(
            char, seal(self.sk, addr or self.addr, self.count, light_id, command, data),
            response="write-without-response" not in char.properties), 5)
        await asyncio.sleep(0.04)

    async def close(self):
        client, self.client = self.client, None
        if client:
            try:
                await asyncio.wait_for(client.disconnect(), 5)
            except Exception:
                pass
