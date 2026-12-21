"""WiZ bulb controller for PC. Local network only, no cloud, no extra packages.

Window:   double-click this file
Commands: python wiz.pyw on | off | toggle | status
          python wiz.pyw dim 40 | temp 2700 | color ff8800 | scene Cozy
          python wiz.pyw default        (the default light from Settings)
          python wiz.pyw music | screen (Ctrl+C to stop)
"""
import ipaddress
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import hotkeys
import taskbar
from music import MODES, MusicSync, light_params
from screen import ScreenSync, monitors

PORT = 38899
HERE = os.path.dirname(os.path.abspath(__file__))
UI = os.path.join(HERE, "ui")
SETTINGS = os.path.join(HERE, "settings.json")
RUNNING = os.path.join(HERE, ".running")        # address of the open app, for the shortcuts
KEY_STATUS = os.path.join(HERE, ".keys.json")   # shortcuts another program already uses

SCENES = {
    "Ocean": 1, "Romance": 2, "Sunset": 3, "Party": 4, "Fireplace": 5,
    "Cozy": 6, "Forest": 7, "Pastel colors": 8, "Bedtime": 10,
    "Warm white": 11, "Daylight": 12, "Cool white": 13, "Night light": 14,
    "Focus": 15, "Relax": 16, "True colors": 17, "TV time": 18,
    "Spring": 20, "Summer": 21, "Fall": 22, "Deep dive": 23, "Jungle": 24,
    "Mojito": 25, "Club": 26, "Christmas": 27, "Halloween": 28,
    "Candlelight": 29, "Golden white": 30, "Pulse": 31, "Steampunk": 32,
}


class BulbError(Exception):
    pass


class Bulb:
    # The default bulb, read from settings.json. It is known by its MAC, so a
    # changed IP is fine. None on the first run: then the first bulb found is used.
    mac = None
    last_ip = None               # tried first, then the whole network is searched

    def __init__(self):
        self.ip = None

    @staticmethod
    def _ask(ip, method, params, timeout=0.7, tries=3):
        """Send one command and return its result, or None if nothing answers."""
        data = json.dumps({"method": method, "params": params}).encode()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            for _ in range(tries):
                try:
                    s.sendto(data, (ip, PORT))
                    end = time.monotonic() + timeout
                    while (left := end - time.monotonic()) > 0:
                        s.settimeout(left)
                        raw, addr = s.recvfrom(4096)
                        try:
                            reply = json.loads(raw)
                        except ValueError:
                            continue
                        if addr[0] != ip or reply.get("method") != method:
                            continue
                        if "error" in reply:
                            raise BulbError(f"Bulb refused: {reply['error'].get('message')}")
                        return reply.get("result", {})
                except OSError:
                    continue
        return None

    @staticmethod
    def _local_ip():
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((Bulb.last_ip or "192.0.2.1", PORT))  # sends nothing, only picks the network card
            return s.getsockname()[0]

    @staticmethod
    def _neighbours(net):
        """Addresses on this network that Windows has already talked to."""
        try:
            table = subprocess.run(["arp", "-a"], capture_output=True, text=True, timeout=3,
                                   creationflags=subprocess.CREATE_NO_WINDOW).stdout
        except (OSError, subprocess.SubprocessError):
            return []
        found = set(re.findall(rf"\b{re.escape(net)}\.\d+\b", table))
        return sorted(found - {net + ".255"})[:40]

    @classmethod
    def search(cls, mac=None):
        """List bulbs on this network; with `mac`, stop as soon as that one answers."""
        data = json.dumps({"method": "getSystemConfig", "params": {}}).encode()
        found = {}
        try:
            local = cls._local_ip()
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                s.bind((local, 0))
                net = local.rsplit(".", 1)[0]
                start = time.monotonic()
                for turn in range(10):
                    s.sendto(data, (net + ".255", PORT))
                    # Wi-Fi often loses broadcasts, so also ask the devices this PC already
                    # knows. Never ask all 254 addresses: that flood knocks bulbs offline.
                    if turn % 3 == 0:
                        for ip in cls._neighbours(net):
                            s.sendto(data, (ip, PORT))
                    end = start + 0.4 * (turn + 1)
                    while (left := end - time.monotonic()) > 0:
                        s.settimeout(left)
                        try:
                            raw, addr = s.recvfrom(4096)
                            result = json.loads(raw)["result"]
                            bulb = {"mac": str(result["mac"]), "ip": addr[0],
                                    "kind": str(result.get("moduleName", ""))}
                        except socket.timeout:
                            break
                        except (OSError, ValueError, KeyError, TypeError):
                            continue
                        found[bulb["mac"]] = bulb
                        if mac and bulb["mac"] == mac:
                            return [bulb]
        except OSError:
            pass
        return sorted(found.values(), key=lambda b: b["mac"])

    def _find(self):
        if Bulb.mac and Bulb.last_ip:
            result = self._ask(Bulb.last_ip, "getSystemConfig", {}, tries=2)
            if result and result.get("mac") == Bulb.mac:
                return Bulb.last_ip
        for bulb in self.search(Bulb.mac):
            if Bulb.mac in (None, bulb["mac"]):
                Bulb.mac, Bulb.last_ip = bulb["mac"], bulb["ip"]
                return bulb["ip"]
        raise BulbError("Bulb not found. Is its power on, and local communication allowed in the WiZ app?")

    def call(self, method, params):
        if self.ip is None:
            self.ip = self._find()
        result = self._ask(self.ip, method, params)
        if result is None:
            self.ip = self._find()
            result = self._ask(self.ip, method, params)
        if result is None:
            self.ip = None
            raise BulbError("Bulb is not answering.")
        return result

    def status(self):
        return self.call("getPilot", {})

    def set(self, **params):
        return self.call("setPilot", params)


