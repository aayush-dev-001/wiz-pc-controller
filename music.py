"""Music sync: listens to whatever the PC is playing and drives the bulb.

Uses Windows' own loopback capture (WASAPI) through ctypes, so no microphone
and no extra packages are needed.
"""
import cmath
import colorsys
import ctypes as C
import json
import math
import socket
import threading
import time
import uuid
from array import array

RATE = 12000                 # low rate, mono: plenty for beats, very light on CPU
BLOCK = RATE // 100          # 10 ms
SILENCE = 0.0008
MODES = ("Beat colors", "Bass / Mid / High", "Smooth flow")


# ---------- Windows audio capture ----------

class AudioError(Exception):
    pass


class _Format(C.Structure):
    _pack_ = 1
    _layout_ = "ms"
    _fields_ = [("tag", C.c_ushort), ("channels", C.c_ushort), ("rate", C.c_uint),
                ("bytes_per_sec", C.c_uint), ("align", C.c_ushort),
                ("bits", C.c_ushort), ("extra", C.c_ushort)]


def _guid(text):
    return (C.c_ubyte * 16).from_buffer_copy(uuid.UUID(text).bytes_le)


def _call(obj, index, types, *args):
    """Call method number `index` of a COM object."""
    table = C.cast(obj, C.POINTER(C.POINTER(C.c_void_p))).contents
    hr = C.WINFUNCTYPE(C.c_long, C.c_void_p, *types)(table[index])(obj, *args)
    if hr < 0:
        raise AudioError(f"Windows audio error 0x{hr & 0xFFFFFFFF:08X}")
    return hr


def _release(obj):
    if obj:
        table = C.cast(obj, C.POINTER(C.POINTER(C.c_void_p))).contents
        C.WINFUNCTYPE(C.c_ulong, C.c_void_p)(table[2])(obj)


class Loopback:
    """Captures the default output device. Use from one thread only."""

    def __init__(self):
        self.ole = C.WinDLL("ole32")
        self.ole.CoTaskMemFree.argtypes = [C.c_void_p]
        self.ole.CoInitializeEx(None, 0)
        self.enum, self.client, self.capture = C.c_void_p(), C.c_void_p(), C.c_void_p()
        self.device_id = None
        try:
            hr = self.ole.CoCreateInstance(
                _guid("BCDE0395-E52F-467C-8E3D-C4579291692E"), None, 23,
                _guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), C.byref(self.enum))
            if hr < 0:
                raise AudioError("Windows audio is not available")
            self.open()
        except Exception:
            self.close()
            raise

    def _default(self):
        device, text = C.c_void_p(), C.c_void_p()
        _call(self.enum, 4, [C.c_int, C.c_int, C.c_void_p], 0, 0, C.byref(device))
        try:
            _call(device, 5, [C.c_void_p], C.byref(text))
            name = C.wstring_at(text.value)
            self.ole.CoTaskMemFree(text)
        except Exception:
            _release(device)
            raise
        return device, name

    def open(self):
        self._drop()
        device, name = self._default()
        try:
            _call(device, 3, [C.c_void_p, C.c_uint, C.c_void_p, C.c_void_p],
                  _guid("1CB9AD4C-DBFA-4C32-B178-C2F568A703B2"), 23, None, C.byref(self.client))
        finally:
            _release(device)
        fmt = _Format(1, 1, RATE, RATE * 2, 2, 16, 0)
        flags = 0x00020000 | 0x80000000 | 0x08000000   # loopback, let Windows convert
        _call(self.client, 3, [C.c_int, C.c_uint, C.c_longlong, C.c_longlong, C.c_void_p, C.c_void_p],
              0, flags, 2_000_000, 0, C.byref(fmt), None)
        _call(self.client, 14, [C.c_void_p, C.c_void_p],
              _guid("C8ADBD64-E71E-48A0-A4DE-185C395CD317"), C.byref(self.capture))
        _call(self.client, 10, [])
        self.device_id = name

    def follow_default(self):
        """Reopen if the user switched speakers/headphones."""
        device, name = self._default()
        _release(device)
        if name != self.device_id:
            self.open()

    def read(self):
        out = array("h")
        while True:
            size = C.c_uint()
            _call(self.capture, 5, [C.c_void_p], C.byref(size))
            if not size.value:
                return out
            data, frames, flags = C.c_void_p(), C.c_uint(), C.c_uint()
            _call(self.capture, 3, [C.c_void_p] * 5,
                  C.byref(data), C.byref(frames), C.byref(flags), None, None)
            n = frames.value * 2
            out.frombytes(bytes(n) if flags.value & 2 else C.string_at(data, n))
            _call(self.capture, 4, [C.c_uint], frames.value)

    def _drop(self):
        _release(self.capture)
        _release(self.client)
        self.capture, self.client = C.c_void_p(), C.c_void_p()

    def close(self):
        self._drop()
        _release(self.enum)
        self.enum = C.c_void_p()
        self.ole.CoUninitialize()


