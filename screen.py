"""Screen sync: the bulb takes the main color of what is on screen.

Reads a tiny 64x36 copy of the screen through Windows GDI. Nothing is saved
and nothing leaves the PC except the resulting color, sent to the bulb.
"""
import ctypes as C
import socket
import time
from ctypes import wintypes as W

from music import Sender, Sync

WIDE, HIGH = 64, 36


class ScreenError(Exception):
    pass


def _dpi_aware():
    """Real pixels on scaled displays; affects the calling thread only."""
    try:
        f = C.WinDLL("user32").SetThreadDpiAwarenessContext
        f.argtypes, f.restype = [C.c_void_p], C.c_void_p
        f(C.c_void_p(-4))
    except AttributeError:
        pass


def monitors():
    """[(left, top, width, height)], main screen first."""
    _dpi_aware()
    found = []
    kind = C.WINFUNCTYPE(W.BOOL, C.c_void_p, C.c_void_p, C.POINTER(W.RECT), W.LPARAM)

    def add(_monitor, _dc, r, _data):
        r = r.contents
        found.append((r.left, r.top, r.right - r.left, r.bottom - r.top))
        return True

    C.WinDLL("user32").EnumDisplayMonitors(None, None, kind(add), 0)
    return sorted(found, key=lambda m: (m[:2] != (0, 0), m[0], m[1]))


class _Header(C.Structure):
    _fields_ = [("size", W.DWORD), ("width", W.LONG), ("height", W.LONG), ("planes", W.WORD),
                ("bits", W.WORD), ("compression", W.DWORD), ("image", W.DWORD), ("xppm", W.LONG),
                ("yppm", W.LONG), ("used", W.DWORD), ("important", W.DWORD)]


class Grabber:
    """Use from one thread only."""

    def __init__(self):
        _dpi_aware()
        self.user, self.gdi = C.WinDLL("user32"), C.WinDLL("gdi32")
        for lib, name, args, result in (
                (self.user, "GetDC", [C.c_void_p], C.c_void_p),
                (self.user, "ReleaseDC", [C.c_void_p, C.c_void_p], C.c_int),
                (self.gdi, "CreateCompatibleDC", [C.c_void_p], C.c_void_p),
                (self.gdi, "CreateDIBSection", [C.c_void_p, C.c_void_p, C.c_uint, C.c_void_p,
                                                C.c_void_p, W.DWORD], C.c_void_p),
                (self.gdi, "SelectObject", [C.c_void_p, C.c_void_p], C.c_void_p),
                (self.gdi, "SetStretchBltMode", [C.c_void_p, C.c_int], C.c_int),
                (self.gdi, "StretchBlt", [C.c_void_p] + [C.c_int] * 4 + [C.c_void_p] + [C.c_int] * 4
                 + [W.DWORD], W.BOOL),
                (self.gdi, "DeleteObject", [C.c_void_p], W.BOOL),
                (self.gdi, "DeleteDC", [C.c_void_p], W.BOOL)):
            f = getattr(lib, name)
            f.argtypes, f.restype = args, result
        self.dc = self.gdi.CreateCompatibleDC(None)
        header = _Header(C.sizeof(_Header), WIDE, -HIGH, 1, 32)
        self.bits = C.c_void_p()
        self.bitmap = self.gdi.CreateDIBSection(self.dc, C.byref(header), 0, C.byref(self.bits), None, 0)
        if not self.dc or not self.bitmap:
            raise ScreenError("Could not read the screen.")
        self.old = self.gdi.SelectObject(self.dc, self.bitmap)
        self.gdi.SetStretchBltMode(self.dc, 3)      # sample points: fast, no blending

    def grab(self, area):
        """BGRX bytes of the small copy, or None while Windows blocks it (lock screen)."""
        source = self.user.GetDC(None)
        try:
            ok = self.gdi.StretchBlt(self.dc, 0, 0, WIDE, HIGH, source, *area, 0x00CC0020)
        finally:
            self.user.ReleaseDC(None, source)
        return C.string_at(self.bits, WIDE * HIGH * 4) if ok else None

    def close(self):
        self.gdi.SelectObject(self.dc, self.old)
        self.gdi.DeleteObject(self.bitmap)
        self.gdi.DeleteDC(self.dc)


def main_color(pixels, boost=50):
    """(r, g, b, brightness 0-1). Colorful, bright parts count most, so subtitles,
    black bars and grey menus do not wash the color out."""
    blue, green, red = pixels[0::4], pixels[1::4], pixels[2::4]
    tr = tg = tb = weight = light = 0.0
    seen = 0
    for y in range(HIGH):
        i, j = y * WIDE, (y + 1) * WIDE
        rows = red[i:j], green[i:j], blue[i:j]
        if max(map(max, rows)) < 14:                # black movie bar
            continue
        for r, g, b in zip(*rows):
            top = max(r, g, b)
            seen += 1
            light += 0.3 * r + 0.59 * g + 0.11 * b
            if top < 14:
                continue
            w = 0.04 * top + (top - min(r, g, b)) * top / 128
            tr += r * w
            tg += g * w
            tb += b * w
            weight += w
    if not weight:
        return None, None, None, 0.0
    r, g, b = tr / weight, tg / weight, tb / weight
    top, low = max(r, g, b), min(r, g, b)
    # remove part of the grey; more boost gives purer colors, real greys stay white
    colorful = min(1.0, (top - low) / top * 2.5)
    low *= colorful * boost / 100 * 0.95
    span = 255 / (top - low)
    # screens show dark scenes as small numbers, so lift them to what the eye sees
    return ((r - low) * span, (g - low) * span, (b - low) * span, (light / seen / 255) ** 0.6)


class ScreenSync(Sync):
    def __init__(self, bulb):
        super().__init__(bulb)
        self.screen, self.speed, self.boost, self.most = 0, 60, 50, 100

    def _session(self):
        grabber = Grabber()
        try:
            self._loop(grabber)
        finally:
            grabber.close()

    def _loop(self, grabber):
        shown, areas, checked, last = None, [], 0.0, time.monotonic()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sender = Sender(sock, self.bulb.ip)
            while not self._stop.wait(0.04):
                now = time.monotonic()
                if now - checked > 3:               # screens can be added or change size
                    areas, checked = monitors(), now
                area = areas[min(self.screen, len(areas) - 1)] if areas else None
                pixels = grabber.grab(area) if area else None
                if pixels:
                    r, g, b, light = main_color(pixels, self.boost)
                    if r is None:                   # black screen: keep the color, go dark
                        r, g, b = shown[:3] if shown else (255, 170, 90)
                    target = (r, g, b, light)
                    if shown is None:
                        shown = target
                    # a scene cut should jump, small changes should glide
                    step = max(abs(a - c) for a, c in zip(target[:3], shown[:3])) / 255
                    slow = 0.9 - 0.0085 * self.speed
                    slow *= 1 - 0.6 * min(1.0, step + abs(light - shown[3]))
                    k = 1 - 0.5 ** ((now - last) / max(slow * 0.5, 0.01))
                    shown = tuple(s + k * (t - s) for s, t in zip(shown, target))
                    self.level = shown[3]
                    dim = 10 + (max(10, self.most) - 10) * min(1.0, shown[3])
                    self.color = tuple(max(0, min(255, round(c))) for c in shown[:3]) + (round(dim),)
                last = now
                sender.update(self.color, now, gap=0.06)
                sender.check(now)