def rgb(hex_color):
    h = hex_color.lstrip("#")
    if len(h) != 6:
        raise ValueError("Color must look like ff8800")
    return {"r": int(h[0:2], 16), "g": int(h[2:4], 16), "b": int(h[4:6], 16)}


def clamp(value, low, high):
    return max(low, min(high, int(value)))


OPENING = ("nothing", "light", "music", "screen")    # what to do when the app opens


def load_settings():
    """Read settings.json, ignoring anything damaged. Also sets the default bulb."""
    values = {"mode": MODES[0], "speed": 75, "sensitivity": 50, "timing": 90,
              "opening": OPENING[0], "light": None,
              "screen": 0, "screen_speed": 60, "boost": 50, "screen_max": 100,
              "keys": dict(hotkeys.DEFAULTS)}
    try:
        with open(SETTINGS, encoding="utf8") as f:
            saved = json.load(f)
        merge_settings(values, saved)
        light = saved.get("light")
        if isinstance(light, dict):
            values["light"] = light_params({k: int(v) for k, v in light.items()})
        bulb = saved.get("bulb")
        if bulb and bulb.get("mac"):
            ip = str(ipaddress.IPv4Address(bulb["ip"]))
            Bulb.mac, Bulb.last_ip = str(bulb["mac"]), ip
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        pass
    return values


def merge_settings(values, new):
    for key, high in (("speed", 100), ("sensitivity", 100), ("timing", 250), ("screen", 15),
                      ("screen_speed", 100), ("boost", 100), ("screen_max", 100)):
        if key in new:
            values[key] = clamp(new[key], 0, high)
    if new.get("mode") in MODES:
        values["mode"] = new["mode"]
    if new.get("opening") in OPENING:
        values["opening"] = new["opening"]
    if isinstance(new.get("keys"), dict):
        values["keys"] = hotkeys.merge(values["keys"], new["keys"])


def apply_settings(sync, values):
    if isinstance(sync, ScreenSync):
        sync.screen, sync.speed = values["screen"], values["screen_speed"]
        sync.boost, sync.most = values["boost"], values["screen_max"]
    else:
        sync.mode, sync.speed = values["mode"], values["speed"]
        sync.sensitivity, sync.lead = values["sensitivity"], values["timing"]


def press(action, bulb, saved):
    """What a global shortcut does when the app is closed."""
    if action == "default":
        if saved["light"]:
            bulb.set(**saved["light"])
        return
    now = bulb.status()
    if action == "toggle":
        bulb.set(state=not now.get("state"))
    elif now.get("state") or action == "brighter":
        change = 10 if action == "brighter" else -10
        bulb.set(state=True, dimming=clamp(now.get("dimming", 50) + change, 10, 100))