# ---------- sound -> beats and levels ----------

class Analyzer:
    """Splits sound into bass/mid/high and finds kicks and snares, 10 ms at a time."""

    def __init__(self):
        self.k_low = 1 - math.exp(-2 * math.pi * 150 / RATE)
        self.k_mid = 1 - math.exp(-2 * math.pi * 2000 / RATE)
        self.a = self.b = self.m = 0.0
        self.peaks = [SILENCE * 3] * 4
        self.env = [0.0] * 3                       # bass, mid, high
        self.avg = [0.0] * 3
        self.past = [[0.0] * 3 for _ in range(4)]  # last 40 ms, to see sudden rises
        self.since_kick = self.since_hit = 1.0

    def feed(self, block, sensitivity=50):
        a, b, m, k_low, k_mid = self.a, self.b, self.m, self.k_low, self.k_mid
        s_bass = s_mid = s_high = s_all = 0.0
        for v in block:
            x = v / 32768
            a += k_low * (x - a)
            b += k_low * (a - b)
            m += k_mid * (x - m)
            s_bass += b * b
            s_mid += (m - b) * (m - b)
            s_high += (x - m) * (x - m)
            s_all += x * x
        self.a, self.b, self.m = a, b, m
        rms = [math.sqrt(s / len(block)) for s in (s_bass, s_mid, s_high, s_all)]

        # automatic volume: levels are relative to the recent loudest moment
        self.peaks = [max(r, p * 0.9985, SILENCE * 3) for r, p in zip(rms, self.peaks)]
        bass, mid, high, level = (r / p for r, p in zip(rms, self.peaks))

        self.env = [max(r, e * 0.88) for r, e in zip(rms, self.env)]
        need = 1.75 - sensitivity / 100 * 0.7
        jump = 1.6 - sensitivity / 100 * 0.5
        old = [min(p[i] for p in self.past) for i in range(3)]
        rise = [e > avg * need and e > o * jump
                for e, avg, o in zip(self.env, self.avg, old)]
        silent = rms[3] < SILENCE
        step = BLOCK / RATE
        self.since_kick += step
        self.since_hit += step
        kick = rise[0] and bass > 0.35 and not silent and self.since_kick > 0.2 \
            and self.since_hit > 0.06      # a kick right on a snare is one hit, not two
        # a snare or clap is a sudden jump in mids and highs together
        snare = (rise[1] and rise[2] and mid > 0.4 and high > 0.4 and not silent
                 and not kick and self.since_hit > 0.14)
        if kick:
            self.since_kick = 0.0
        if kick or snare:
            self.since_hit = 0.0
        self.avg = [v + 0.015 * (r - v) for v, r in zip(self.avg, rms)]
        self.past = self.past[1:] + [self.env]
        if silent:
            bass = mid = high = level = 0.0
        return {"beat": kick or snare, "kick": kick, "snare": snare,
                "power": bass if kick else max(mid, high),
                "bass": bass, "mid": mid, "high": high, "level": level}


# ---------- rhythm -> flashes ahead of time ----------

