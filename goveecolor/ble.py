"""Govee Bluetooth LE control, tuned for the H6199 (DreamView T1) and similar segmented strips.

Protocol (community reverse-engineered; see homebridge-govee and lasswellt/govee-homeassistant):
  service  00010203-0405-0607-0809-0a0b0c0d1910
  write    00010203-0405-0607-0809-0a0b0c0d2b11   (write without response)
  every packet is 20 bytes: 0x33, cmd, payload..., zero padding, XOR of bytes 0-18 at byte 19
    power        33 01 01|00
    brightness   33 04 <1-100> on segmented lights, <0-255> on older ones
    color modes  33 05 02 R G B                         (classic single color)
                 33 05 0D R G B                         (alt single color)
                 33 05 15 01 R G B 00x5 <mask, 2B LE>   (segmented: color the masked segments)
                 33 05 15 02 <1-100> <mask, 2B LE>      (segmented: their relative brightness)
    keep-alive   AA 01                                  (every ~2s)

Bluetooth is slow compared with the LAN protocol: one packet sets ONE color on a group of
segments. So BleLights runs a background thread that, each tick, finds the segments whose
shown color is furthest from the target, groups every segment that wants roughly the same
color, and sends one packet per group within a packets-per-second budget. Big changes go
out first; small drifts catch up after.
"""

import asyncio
import threading
import time

import numpy as np

SERVICE_UUID = "00010203-0405-0607-0809-0a0b0c0d1910"
WRITE_UUID = "00010203-0405-0607-0809-0a0b0c0d2b11"
NAME_HINTS = ("govee", "ihoment", "minger", "h6199")


def packet(*data):
    b = bytearray(20)
    b[: len(data)] = bytes(int(x) & 255 for x in data)
    cs = 0
    for x in b[:19]:
        cs ^= x
    b[19] = cs
    return bytes(b)


def power_pkt(on):
    return packet(0x33, 0x01, 1 if on else 0)


def full_brightness_pkts(mode):
    """Packets for full brightness, so that colors alone set how bright the light is.

    Segmented lights count to 100. Sending them more overflows: bright channels wrap around to
    dark, so orange turns green. Each segment also keeps its own brightness, which the Govee app
    can change, so those are reset too.
    """
    if mode == "segments":
        return {"brightness": packet(0x33, 0x04, 100),
                "segments": packet(0x33, 0x05, 0x15, 0x02, 100, 0xFF, 0x7F)}
    return {"brightness": packet(0x33, 0x04, 255)}


def color_pkt(rgb, mode="segments", mask=0x7FFF):
    r, g, b = (int(v) for v in rgb)
    if mode == "segments":
        return packet(0x33, 0x05, 0x15, 0x01, r, g, b, 0, 0, 0, 0, 0, mask & 0xFF, (mask >> 8) & 0xFF)
    if mode == "0d":
        return packet(0x33, 0x05, 0x0D, r, g, b)
    return packet(0x33, 0x05, 0x02, r, g, b)  # "02"


KEEPALIVE = packet(0xAA, 0x01)

_weights_cache = {}


def _bin_weights(n_in, n_out):
    """(n_out, n_in) matrix: each output bin averages the inputs it overlaps, by overlap fraction."""
    key = (n_in, n_out)
    if key not in _weights_cache:
        w = np.zeros((n_out, n_in), dtype=np.float32)
        for o in range(n_out):
            lo, hi = o * n_in / n_out, (o + 1) * n_in / n_out
            for i in range(int(lo), min(n_in, int(np.ceil(hi)))):
                w[o, i] = max(0.0, min(hi, i + 1) - max(lo, i))
            w[o] /= w[o].sum()
        _weights_cache[key] = w
    return _weights_cache[key]


async def scan(timeout=10.0, name_filter=None):
    from bleak import BleakScanner

    found = await BleakScanner.discover(timeout=timeout, return_adv=True)
    out = []
    for dev, adv in found.values():
        name = dev.name or adv.local_name or ""
        hit = (name_filter.lower() in name.lower() or name_filter.lower() == dev.address.lower()) \
            if name_filter else any(k in name.lower() for k in NAME_HINTS)
        if hit:
            out.append((name, dev.address, adv.rssi))
    return sorted(out, key=lambda d: -d[2])