def shortcut_helper():
    """Background process: hands shortcuts to the open app, or does them itself."""
    bulb = Bulb()
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def act(action):
        try:
            with open(RUNNING, encoding="utf8") as f:
                url = f.read().strip()
            body = json.dumps({"do": "key", "value": action}).encode()
            direct.open(urllib.request.Request(url + "api", body), timeout=1).close()
            return
        except (OSError, ValueError):
            pass                       # the app is closed
        saved = load_settings()
        press(action, bulb, saved)

    hotkeys.listen(lambda: load_settings()["keys"], SETTINGS, KEY_STATUS, act)


def start_shortcuts():
    subprocess.Popen(hotkeys.command(os.path.abspath(__file__)), close_fds=True, cwd=HERE,
                     creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)


def describe(light):
    """A saved light in words, for the Settings panel."""
    if not light:
        return None
    if "sceneId" in light:
        text = next((n for n, i in SCENES.items() if i == light["sceneId"]), "Scene")
    elif "temp" in light:
        text = f"{light['temp']} K white"
    elif "r" in light:
        text = "#%02x%02x%02x" % (light["r"], light["g"], light["b"])
    else:
        text = "Light"
    return text + (f", {light['dimming']}%" if "dimming" in light else "")


def command_line(args):
    saved = load_settings()
    bulb = Bulb()
    if args[0].lower() == "keys":
        return shortcut_helper()
    if args[0].lower() in ("music", "screen"):
        sync = (MusicSync if args[0].lower() == "music" else ScreenSync)(bulb)
        apply_settings(sync, saved)
        sync.start()
        print("Sync is on. Press Ctrl+C to stop.")
        try:
            while sync.running:
                time.sleep(0.2)
        except KeyboardInterrupt:
            sync.stop(wait=5)
        if sync.error:
            raise BulbError(sync.error)
        return
    cmd, value = args[0].lower(), " ".join(args[1:])
    if cmd in ("on", "off"):
        bulb.set(state=cmd == "on")
    elif cmd == "toggle":
        bulb.set(state=not bulb.status().get("state"))
    elif cmd == "dim":
        bulb.set(state=True, dimming=clamp(value, 10, 100))
    elif cmd == "temp":
        bulb.set(state=True, temp=clamp(value, 2200, 6500))
    elif cmd == "color":
        bulb.set(state=True, **rgb(value))
    elif cmd == "scene":
        names = {n.lower(): i for n, i in SCENES.items()}
        if value.lower() not in names:
            raise ValueError("Scenes: " + ", ".join(SCENES))
        bulb.set(state=True, sceneId=names[value.lower()])
    elif cmd == "default":
        if not saved["light"]:
            raise ValueError("No default light saved yet. Save one in the app's Settings.")
        bulb.set(**saved["light"])
    elif cmd != "status":
        raise ValueError(__doc__)
    print(json.dumps(bulb.status()))


