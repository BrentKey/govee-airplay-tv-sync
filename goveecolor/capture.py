"""Screen capture of one display, downscaled on the GPU, via ScreenCaptureKit.

ScreenCaptureKit lets macOS scale the display down to a tiny frame (e.g. 128x72)
before handing it to us, so grabbing 30 fps costs almost nothing. The latest frame
is kept in memory; call `latest()` to get it as an (H, W, 3) uint8 RGB array.
"""

import threading
import time

import numpy as np
import objc
import Quartz
import CoreMedia
import ScreenCaptureKit as SCK
from Foundation import NSObject

try:
    import dispatch  # pyobjc-framework-libdispatch (pulled in by ScreenCaptureKit)
    _queue = dispatch.dispatch_queue_create(b"ambilight.capture", None)
except Exception:  # pragma: no cover
    _queue = None


def _wait(fn):
    """Call an async ScreenCaptureKit API that takes a completion handler, block for its result."""
    done = threading.Event()
    box = {}

    def handler(*args):
        box["args"] = args
        done.set()

    fn(handler)
    if not done.wait(10):
        raise TimeoutError("ScreenCaptureKit did not respond (is Screen Recording permission granted?)")
    return box["args"]


def has_permission():
    """True if this app may record the screen. Silent: never shows a dialog."""
    try:
        return bool(Quartz.CGPreflightScreenCaptureAccess())
    except AttributeError:  # very old macOS
        return True


def request_permission():
    """Ask macOS once (shows the system dialog the first time). Takes effect after a relaunch."""
    try:
        Quartz.CGRequestScreenCaptureAccess()
    except AttributeError:
        pass


def open_permission_settings():
    import subprocess

    subprocess.Popen(["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"])


def list_displays():
    """Return [(display_id, width, height, is_main, name)] for all connected displays."""
    content, err = _wait(SCK.SCShareableContent.getShareableContentWithCompletionHandler_)
    if err is not None:
        raise RuntimeError(
            f"Could not list displays: {err}\n\n"
            "Your terminal app needs Screen Recording permission:\n"
            "  System Settings > Privacy & Security > Screen & System Audio Recording > turn on your\n"
            "  terminal app, then QUIT it with Cmd+Q and reopen it."
        )
    main_id = Quartz.CGMainDisplayID()
    names = _display_names()
    out = []
    for d in content.displays():
        did = d.displayID()
        out.append((did, d.width(), d.height(), did == main_id, names.get(did, "")))
    return out


def _display_names():
    try:
        from AppKit import NSScreen
        return {
            int(s.deviceDescription()["NSScreenNumber"]): str(s.localizedName())
            for s in NSScreen.screens()
        }
    except Exception:
        return {}


class NoDisplay(RuntimeError):
    pass


def pick_display(selector=None, allow_main=True):
    """Pick a display by name substring, numeric id, or default to the first non-main display."""
    displays = list_displays()
    if not displays:
        raise NoDisplay("No displays found")
    if selector is not None and str(selector).strip():
        sel = str(selector).strip().lower()
        for d in displays:
            if sel == str(d[0]) or (d[4] and sel in d[4].lower()):
                return d
        raise NoDisplay(f"Display {selector!r} isn't connected")
    others = [d for d in displays if not d[3]]
    if others:
        return others[0]
    if not allow_main:
        raise NoDisplay("TV display isn't connected (start AirPlay to the Apple TV)")
    return displays[0]


class _Output(NSObject):
    def initWithSink_(self, sink):
        self = objc.super(_Output, self).init()
        if self is None:
            return None
        self.sink = sink
        self.on_stop = None
        return self

    def stream_didOutputSampleBuffer_ofType_(self, stream, sbuf, kind):
        if kind != SCK.SCStreamOutputTypeScreen:
            return
        pb = CoreMedia.CMSampleBufferGetImageBuffer(sbuf)
        if pb is None:  # idle frames (screen unchanged) carry no image
            return
        Quartz.CVPixelBufferLockBaseAddress(pb, 1)
        try:
            w = Quartz.CVPixelBufferGetWidth(pb)
            h = Quartz.CVPixelBufferGetHeight(pb)
            bpr = Quartz.CVPixelBufferGetBytesPerRow(pb)
            base = Quartz.CVPixelBufferGetBaseAddress(pb)
            buf = base.as_buffer(bpr * h)
            arr = np.frombuffer(buf, dtype=np.uint8).reshape(h, bpr // 4, 4)[:, :w, :3]
            rgb = arr[:, :, ::-1].copy()  # BGRA -> RGB, copy out before unlocking
        finally:
            Quartz.CVPixelBufferUnlockBaseAddress(pb, 1)
        self.sink(rgb)

    def stream_didStopWithError_(self, stream, error):
        if self.on_stop:
            self.on_stop(str(error))


_Output.__pyobjc_protocols__ = [objc.protocolNamed("SCStreamOutput"), objc.protocolNamed("SCStreamDelegate")]


class DisplayCapture:
    def __init__(self, display_selector=None, width=128, fps=30, allow_main=True):
        self.display_info = pick_display(display_selector, allow_main)
        self.stopped_error = None  # set if macOS stops the stream (e.g. the display went away)
        did, dw, dh = self.display_info[:3]
        self.width = width
        self.height = max(2, round(width * dh / dw))
        self.fps = fps
        self._frame = None
        self._frame_time = 0.0
        self._lock = threading.Lock()
        self._stream = None
        self._did = did

    def _sink(self, rgb):
        with self._lock:
            self._frame = rgb
            self._frame_time = time.monotonic()

    def start(self):
        content, err = _wait(SCK.SCShareableContent.getShareableContentWithCompletionHandler_)
        if err is not None:
            raise RuntimeError(f"Could not get shareable content: {err}")
        display = next(d for d in content.displays() if d.displayID() == self._did)
        flt = SCK.SCContentFilter.alloc().initWithDisplay_excludingWindows_(display, [])
        cfg = SCK.SCStreamConfiguration.alloc().init()
        cfg.setWidth_(self.width)
        cfg.setHeight_(self.height)
        cfg.setMinimumFrameInterval_(CoreMedia.CMTimeMake(1, self.fps))
        cfg.setPixelFormat_(1111970369)  # kCVPixelFormatType_32BGRA ('BGRA')
        cfg.setShowsCursor_(False)
        cfg.setQueueDepth_(3)
        self._out = _Output.alloc().initWithSink_(self._sink)
        self._out.on_stop = lambda err: setattr(self, "stopped_error", err)
        self._stream = SCK.SCStream.alloc().initWithFilter_configuration_delegate_(flt, cfg, self._out)
        ok, err = self._stream.addStreamOutput_type_sampleHandlerQueue_error_(
            self._out, SCK.SCStreamOutputTypeScreen, _queue, None
        )
        if not ok:
            raise RuntimeError(f"addStreamOutput failed: {err}")
        (err,) = _wait(self._stream.startCaptureWithCompletionHandler_)
        if err is not None:
            raise RuntimeError(
                f"Capture failed to start: {err}\n"
                "Grant Screen Recording permission to your terminal app in "
                "System Settings > Privacy & Security > Screen & System Audio Recording."
            )

    def latest(self):
        with self._lock:
            return self._frame, self._frame_time

    def stop(self):
        if self._stream is not None:
            try:
                _wait(self._stream.stopCaptureWithCompletionHandler_)
            except Exception:
                pass
            self._stream = None
