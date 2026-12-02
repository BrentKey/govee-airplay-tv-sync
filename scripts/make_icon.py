"""Render assets/GoveeColor.icns (and assets/icon.png): a TV with an ambient glow behind it."""

import os
import shutil
import subprocess

from AppKit import (NSBezierPath, NSBitmapImageRep, NSColor, NSGradient, NSGraphicsContext,
                    NSMakeRect, NSPNGFileType)

HERE = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.join(HERE, "..", "assets")


def rgba(r, g, b, a=1.0):
    return NSColor.colorWithSRGBRed_green_blue_alpha_(r, g, b, a)


def render(px, path):
    rep = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, px, px, 8, 4, True, False, "NSDeviceRGBColorSpace", 0, 0)
    ctx = NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.setCurrentContext_(ctx)
    s = px / 1024.0

    # rounded-square background (macOS icon grid: 824px body inside 1024px canvas)
    bg = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
        NSMakeRect(100 * s, 100 * s, 824 * s, 824 * s), 185 * s, 185 * s)
    NSGradient.alloc().initWithStartingColor_endingColor_(
        rgba(0.12, 0.12, 0.16), rgba(0.03, 0.03, 0.05)).drawInBezierPath_angle_(bg, -90)

    # ambient glow around the TV, clipped to the background
    NSGraphicsContext.saveGraphicsState()
    bg.addClip()
    for (r, g, b), (cx, cy), rad in [
        ((0.0, 0.75, 1.0), (250, 500), 300), ((0.6, 0.2, 1.0), (512, 700), 330),
        ((1.0, 0.25, 0.5), (774, 500), 300), ((1.0, 0.55, 0.1), (512, 330), 300),
    ]:
        NSGradient.alloc().initWithStartingColor_endingColor_(rgba(r, g, b, 0.9), rgba(r, g, b, 0.0)) \
            .drawFromCenter_radius_toCenter_radius_options_((cx * s, cy * s), 0, (cx * s, cy * s), rad * s, 0)
    NSGraphicsContext.restoreGraphicsState()

    # the TV
    tv = NSMakeRect(262 * s, 372 * s, 500 * s, 310 * s)
    screen = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(tv, 26 * s, 26 * s)
    rgba(0.02, 0.02, 0.03).setFill()
    screen.fill()
    rgba(0.88, 0.9, 0.95).setStroke()
    screen.setLineWidth_(22 * s)
    screen.stroke()
    stand = NSBezierPath.bezierPath()
    stand.setLineWidth_(22 * s)
    stand.setLineCapStyle_(1)
    stand.moveToPoint_((430 * s, 322 * s))
    stand.lineToPoint_((594 * s, 322 * s))
    stand.stroke()

    NSGraphicsContext.restoreGraphicsState()
    rep.representationUsingType_properties_(NSPNGFileType, {}).writeToFile_atomically_(path, True)


def main():
    iconset = os.path.join(ASSETS, "GoveeColor.iconset")
    os.makedirs(iconset, exist_ok=True)
    for base in (16, 32, 128, 256, 512):
        render(base, os.path.join(iconset, f"icon_{base}x{base}.png"))
        render(base * 2, os.path.join(iconset, f"icon_{base}x{base}@2x.png"))
    render(1024, os.path.join(ASSETS, "icon.png"))
    subprocess.run(["iconutil", "-c", "icns", iconset, "-o",
                    os.path.join(ASSETS, "GoveeColor.icns")], check=True)
    shutil.rmtree(iconset)


if __name__ == "__main__":
    main()