class App:
    """Small web server on this PC only; the window is ui/index.html."""

    FILES = {"": ("index.html", "text/html; charset=utf-8"), "room.jpg": ("room.jpg", "image/jpeg"),
             "bulb.webp": ("bulb.webp", "image/webp"), "core.webp": ("core.webp", "image/webp"),
             "icon.png": ("icon.png", "image/png")}

    def __init__(self, bulb=None):
        self.settings = load_settings()
        self.bulb = bulb or Bulb()
        self.found = []              # bulbs from the last search
        self.pilot, self.error, self.sync = None, None, None
        self.pending = {}            # newest value per control, so sliders never lag
        self.wake = threading.Condition()
        self.sync_lock = threading.Lock()
        self.clients, self.last_seen = 0, None
        self.token = secrets.token_urlsafe(16)   # keeps other pages and programs out

    # ----- bulb -----
    def worker(self):
        first = True                     # connect at once when the app opens
        while True:
            with self.wake:
                if not self.pending and not first:
                    self.wake.wait(4)        # then look for changes made on the phone
                first = False
                if self.sync:
                    self.pending.clear()
                    continue
                params = self.pending.pop(next(iter(self.pending)), None) if self.pending else None
            try:
                if params:
                    self.bulb.set(**params)
                if not self.pending:
                    pilot = self.bulb.status()
                    if not self.pending and not self.sync:
                        self.pilot, self.error = pilot, None
            except (BulbError, OSError) as e:
                self.error = str(e)

    def send(self, key, **params):
        self.stop_sync(restore=False)       # a manual choice takes over from the music
        with self.wake:
            if key in ("power", "light"):
                self.pending.pop("light", None)
            self.pending[key] = params
            self.wake.notify()

    # ----- music and screen sync -----
    def start_sync(self, kind):
        with self.sync_lock:
            before = None
            if self.sync:
                if isinstance(self.sync, kind):
                    return
                before = self.sync.before        # switching: remember the original light
                self.sync.stop(restore=False)
            self.error = None
            sync = kind(type(self.bulb)())
            sync.before = before
            apply_settings(sync, self.settings)
            sync.start()
            self.sync = sync

    def stop_sync(self, restore=True, wait=0.5):
        with self.sync_lock:
            if self.sync:
                self.sync.stop(restore, wait)
                self.sync = None
        if restore:
            with self.wake:
                self.wake.notify()

    def key(self, action):
        """A global shortcut was pressed while the app is open."""
        p = self.pilot or {}
        if action == "toggle":
            self.send("power", state=not (self.sync or p.get("state")))
        elif action == "default":
            self.show_default_light()
        elif action in ("brighter", "dimmer"):
            change = 10 if action == "brighter" else -10
            if isinstance(self.sync, ScreenSync):
                self.settings["screen_max"] = clamp(self.settings["screen_max"] + change, 10, 100)
                apply_settings(self.sync, self.settings)
            elif not self.sync and (p.get("state") or change > 0):
                dim = clamp(p.get("dimming", 50) + change, 10, 100)
                self.pilot = dict(p, state=True, dimming=dim)     # so held keys add up
                self.send("dim", state=True, dimming=dim)
        else:
            raise ValueError(action)

    def set_shortcuts(self, was_on):
        """Start the helper, or let it end by itself, after the setting changed."""
        on = self.settings["keys"]["on"]
        if on != was_on:
            hotkeys.start_with_windows(on, os.path.abspath(__file__))
            if on:
                start_shortcuts()

    def save(self):
        try:
            with open(SETTINGS + ".new", "w", encoding="utf8") as f:
                json.dump(dict(self.settings, bulb={"mac": Bulb.mac, "ip": Bulb.last_ip}), f, indent=1)
            os.replace(SETTINGS + ".new", SETTINGS)      # never leaves a half-written file
        except OSError:
            pass

    # ----- defaults -----
    def use_bulb(self, mac):
        chosen = next(b for b in self.found if b["mac"] == mac)
        self.stop_sync()
        with self.wake:
            self.pending.clear()
            Bulb.mac, Bulb.last_ip = chosen["mac"], chosen["ip"]
            self.bulb, self.pilot, self.error = type(self.bulb)(), None, None
            self.wake.notify()
        self.save()

    def keep_light(self):
        if self.pilot and self.pilot.get("state"):
            self.settings["light"] = light_params(self.pilot)
            self.save()

    def show_default_light(self):
        if self.settings["light"]:
            self.send("light", **self.settings["light"])

    def opening(self):
        if self.settings["opening"] == "light":
            self.show_default_light()
        elif self.settings["opening"] == "music":
            self.start_sync(MusicSync)
        elif self.settings["opening"] == "screen":
            self.start_sync(ScreenSync)

    # ----- window -----
    def act(self, msg):
        what, value = msg["do"], msg.get("value")
        if what == "power":
            self.send("power", state=bool(value))
        elif what == "dim":
            self.send("dim", state=True, dimming=clamp(value, 10, 100))
        elif what == "temp":
            self.send("light", state=True, temp=clamp(value, 2200, 6500))
        elif what == "color":
            self.send("light", state=True, **rgb(value))
        elif what == "scene":
            self.send("light", state=True, sceneId=SCENES[value])
        elif what == "music":
            self.start_sync(MusicSync) if value else self.stop_sync()
        elif what == "screen":
            self.start_sync(ScreenSync) if value else self.stop_sync()
        elif what == "key":
            self.key(value)
        elif what == "settings":
            was_on = self.settings["keys"]["on"]
            merge_settings(self.settings, value)
            if self.sync:
                apply_settings(self.sync, self.settings)
            if msg.get("save"):
                self.save()
                self.set_shortcuts(was_on)
        elif what == "bulb":
            self.use_bulb(value)
        elif what == "keep light":
            self.keep_light()
        elif what == "default light":
            self.show_default_light()
        else:
            raise ValueError(what)

    def taken(self):
        """Shortcuts that could not be used because another program has them."""
        if not self.settings["keys"]["on"]:
            return []
        try:
            with open(KEY_STATUS, encoding="utf8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return []

    def snapshot(self):
        sync = self.sync
        if sync and not sync.running:
            self.error = sync.error or "Sync stopped."
            self.stop_sync(restore=False)
            sync = None
        p = self.pilot or {}
        return {"ip": self.bulb.ip if self.pilot else None, "error": self.error, "on": bool(p.get("state")),
                "dim": max(10, p.get("dimming", 10)), "temp": p.get("temp"),
                "rgb": [p["r"], p["g"], p["b"]] if "r" in p else None,
                "scene": next((n for n, i in SCENES.items() if i == p.get("sceneId")), None),
                "sync": ("screen" if isinstance(sync, ScreenSync) else "music") if sync else None,
                "live": sync.color if sync else None,
                "level": round(sync.level, 3) if sync else 0, "settings": self.settings,
                "light": describe(self.settings["light"]), "mac": Bulb.mac,
                "taken": self.taken()}

    def serve(self):
        app = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def page(self):
                """The path after the secret token, or None if the request is not ours."""
                prefix = f"/{app.token}/"
                host_ok = self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"
                return self.path[len(prefix):] if host_ok and self.path.startswith(prefix) else None

            def reply(self, code, body=b"", kind="text/plain"):
                self.send_response(code)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                page = self.page()
                if page == "events":
                    return self.events()
                if page == "bulbs":
                    app.found = type(app.bulb).search()
                    return self.reply(200, json.dumps(app.found).encode(), "application/json")
                if page == "screens":
                    return self.reply(200, json.dumps(monitors()).encode(), "application/json")
                if page not in app.FILES:
                    return self.reply(404)
                name, kind = app.FILES[page]
                with open(os.path.join(UI, name), "rb") as f:
                    self.reply(200, f.read(), kind)

            def do_POST(self):
                if self.page() != "api":
                    return self.reply(404)
                try:
                    size = min(int(self.headers.get("Content-Length", 0)), 4096)
                    app.act(json.loads(self.rfile.read(size)))
                    self.reply(200)
                except (ValueError, KeyError, TypeError, AttributeError, StopIteration):
                    self.reply(400)

            def events(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                app.clients += 1
                last, sent_at = None, 0
                try:
                    while True:
                        now, text = time.monotonic(), json.dumps(app.snapshot())
                        if text != last or now - sent_at > 1:
                            self.wfile.write(f"data: {text}\n\n".encode())
                            last, sent_at = text, now
                        time.sleep(0.033 if app.sync else 0.1)
                except OSError:
                    pass
                finally:
                    app.clients -= 1
                    app.last_seen = time.monotonic()

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        threading.Thread(target=self.worker, daemon=True).start()
        return f"http://127.0.0.1:{server.server_port}/{self.token}/"

    def wait_until_closed(self):
        self.last_seen = time.monotonic() + 40      # time for the window to open
        while self.clients or time.monotonic() - self.last_seen < 2.5:
            time.sleep(0.2)
        self.stop_sync(wait=3)                      # puts the old light back
        self.save()


def window():
    app = App()
    url = app.serve()
    app.opening()
    if app.settings["keys"]["on"]:
        start_shortcuts()                # does nothing if it is already running
    try:
        with open(RUNNING, "w", encoding="utf8") as f:
            f.write(url)
        show(app, url)
    finally:
        try:
            os.remove(RUNNING)
        except OSError:
            pass


def show(app, url):
    threading.Thread(target=taskbar.adopt, daemon=True, args=(
        hotkeys.command("")[0], os.path.abspath(__file__), os.path.join(UI, "icon.ico"))).start()
    for base in ("ProgramFiles(x86)", "ProgramFiles", "LocalAppData"):
        for name in (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe"):
            exe = os.path.join(os.environ.get(base, ""), name)
            if os.path.isfile(exe):
                subprocess.Popen([exe, f"--app={url}", f"--user-data-dir={os.path.join(HERE, '.window')}",
                                  "--window-size=1180,800", "--no-first-run", "--no-default-browser-check",
                                  "--disable-background-mode", "--disable-extensions", "--disable-sync"])
                return app.wait_until_closed()
    webbrowser.open(url)
    app.wait_until_closed()


if __name__ == "__main__":
    if len(sys.argv) > 1:
        try:
            command_line(sys.argv[1:])
        except (BulbError, ValueError) as e:
            sys.exit(str(e))
    else:
        window()
