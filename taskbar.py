"""Makes the app window count as "WiZ Controller" on the taskbar, not as Edge.

Windows then shows our name and icon, and "Pin to taskbar" pins this app.
"""
import ctypes as C
import os
import time
from ctypes import wintypes as W

from music import AudioError, _call, _guid, _release

APP_ID = "WizController.App"
FAMILY = "9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"      # the AppUserModel properties
COMMAND, ICON, TITLE, ID = 2, 3, 4, 5


class _Key(C.Structure):
    _fields_ = [("family", C.c_ubyte * 16), ("number", W.DWORD)]


class _Value(C.Structure):
    _fields_ = [("kind", C.c_ushort), ("pad", C.c_ushort * 3), ("text", C.c_wchar_p), ("more", C.c_void_p)]


def _store(window):
    f = C.WinDLL("shell32").SHGetPropertyStoreForWindow
    f.argtypes, f.restype = [W.HWND, C.c_void_p, C.c_void_p], C.c_long
    store = C.c_void_p()
    if f(window, _guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"), C.byref(store)) < 0:
        raise AudioError("window has no properties")
    return store


def read(window):
    """{property number: text} as Windows has it now."""
    store, out = _store(window), {}
    try:
        for number in (COMMAND, ICON, TITLE, ID):
            value = _Value()
            _call(store, 5, [C.c_void_p, C.c_void_p], C.byref(_Key(_guid(FAMILY), number)), C.byref(value))
            out[number] = value.text if value.kind == 31 else None
            C.WinDLL("ole32").PropVariantClear(C.byref(value))
    finally:
        _release(store)
    return out


def claim(window, command, icon):
    store = _store(window)
    try:
        # the ID goes last: that is when the taskbar reads the others
        for number, text in ((COMMAND, command), (ICON, icon), (TITLE, "WiZ Controller"), (ID, APP_ID)):
            _call(store, 6, [C.c_void_p, C.c_void_p], C.byref(_Key(_guid(FAMILY), number)),
                  C.byref(_Value(31, (C.c_ushort * 3)(), text)))
        _call(store, 7, [])
    finally:
        _release(store)


def find(title="WiZ Controller"):
    """Browser app windows with our title."""
    user, found = C.WinDLL("user32"), []
    kind = C.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)

    def look(window, _):
        name, text = C.create_unicode_buffer(64), C.create_unicode_buffer(128)
        user.GetClassNameW(window, name, 64)
        user.GetWindowTextW(window, text, 128)
        if name.value == "Chrome_WidgetWin_1" and text.value == title and user.IsWindowVisible(window):
            found.append(window)
        return True

    user.GetClassNameW.argtypes = user.GetWindowTextW.argtypes = [W.HWND, W.LPWSTR, C.c_int]
    user.IsWindowVisible.argtypes = [W.HWND]
    user.EnumWindows(kind(look), 0)
    return found


def adopt(python, script, icon, seconds=20):
    """Wait for the window, then give it our identity. Meant for a background thread."""
    C.WinDLL("ole32").CoInitializeEx(None, 0)
    command, end, steady = f'"{python}" "{script}"', time.monotonic() + seconds, 0
    try:
        while time.monotonic() < end and steady < 4:
            time.sleep(0.25)
            for window in find():
                try:
                    if read(window)[ID] != APP_ID:      # the browser may set its own while loading
                        claim(window, command, os.path.abspath(icon) + ",0")
                        steady = 0
                    else:
                        steady += 1
                except (AudioError, OSError):
                    pass
    finally:
        C.WinDLL("ole32").CoUninitialize()
