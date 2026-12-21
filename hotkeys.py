"""Keyboard shortcuts that work everywhere in Windows, even with the app closed.

Runs as a small background process (python wiz.pyw keys). It watches the
settings file, so switching shortcuts off in the app also ends this process.
"""
import ctypes as C
import json
import os
import sys
import winreg
from ctypes import wintypes as W

ACTIONS = ("toggle", "brighter", "dimmer", "default")
DEFAULTS = {"on": False, "toggle": "Ctrl+Alt+L", "brighter": "Ctrl+Alt+PageUp",
            "dimmer": "Ctrl+Alt+PageDown", "default": "Ctrl+Alt+K"}
MODIFIERS = {"Alt": 1, "Ctrl": 2, "Shift": 4}
KEYS = {"PageUp": 0x21, "PageDown": 0x22, "End": 0x23, "Home": 0x24, "Left": 0x25, "Up": 0x26,
        "Right": 0x27, "Down": 0x28, "Insert": 0x2D}
KEYS.update({c: ord(c) for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"})
KEYS.update({f"F{n}": 0x6F + n for n in range(1, 13)})

RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
NAME = "WizControllerKeys"
MUTEX = "Local\\WizControllerKeys"


def parse(text):
    """'Ctrl+Alt+L' -> (modifier flags, key code). Raises ValueError if unusable."""
    *mods, key = text.split("+")
    if key not in KEYS or not mods or any(m not in MODIFIERS for m in mods) or set(mods) == {"Shift"}:
        raise ValueError(f"Not a usable shortcut: {text}")
    return sum(MODIFIERS[m] for m in set(mods)), KEYS[key]


def merge(values, new):
    """Take over valid shortcuts from `new`; two actions never share one."""
    trial = dict(values)
    for action in ACTIONS:
        if isinstance(new.get(action), str):
            parse(new[action])
            trial[action] = new[action]
    if len({parse(trial[a]) for a in ACTIONS}) < len(ACTIONS):
        raise ValueError("Two shortcuts are the same")
    trial["on"] = bool(new.get("on", values["on"]))
    return trial


def command(script):
    """How to start the helper without a console window."""
    exe = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return [exe if os.path.isfile(exe) else sys.executable, script, "keys"]


def start_with_windows(on, script):
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN) as key:
        if on:
            winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, " ".join(f'"{p}"' for p in command(script)))
        else:
            try:
                winreg.DeleteValue(key, NAME)
            except FileNotFoundError:
                pass


def listen(read_keys, settings_file, status_file, act):
    """Wait for shortcuts until they are switched off. read_keys() gives the current ones."""
    user, kernel = C.WinDLL("user32"), C.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes, kernel.CreateMutexW.restype = [C.c_void_p, W.BOOL, W.LPCWSTR], W.HANDLE
    kernel.CloseHandle.argtypes = [W.HANDLE]
    mutex = kernel.CreateMutexW(None, False, MUTEX)
    if C.get_last_error() == 183:             # already running
        kernel.CloseHandle(mutex)
        return
    changed, message = None, W.MSG()
    active = []

    def release():
        for i in active:
            user.UnregisterHotKey(None, i)
        active.clear()

    user.SetTimer(None, 0, 700, None)
    try:
        while True:
            try:
                stamp = os.stat(settings_file).st_mtime_ns
            except OSError:
                stamp = changed
            if stamp != changed:
                changed, keys = stamp, read_keys()
                release()
                if not keys["on"]:
                    return
                failed = []
                for i, action in enumerate(ACTIONS, 1):
                    mods, code = parse(keys[action])
                    repeat = 0 if action in ("brighter", "dimmer") else 0x4000
                    if user.RegisterHotKey(None, i, mods | repeat, code):
                        active.append(i)
                    else:
                        failed.append(action)      # another program already uses it
                with open(status_file, "w", encoding="utf8") as f:
                    json.dump(failed, f)
            if user.GetMessageW(C.byref(message), None, 0, 0) <= 0:
                return
            if message.message == 0x0312:          # WM_HOTKEY
                try:
                    act(ACTIONS[message.wParam - 1])
                except Exception:                  # bulb off or away: stay ready
                    pass
    finally:
        release()
        kernel.CloseHandle(mutex)
        try:
            os.remove(status_file)
        except OSError:
            pass