class BleLights:
    """Keeps a strip of N segments in sync with set_target(), from a background thread.

    Connects (and re-connects after drops) on its own; `status` describes the current state.
    """

    def __init__(self, name_filter="", segments=15, color_mode="segments",
                 packets_per_sec=40, tolerance=18, verbose=False):
        self.name_filter = name_filter or None
        self.n = segments
        self.mode = color_mode
        self.pps = packets_per_sec
        self.tol = tolerance
        self.verbose = verbose
        self.status = "Starting..."
        self.connected = False
        self.device_name = ""
        self._target = np.zeros((self.n, 3), dtype=np.float32)
        self._shown = np.full((self.n, 3), -999.0, dtype=np.float32)  # unknown: force full paint
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._connected_once = threading.Event()
        self._queue = []          # one-off raw packets (power, brightness...)
        self._sticky = {}         # last packet per kind, re-sent after every (re)connect
        self.powered = True       # while False, no color packets are sent (they'd turn it back on)
        self.sent = 0
        self._thread = threading.Thread(target=self._run, daemon=True, name="govee-ble")

    # -------- public API (called from other threads) ------------------------------------------
    def start(self, wait=0):
        """Start connecting in the background. With wait>0, block until connected (or raise)."""
        self._thread.start()
        if wait:
            if not self._connected_once.wait(wait):
                raise TimeoutError(f"Could not connect to the light: {self.status}")
        return self

    def set_power(self, on):
        """Power on/off. Off also cancels pending color updates: Govee lights switch themselves
        back on when they receive a color, so nothing but keep-alives may follow a power-off."""
        with self._lock:
            self.powered = bool(on)
            if on:
                self._shown[:] = -999.0  # repaint everything once it's back on
            else:
                self._queue = [p for p in self._queue if p[:3] != bytes([0x33, 0x05, 0x15])]
            pkt = power_pkt(on)
            self._queue.append(pkt)
            self._sticky["power"] = pkt

    def send_raw(self, pkt, sticky=None):
        """Queue a one-off packet. sticky='power' etc. also re-sends it after a reconnect."""
        with self._lock:
            self._queue.append(pkt)
            if sticky:
                self._sticky[sticky] = pkt

    def set_target(self, colors):
        """colors: (K, 3) array-like in strip order; K zones are averaged down to N segments."""
        arr = np.asarray(colors, dtype=np.float32).reshape(-1, 3)
        if len(arr) != self.n:
            arr = _bin_weights(len(arr), self.n) @ arr
        with self._lock:
            self._target = arr

    def set_all(self, rgb):
        self.set_target(np.tile(np.asarray(rgb, dtype=np.float32), (self.n, 1)))

    def close(self, timeout=5):
        self._stop.set()
        self._thread.join(timeout=timeout)

    # -------- background thread -----------------------------------------------------------------
    def _log(self, msg):
        self.status = msg
        if self.verbose:
            print(f"[ble] {msg}")

    def _run(self):
        asyncio.run(self._supervise())

    async def _supervise(self):
        backoff = 2.0
        while not self._stop.is_set():
            try:
                await self._session()
                backoff = 2.0
            except Exception as e:  # connection failed or dropped: retry
                self.connected = False
                self._log(f"{_friendly(e)} Retrying...")
            for _ in range(int(backoff * 10)):
                if self._stop.is_set():
                    return
                await asyncio.sleep(0.1)
            backoff = min(backoff * 1.5, 15.0)

    async def _session(self):
        from bleak import BleakClient

        self._log("Looking for the light...")
        devices = await scan(6, self.name_filter)
        if not devices:
            raise RuntimeError("Light not found (is the Govee phone app open? it holds the connection).")
        name, address, rssi = devices[0]
        self._log(f"Connecting to {name}...")
        disconnected = asyncio.Event()
        async with BleakClient(address, timeout=20,
                               disconnected_callback=lambda _c: disconnected.set()) as client:
            self.device_name = name
            self.connected = True
            self._log(f"Connected to {name}")
            self._connected_once.set()
            with self._lock:  # repaint everything and restore power/brightness after a reconnect
                self._shown[:] = -999.0
                # (while off, only the power packet: the others can switch the light back on)
                sticky = [p for k, p in self._sticky.items() if self.powered or k == "power"]
                self._queue = sticky + [p for p in self._queue if p not in self._sticky.values()]
            await self._loop(client, disconnected)
        self.connected = False
        if not self._stop.is_set():
            raise RuntimeError("Light disconnected.")

    async def _write(self, client, pkt):
        await client.write_gatt_char(WRITE_UUID, pkt, response=False)
        self.sent += 1

    async def _loop(self, client, disconnected):
        interval = 1.0 / max(1, self.pps)
        last_keepalive = 0.0
        while not self._stop.is_set() and not disconnected.is_set():
            t = time.monotonic()
            with self._lock:
                raw, self._queue = self._queue, []
                target = self._target.copy()
            for pkt in raw:
                await self._write(client, pkt)
                await asyncio.sleep(interval)
            if t - last_keepalive > 2.0:
                await self._write(client, KEEPALIVE)
                last_keepalive = t

            pkt = self._next_color_packet(target) if self.powered else None
            if pkt is not None:
                await self._write(client, pkt)
            await asyncio.sleep(max(0.0, interval - (time.monotonic() - t)))
        if self._stop.is_set():  # flush final packets (e.g. power off) before disconnecting
            with self._lock:
                raw, self._queue = self._queue, []
            for pkt in raw:
                await self._write(client, pkt)
                await asyncio.sleep(interval)

    def _next_color_packet(self, target):
        err = np.abs(target - self._shown).max(axis=1)
        worst = int(err.argmax())
        if err[worst] <= 2:
            return None
        color = target[worst]
        if self.mode != "segments":  # whole strip is one color: use the average
            color = target.mean(axis=0)
            if np.abs(self._shown[0] - color).max() <= 2:
                return None
            self._shown[:] = color
            return color_pkt(color, self.mode)
        # Group every out-of-date segment that wants (roughly) this color into one packet.
        # "Roughly" shrinks for dim colors: a fixed amount is a big difference when dim, and
        # segments would visibly jump to the group's color and back.
        tol = max(2.0, self.tol * float(color.max()) / 255)
        close = np.abs(target - color).max(axis=1) <= tol
        group = close & (err > 2)
        group[worst] = True
        mask = 0
        for i in np.nonzero(group)[0]:
            mask |= 1 << int(i)
        color = target[group].mean(axis=0)
        self._shown[group] = color
        return color_pkt(np.clip(color, 0, 255), "segments", mask)


def _friendly(e):
    msg = str(e) or type(e).__name__
    if "CBManagerStateUnauthorized" in msg or "unauthorized" in msg.lower():
        return "Bluetooth permission needed (System Settings > Privacy & Security > Bluetooth)."
    if "powered off" in msg.lower() or "CBManagerStatePoweredOff" in msg:
        return "Bluetooth is turned off."
    return msg if msg.endswith(".") else msg + "."
