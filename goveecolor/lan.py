"""Govee LAN (local UDP) control: discovery, solid colors, and per-segment "razer" streaming.

Requires "LAN Control" to be switched on for the device in the Govee Home app.

Ports (from Govee's WLAN guide):
  - discovery:  send scan to multicast 239.255.255.250:4001, devices reply to us on :4002
  - control:    send JSON commands to <device ip>:4003

Per-segment streaming uses the undocumented "razer" command (what Razer Chroma / Govee
Desktop use). Payload is base64 of a binary frame:
    BB 00 <len> <cmd> <data...> <xor checksum of all previous bytes>
  enable/disable: cmd B1, data [01|00]
  colors:         cmd B0, data [gradient flag, count, r,g,b, r,g,b, ...]
"""

import base64
import json
import socket
import time

SCAN_ADDR = ("239.255.255.250", 4001)
LISTEN_PORT = 4002
CONTROL_PORT = 4003


def discover(timeout=3.0):
    """Return a list of dicts: {ip, device, sku, ...} for Govee devices answering on the LAN."""
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    rx.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):
        rx.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    rx.bind(("", LISTEN_PORT))
    rx.settimeout(0.3)

    tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    tx.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
    tx.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    msg = json.dumps({"msg": {"cmd": "scan", "data": {"account_topic": "reserve"}}}).encode()

    found = {}
    end = time.monotonic() + timeout
    next_send = 0.0
    try:
        while time.monotonic() < end:
            if time.monotonic() >= next_send:  # resend a few times; UDP is lossy
                for addr in (SCAN_ADDR, ("255.255.255.255", 4001)):
                    try:
                        tx.sendto(msg, addr)
                    except OSError:
                        pass
                next_send = time.monotonic() + 1.0
            try:
                data, (ip, _) = rx.recvfrom(4096)
            except socket.timeout:
                continue
            try:
                info = json.loads(data)["msg"]["data"]
            except (ValueError, KeyError, TypeError):
                continue
            info.setdefault("ip", ip)
            found[info["ip"]] = info
    finally:
        rx.close()
        tx.close()
    return list(found.values())


def _frame(cmd, data):
    body = bytearray([0xBB, 0x00, len(data), cmd, *data])
    cs = 0
    for b in body:
        cs ^= b
    body.append(cs)
    return base64.b64encode(bytes(body)).decode()


class GoveeDevice:
    def __init__(self, ip):
        self.ip = ip
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    def _send(self, cmd, data):
        payload = json.dumps({"msg": {"cmd": cmd, "data": data}}, separators=(",", ":"))
        self.sock.sendto(payload.encode(), (self.ip, CONTROL_PORT))

    # ---- plain documented commands -------------------------------------------------------
    def turn(self, on):
        self._send("turn", {"value": 1 if on else 0})

    def brightness(self, pct):
        self._send("brightness", {"value": max(1, min(100, int(pct)))})

    def solid(self, r, g, b):
        self._send("colorwc", {"color": {"r": int(r), "g": int(g), "b": int(b)}, "colorTemInKelvin": 0})

    # ---- per-segment streaming ("razer" / DreamView protocol) -------------------------------
    def razer(self, on):
        self._send("razer", {"pt": _frame(0xB1, [1 if on else 0])})

    def segments(self, colors, gradient=True):
        """colors: iterable of (r, g, b). At most 84: the frame length field is one byte."""
        flat = []
        for r, g, b in colors:
            flat += [int(r) & 255, int(g) & 255, int(b) & 255]
        n = len(flat) // 3
        self._send("razer", {"pt": _frame(0xB0, [1 if gradient else 0, n, *flat])})

    def close(self):
        self.sock.close()