class Predictor:
    """Learns the rhythm and fires each repeating hit `lead` seconds early, which
    cancels the delay of Wi-Fi and the bulb. Anything it cannot predict still
    flashes the moment it is heard."""

    PERIODS = [0.16 * 1.006 ** i for i in range(270)]    # beats, or half beats in busy songs

    def __init__(self):
        self.hits = []        # (time, sound) heard in the last 8 s
        self.planned = []     # (time, sound) still to be fired
        self.fired = []       # times of early flashes not yet heard
        self.period = None

    def _learn(self):
        self.period = None
        times = [t for t, _ in self.hits]
        if len(times) < 6:
            return
        weight = [0.3 + h["power"] for _, h in self.hits]
        total, base = sum(weight), times[-1]
        score = [abs(sum(w * cmath.exp(2j * math.pi * (t - base) / p)
                         for t, w in zip(times, weight))) / total for p in self.PERIODS]
        best = max(score)
        if best < 0.75:
            return
        # shorter periods fit just as well, so take the longest good one
        good = [i for i, v in enumerate(score) if v > 0.93 * best]
        i = good[-1]
        while i and score[i - 1] > score[i]:
            i -= 1
        period = self.PERIODS[i]
        # fine tune with a straight line through the hits that sit on the beat
        mean = sum(w * cmath.exp(2j * math.pi * (t - base) / period) for t, w in zip(times, weight))
        phase = base + cmath.phase(mean) / (2 * math.pi) * period
        points = [(round((t - phase) / period), t) for t in times]
        points = [(k, t) for k, t in points if abs(t - phase - k * period) < 0.12 * period]
        if len(points) >= 4:
            mk = sum(k for k, _ in points) / len(points)
            mt = sum(t for _, t in points) / len(points)
            spread = sum((k - mk) ** 2 for k, _ in points)
            if spread:
                period = sum((k - mk) * (t - mt) for k, t in points) / spread
        self.period = period

    def step(self, now, sound, lead):
        """Take what was just heard, return what the light should react to."""
        out = sound
        if sound["beat"]:
            self.hits = [h for h in self.hits if now - h[0] < 8] + [(now, sound)]
            early = [t for t in self.fired if abs(now - t) < 0.07]
            if early:                      # this one already flashed
                self.fired.remove(early[0])
                out = dict(sound, beat=False, kick=False, snare=False)
            self.planned = [p for p in self.planned if abs(p[0] - now) > 0.07]
            self._learn()
            if self.period and lead > 0:
                # plan a repeat only if the same kind of hit came 2, 4 or 8 steps ago
                for steps in (2, 4, 8):
                    gap = steps * self.period
                    same = [t for t, h in self.hits
                            if abs(now - gap - t) < 0.045 and h["kick"] == sound["kick"]]
                    if same:
                        self.planned.append(((now + same[0] + gap) / 2 + gap, sound))
                        break
        if any(now - t > 0.09 for t in self.fired):    # expected hit never came: a break
            self.fired.clear()
            self.planned.clear()
        due = [p for p in self.planned if p[0] - lead <= now]
        if due:
            self.planned = [p for p in self.planned if p[0] - lead > now]
            when, hit = due[-1]
            if when > now + 0.01:
                self.fired.append(when)
                out = dict(sound, beat=True, kick=hit["kick"], snare=hit["snare"],
                           power=hit["power"], bass=max(sound["bass"], hit["bass"]))
        return out


# ---------- beats and levels -> light ----------

class Painter:
    def __init__(self):
        self.hue, self.flash, self.white, self.smooth = 0.0, 0.0, 0.0, 0.0
        self.rgb = [0.0, 0.0, 0.0]
        self.since_color = self.since_kick = 1.0

    def paint(self, sound, mode, speed=75):
        """Return (r, g, b, brightness 10-100). speed 0-100: how fast a flash dies."""
        step = BLOCK / RATE
        level = sound["level"]
        fade = math.exp(-step / (0.16 - 0.0013 * speed))
        self.flash *= fade
        self.white *= fade
        self.since_color += step
        self.since_kick += step
        if sound["kick"]:
            self.since_kick = 0.0
            self.white = 0.0
        elif sound["snare"]:              # snare/clap: white crack over the color
            self.flash = max(self.flash, 0.6 + 0.35 * sound["power"])
            self.white = 0.75
        if self.since_kick < 0.045:       # follow the hit up: hard kick = full, soft = small
            self.flash = max(self.flash, 0.3 + 0.7 * sound["bass"] ** 1.5)
        # new color on strong kicks; weak off-beats only flash, so the main beat stands out
        strong = self.since_kick < 0.045 and sound["bass"] > 0.7 and self.since_color > 0.3
        if mode == MODES[0] and (strong or (sound["beat"] and self.since_color > 0.8)):
            self.hue = (self.hue + 0.382) % 1
            self.since_color = 0.0
        self.smooth += 0.04 * (level - self.smooth)

        if mode == MODES[1]:
            target = [sound["bass"] ** 2, sound["mid"] ** 2, sound["high"] ** 2]
            self.rgb = [c + 0.4 * (t - c) for c, t in zip(self.rgb, target)]
            top = max(self.rgb)
            rgb = [c / top for c in self.rgb] if top > 0.02 else [0.2, 0.2, 1.0]
            bright = 10 + 90 * max(self.flash, 0.5 * level ** 2)
        elif mode == MODES[2]:
            self.hue = (self.hue + step * (0.02 + 0.12 * self.smooth)) % 1
            rgb = colorsys.hsv_to_rgb(self.hue, 1, 1)
            bright = 20 + 80 * self.smooth
        else:
            rgb = colorsys.hsv_to_rgb(self.hue, 1 - self.white, 1)
            bright = 10 + 90 * max(self.flash, 0.2 * self.smooth)   # dark between hits
        return tuple(round(c * 255) for c in rgb) + (max(10, min(100, round(bright))),)


