# Govee protocol notes

What GoveeColor sends, and where it came from. Everything here is community
reverse-engineered; Govee doesn't document it.

## Bluetooth LE (`goveecolor/ble.py`)

| | |
|---|---|
| Service | `00010203-0405-0607-0809-0a0b0c0d1910` |
| Write characteristic | `00010203-0405-0607-0809-0a0b0c0d2b11` (write without response) |
| Packet | always 20 bytes: `33 <cmd> <data...>` zero-padded, byte 19 = XOR of bytes 0-18 |

| Command | Bytes | Notes |
|---|---|---|
| Power | `33 01 01` / `33 01 00` | |
| Brightness | `33 04 <1-100>` | GoveeColor keeps this at max and scales RGB instead. Older models use 0-255, but anything over 100 overflows on newer ones such as the H6199, which turns orange green |
| Segment brightness | `33 05 15 02 <1-100> <mask lo> <mask hi>` | "Relative brightness" in the Govee app. Stored in the light, so GoveeColor resets it to 100 |
| Segment color | `33 05 15 01 RR GG BB 00 00 00 00 00 <mask lo> <mask hi>` | mask bit *i* = segment *i* (H6199: 15 segments, `FF 7F` = all) |
| Single color | `33 05 02 RR GG BB` or `33 05 0D RR GG BB` | older / other models; the H6199 ignores these |
| Keep-alive | `AA 01` | sent every 2 s |

Verified on an H6199: segment color works (including masks), `02`/`0D` do nothing.
One packet sets one color, so GoveeColor groups segments that want (nearly) the same color
into one mask and sends the biggest differences first, within a packets-per-second budget.

Sources: [homebridge-govee `ble-protocol.js`](https://github.com/homebridge-plugins/homebridge-govee),
[NecroKote/pygovee-h6199-ble](https://github.com/NecroKote/pygovee-h6199-ble) (brightness ranges),
[lasswellt/govee-homeassistant protocol reference](https://github.com/lasswellt/govee-homeassistant/blob/master/docs/govee-protocol-reference.md).

## LAN (`goveecolor/lan.py`)

Requires **LAN Control** to be enabled for the device in the Govee Home app (only some models have it).

| | |
|---|---|
| Discovery | send `{"msg":{"cmd":"scan","data":{"account_topic":"reserve"}}}` to `239.255.255.250:4001`; devices reply to port `4002` |
| Control | JSON to `<device ip>:4003` |
| Per-segment ("razer") | `{"msg":{"cmd":"razer","data":{"pt":"<base64>"}}}` |

The razer payload is `BB 00 <len> <cmd> <data...> <XOR checksum>`:

- enable / disable: cmd `B1`, data `01` / `00` (enable = `uwABsQEK`). The device drops out after ~60 s without frames.
- colors: cmd `B0`, data `<gradient 0|1> <count> RR GG BB ...`. The length is one byte, so at most 84 colors per frame.

Sources: Govee's WLAN guide, [LumiSync](https://github.com/Minlor/LumiSync),
the OpenRGB Govee merge request.