def light_params(p):
    """Turn a bulb status into the command that brings that light back."""
    params = {"state": True}
    if "dimming" in p:
        params["dimming"] = max(10, p["dimming"])
    if p.get("sceneId"):
        params["sceneId"] = p["sceneId"]
    elif "temp" in p:
        params["temp"] = p["temp"]
    else:
        params.update({k: p[k] for k in ("r", "g", "b", "c", "w") if k in p})
    return params


class Sender:
    """Sends colors to all bulbs without waiting, and notices when none answers."""

    PORT = 38899

    def __init__(self, sock, bulbs):
        sock.setblocking(False)
        self.sock, self.bulbs = sock, bulbs
        self.refused = {}     # per address: colors refused in a row
        self.sent, self.sent_at, self.heard = None, 0.0, time.monotonic()

    def update(self, color, now, gap, urgent=False):
        due = color != self.sent and now - self.sent_at >= gap
        if not (urgent or due or now - self.sent_at > 1):
            return
        r, g, b, dim = self.sent = color
        self.sent_at = now
        white = {"state": True, "dimming": dim}
        full, plain = (json.dumps({"method": "setPilot", "params": p}).encode()
                       for p in ({**white, "r": r, "g": g, "b": b}, white))
        for ip in self.bulbs.ips:
            try:       # white bulbs refuse colors, so they only get the brightness
                self.sock.sendto(plain if self.refused.get(ip, 0) >= 3 else full, (ip, self.PORT))
            except OSError:
                pass

    def check(self, now):
        try:
            while True:
                raw, (ip, _) = self.sock.recvfrom(2048)
                self.heard = now
                if self.refused.get(ip, 0) < 3:
                    self.refused[ip] = self.refused.get(ip, 0) + 1 if b'"error"' in raw else 0
        except OSError:
            pass
        if now - self.heard > 5:
            raise ConnectionError("Bulb is not answering.")


class Sync:
    """Drives the bulb from its own thread. Read .error, .running, .color and
    .level from outside. Subclasses do the work in _session()."""

    def __init__(self, bulb):
        self.bulb = bulb
        self.color, self.level, self.error = (0, 0, 0, 10), 0.0, None
        self.before = None    # the light to put back afterwards
        self.restore = True
        self._stop = threading.Event()
        self._thread = None

    @property
    def running(self):
        return bool(self._thread and self._thread.is_alive())

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self, restore=True, wait=0.5):
        self.restore = restore
        self._stop.set()
        if self._thread:
            self._thread.join(wait)

    def _run(self):
        try:
            now = self.bulb.remember()        # also finds the bulbs' addresses
            self.before = self.before or now
            self._session()
        except Exception as e:
            self.error = str(e) or type(e).__name__
        finally:
            if self.before and self.restore:
                try:
                    self.bulb.put_back(self.before)
                except Exception as e:
                    self.error = self.error or str(e)


class MusicSync(Sync):
    GAP = 0.04    # seconds between ordinary updates; beats go out at once

    def __init__(self, bulb):
        super().__init__(bulb)
        self.mode, self.sensitivity, self.speed = MODES[0], 50, 75
        self.lead = 90        # ms: how much earlier than the beat to send the flash
        self.beats = 0

    def _session(self):
        audio = Loopback()
        try:
            self._loop(audio)
        finally:
            audio.close()

    def _loop(self, audio):
        analyzer, predictor, painter, buffer = Analyzer(), Predictor(), Painter(), array("h")
        now = time.monotonic()
        last_sound = last_check = now
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sender = Sender(sock, self.bulb)
            while not self._stop.is_set():
                time.sleep(0.002)
                now = time.monotonic()
                try:
                    if now - last_check > 2:
                        last_check = now
                        audio.follow_default()
                    got = audio.read()
                except AudioError:          # device unplugged or changed: try again
                    if self._stop.wait(0.5):
                        return
                    audio.open()
                    continue
                if got:
                    buffer.extend(got)
                    last_sound = now
                elif now - last_sound > 0.1:   # nothing is playing
                    buffer.extend(array("h", bytes(BLOCK * 2)))
                    last_sound = now - 0.08
                if len(buffer) > BLOCK * 15:   # never fall behind the music
                    del buffer[:-BLOCK * 2]
                beat = None
                while len(buffer) >= BLOCK:
                    sound = analyzer.feed(buffer[:BLOCK], self.sensitivity)
                    del buffer[:BLOCK]
                    self.level = sound["level"]
                    if sound["beat"]:
                        self.beats += 1
                    sound = predictor.step(now - len(buffer) / RATE, sound, self.lead / 1000)
                    self.color = painter.paint(sound, self.mode, self.speed)
                    if sound["beat"]:
                        beat = self.color     # send the hit at once, not its fade
                flash = beat if self.mode != MODES[2] else None
                sender.update(flash or self.color, now, self.GAP, urgent=bool(flash))
                sender.check(now)
