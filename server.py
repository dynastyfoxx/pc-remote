"""HTTP / WebSocket server the phone talks to.

Security model (see auth.py): per-device tokens approved on the PC, roles, optional PIN for
dangerous actions, brute-force lock, audit log, strict headers + CSP, share-folder jail."""
import asyncio
import json
import mimetypes
import os
import sys
import re
import secrets
import shutil
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from urllib.parse import quote

import numpy as np
from aiohttp import WSMsgType, web

import assets
import auth as authmod
import automation
import inputctl
import logs
import netinfo
import screen
import sysctl
import socket
import engine
import updater
import winctl
from config import VERSION, resource

OPEN_PATHS = {"/", "/privacy", "/manifest.json", "/icon.png", "/api/pair", "/api/pair/status", "/api/changelog"}
TOKEN_RE = re.compile(r"^[A-Za-z0-9_\-]{0,100}$")
IMG_INLINE = {"image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp"}
RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
BAD_CHARS = set('<>:"/\\|?*') | {chr(i) for i in range(32)}


# ------------------------------------------------------------- helpers ----
class Bucket:
    """Token bucket: a runaway/malicious client cannot flood input injection."""

    def __init__(self, rate, burst):
        self.rate, self.burst, self.tokens, self.t = rate, burst, burst, time.monotonic()

    def take(self):
        now = time.monotonic()
        self.tokens = min(self.burst, self.tokens + (now - self.t) * self.rate)
        self.t = now
        if self.tokens >= 1:
            self.tokens -= 1
            return True
        return False


def safe_filename(name, strict=False):
    """strict: reject bad names (rename/mkdir). otherwise: repair them (uploads)."""
    raw = str(name or "").strip()
    if strict and (not raw or raw in (".", "..") or any(c in BAD_CHARS for c in raw)):
        raise ValueError("اسم غير صالح")                  # strict: "a/b", "..\\x", "a:b" are errors, not repaired
    n = raw.replace("\\", "/").split("/")[-1].strip()
    n = "".join("_" if c in BAD_CHARS else c for c in n).rstrip(". ")[:120] or "file"
    if n.split(".")[0].lower() in RESERVED:
        n = "_" + n
    return n


def client_ip(request):
    ip = request.remote or ""
    if netinfo.ip_kind(ip) == "local":              # tailscale serve / local proxy: trust its header
        xff = request.headers.get("X-Forwarded-For", "")
        if xff:
            ip = xff.split(",")[0].strip()
    return ip


def jerr(e, status=500):
    return web.json_response({"ok": False, "error": str(e)}, status=status)


def need(request, cap):
    if not authmod.can(request["dev"]["role"], cap):
        logs.audit("denied", dev=request["dev"]["name"], cap=cap, path=request.path)
        raise web.HTTPForbidden(text=json.dumps({"ok": False, "error": "هذا الجهاز لا يملك الصلاحية"}),
                                content_type="application/json")


async def read_json(request):
    try:
        d = await request.json()
    except Exception:
        raise web.HTTPBadRequest(text='{"ok":false,"error":"bad json"}', content_type="application/json")
    if not isinstance(d, dict):
        raise web.HTTPBadRequest(text='{"ok":false,"error":"bad json"}', content_type="application/json")
    return d


async def pin_gate(request, d):
    """None when allowed; otherwise the response asking for / rejecting the PIN."""
    hub = request.app["hub"]
    if not hub.auth.has_pin():
        return None
    ok, locked = await asyncio.get_running_loop().run_in_executor(
        None, hub.auth.check_pin, request["ip"], str(d.get("pin", "")))
    if ok:
        return None
    msg = "PIN مقفل مؤقتاً بعد محاولات خاطئة" if locked else ("PIN غير صحيح" if d.get("pin") else "أدخل PIN")
    return web.json_response({"ok": False, "need_pin": True, "error": msg}, status=403)


# ------------------------------------------------------------------ hub ----
class Hub:
    """Who is connected + global on/off switch. Touched from the server thread and the GUI."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.auth = authmod.Auth(cfg, audit=logs.audit, on_revoke=self._revoked)
        self.enabled = True
        self.conns = {}
        self.on_change = None      # () -> None
        self.on_pair = None        # (rid) -> None   a phone asks to pair: show the approval dialog
        self.on_privacy = None     # (bool) -> (ok, msg)   runs on the GUI thread
        self.privacy = False
        self.loop = None
        self._n = 0
        self._lock = threading.Lock()
        self.audio = AudioHub()

    def add(self, kind, ip, name=None, ws=None, dev=None):
        with self._lock:
            self._n += 1
            c = {"id": self._n, "kind": kind, "ip": ip, "name": name or ip, "ws": ws, "dev": dev,
                 "since": time.time(), "kill": False}
            self.conns[c["id"]] = c
        self._changed()
        return c

    def remove(self, cid):
        with self._lock:
            self.conns.pop(cid, None)
        self._changed()

    def count(self, kind):
        with self._lock:
            return sum(1 for c in self.conns.values() if c["kind"] == kind)

    def devices(self):
        """Everyone connected (watching or controlling), one entry per device."""
        with self._lock:
            seen = {}
            for c in self.conns.values():
                d = seen.setdefault(c["dev"] or c["ip"], {"dev": c["dev"], "ip": c["ip"], "name": c["name"],
                                                          "since": c["since"], "kinds": set()})
                d["kinds"].add(c["kind"])
                d["since"] = min(d["since"], c["since"])
            out = []
            for d in seen.values():
                d["control"] = "ws" in d["kinds"]
                d["kinds"] = sorted(d["kinds"])
                out.append(d)
            return out

    def _changed(self):
        if self.on_change:
            try:
                self.on_change()
            except Exception:
                pass

    async def _kick(self, pred):
        with self._lock:
            cs = [c for c in self.conns.values() if pred(c)]
        for c in cs:
            c["kill"] = True
            if c["ws"] is not None:
                try:
                    await c["ws"].close(code=4000)
                except Exception:
                    pass

    async def kick_all(self):
        await self._kick(lambda c: True)

    def _revoked(self, dev_id):
        if self.loop:
            asyncio.run_coroutine_threadsafe(self._kick(lambda c: c["dev"] == dev_id), self.loop)

    def set_privacy(self, on):
        if not self.cfg["privacy_feature"]:
            return False, "ميزة الخصوصية معطّلة من برنامج الكمبيوتر"
        if not self.on_privacy:
            return False, "غير متاح"
        ok, msg = self.on_privacy(bool(on))
        if ok:
            self.privacy = bool(on)
        return ok, msg


# ---------------------------------------------------------------- audio ----
def _mulaw(x):
    x = np.clip(x, -1.0, 1.0)
    y = np.sign(x) * np.log1p(255.0 * np.abs(x)) / np.log1p(255.0)
    return np.round((y + 1.0) * 127.5).astype(np.uint8)


def _lowpass_2x(data):
    """Hann 3-tap anti-aliasing low-pass [0.25, 0.5, 0.25] before 2x decimation (48k -> 24k)."""
    padded = np.vstack([data[:1], data, data[-1:]])
    filt = 0.25 * padded[:-2] + 0.5 * padded[1:-1] + 0.25 * padded[2:]
    return filt[0::2]


def _lowpass_3x_mono(data):
    """5-tap symmetric low-pass before 3x decimation to mono (48k -> 16k)."""
    mono = data.mean(axis=1)
    padded = np.concatenate([mono[:2], mono, mono[-2:]])
    filt = (0.1 * padded[:-4] + 0.2 * padded[1:-3] + 0.4 * padded[2:-2]
            + 0.2 * padded[3:-1] + 0.1 * padded[4:])
    return filt[0::3]


def _encode(data, mode):
    """data: float32 (frames, 2) @ 48 kHz.
    mode 0 = 48 kHz 16-bit stereo (uncompressed studio quality)
    mode 1 = 24 kHz 16-bit stereo (anti-aliased, zero mu-law hiss)
    mode 2 = 16 kHz 16-bit mono (anti-aliased, lightweight clean voice/media)
    """
    if mode == 0:
        return (np.clip(data, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
    if mode == 1:
        half = _lowpass_2x(data)
        return (np.clip(half, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
    low = _lowpass_3x_mono(data)
    return (np.clip(low, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()


def _set_nodelay(request):
    try:
        tr = request.transport
        sock = tr.get_extra_info("socket") if tr else None
        if sock is not None:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except Exception:
        pass


class AudioHub:
    """Captures what the PC is playing (WASAPI loopback) and fans it out to listeners."""
    RATE, FRAMES = 48000, 960       # 20 ms chunks at studio 48 kHz for ultra-low latency
    HEAD = ({"rate": 48000, "ch": 2, "fmt": "s16"}, {"rate": 24000, "ch": 2, "fmt": "s16"},
            {"rate": 16000, "ch": 1, "fmt": "s16"})

    def __init__(self):
        self.subs = {}               # queue -> mode
        self.running = False
        self.error = None
        self.loop = None
        self.lock = threading.Lock()

    def subscribe(self, loop, mode=0):
        q = asyncio.Queue(maxsize=10)     # max ~200 ms jitter cushion: prevents Wi-Fi underrun clicks
        with self.lock:
            self.loop = loop
            self.subs[q] = mode if mode in (0, 1, 2) else 0
            if not self.running:
                self.running = True
                self.error = None
                threading.Thread(target=self._capture, daemon=True).start()
        return q

    def unsubscribe(self, q):
        with self.lock:
            self.subs.pop(q, None)

    def _push(self, enc):
        with self.lock:
            items = list(self.subs.items())
        for q, mode in items:
            pcm = enc.get(mode)
            if pcm is None:
                continue
            if q.full():
                try:
                    q.get_nowait()
                except Exception:
                    pass
            q.put_nowait(pcm)

    @staticmethod
    def _read_exact(stream, nbytes):
        buf = bytearray()
        while len(buf) < nbytes:
            chunk = stream.read(nbytes - len(buf))
            if not chunk:
                return None
            buf.extend(chunk)
        return bytes(buf)

    def _capture_mac(self):
        import numpy as np
        import subprocess
        import collections
        ff = engine.find_ffmpeg()
        if not ff:
            self.error = "FFmpeg غير مثبّت لالتقاط صوت الماك"
            with self.lock:
                self.running = False
            return
        idx = engine.find_mac_audio_index(ff)
        if idx is None:
            self.error = "ثبّت BlackHole لبث صوت الماك: brew install blackhole-2ch ثم اختره في Multi-Output Device"
            with self.lock:
                self.running = False
            return
        cmd = [
            ff, "-hide_banner", "-loglevel", "error",
            "-fflags", "nobuffer", "-flags", "low_delay",
            "-f", "avfoundation", "-i", f":{idx}",
            "-ac", "2", "-ar", str(self.RATE), "-f", "s16le",
            "-flush_packets", "1", "pipe:1",
        ]
        nbytes = self.FRAMES * 2 * 2
        proc = None
        err_tail = collections.deque(maxlen=6)

        def _drain_err(pipe):
            try:
                for line in iter(pipe.readline, b""):
                    txt = line.decode("utf-8", "replace").strip()
                    if txt:
                        err_tail.append(txt)
            except Exception:
                pass

        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            threading.Thread(target=_drain_err, args=(proc.stderr,), daemon=True).start()
            while True:
                with self.lock:
                    modes = set(self.subs.values())
                    if not modes:
                        return
                raw = self._read_exact(proc.stdout, nbytes)
                if raw is None:
                    if err_tail:
                        self.error = err_tail[-1]
                    elif proc.poll() not in (None, 0):
                        self.error = f"توقف FFmpeg لالتقاط صوت الماك (code={proc.returncode})"
                    break
                data = (np.frombuffer(raw, dtype="<i2").astype("float32") / 32768.0).reshape(-1, 2)
                enc = {m: _encode(data, m) for m in modes}
                if self.loop:
                    self.loop.call_soon_threadsafe(self._push, enc)
        except Exception as e:
            logs.error("mac audio capture error", exc=True)
            self.error = str(e)
        finally:
            if proc is not None:
                try:
                    proc.terminate()
                    proc.wait(timeout=2)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
            with self.lock:
                self.running = False

    def _capture(self):
        import ctypes
        import traceback
        if sys.platform == "darwin":
            self._capture_mac()
            return
        try:
            import soundcard as sc       # must come first: it initialises COM itself on first import
            ctypes.windll.ole32.CoInitializeEx(None, 0)
            spk = sc.default_speaker()
            try:
                mic = sc.get_microphone(id=spk.id, include_loopback=True)
            except Exception:
                mic = sc.get_microphone(id=str(spk.name), include_loopback=True)
            import queue as _qmod
            raw_q = _qmod.Queue(maxsize=8)
            stop_ev = threading.Event()

            def _encoder_worker():
                while not stop_ev.is_set():
                    try:
                        data, modes = raw_q.get(timeout=0.2)
                    except _qmod.Empty:
                        continue
                    try:
                        enc = {m: _encode(data, m) for m in modes}
                        if self.loop:
                            self.loop.call_soon_threadsafe(self._push, enc)
                    except Exception:
                        pass

            enc_thread = threading.Thread(target=_encoder_worker, daemon=True)
            enc_thread.start()
            try:
                rec_ctx = mic.recorder(samplerate=self.RATE, channels=2, blocksize=self.FRAMES)
            except TypeError:
                rec_ctx = mic.recorder(samplerate=self.RATE, channels=2)
            try:
                with rec_ctx as rec:
                    while True:
                        with self.lock:
                            modes = set(self.subs.values())
                            if not modes:
                                self.running = False      # check + clear under one lock: no lost wake-up
                                return
                        data = rec.record(numframes=self.FRAMES)
                        if raw_q.full():
                            try:
                                raw_q.get_nowait()
                            except _qmod.Empty:
                                pass
                        raw_q.put_nowait((data, modes))
            finally:
                stop_ev.set()
        except Exception:
            logs.error("audio capture error", exc=True)
            self.error = traceback.format_exc().strip().splitlines()[-1]
            with self.lock:
                self.running = False
        finally:
            try:
                ctypes.windll.ole32.CoUninitialize()
            except Exception:
                pass


# ----------------------------------------------------------- middleware ----
@web.middleware
async def guard(request, handler):
    hub = request.app["hub"]
    ip = request["ip"] = client_ip(request)
    if request.path in ("/api/desktop/state", "/api/desktop/action"):
        if (request.remote not in ("127.0.0.1", "::1")
                or request.headers.get("X-Forwarded-For")
                or request.headers.get("Origin")
                or request.headers.get("X-Bridge-Local") != "1"):
            return web.Response(status=403, text="local desktop only")
        return await handler(request)
    if not netinfo.ip_allowed(ip, hub.cfg["allow_lan"]):
        return web.Response(status=403, text="forbidden")
    if request.path in OPEN_PATHS:
        return await handler(request)
    if hub.auth.locked(ip):
        return web.Response(status=429, text="too many attempts")
    tok = request.query.get("t") or request.headers.get("X-PCR-Token", "")
    dev = hub.auth.verify(tok)
    if dev is None:
        hub.auth.fail(ip)
        logs.audit("auth_fail", ip=ip, path=request.path)
        return web.Response(status=401, text="unauthorized")
    if not hub.enabled:
        return web.Response(status=503, text="paused")
    request["dev"] = dev
    if request.path not in ("/api/unlock", "/api/ping", "/api/logout"):
        if hub.auth.is_idle(dev["id"]):
            return web.json_response({"ok": False, "need_pin": True, "idle_locked": True, "error": "انتهت مهلة الخمول، أدخل PIN"}, status=403)
        hub.auth.touch_active(dev["id"])
    return await handler(request)


async def sec_headers(request, response):
    h = response.headers
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("Referrer-Policy", "no-referrer")          # the token lives in the URL: never leak it
    h.setdefault("X-Frame-Options", "DENY")
    h.setdefault("Cross-Origin-Resource-Policy", "same-origin")
    h.setdefault("Cache-Control", "no-store")


# --------------------------------------------------------------- pages ----
_INDEX = None


async def index(request):
    global _INDEX
    if _INDEX is None:
        _INDEX = resource("index.html").read_text("utf-8")
    nonce = secrets.token_urlsafe(16)
    html = _INDEX.replace("<script>", f'<script nonce="{nonce}">')
    csp = (f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; "
           "img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self' ws: wss:; "
           "manifest-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
    return web.Response(text=html, content_type="text/html", charset="utf-8",
                        headers={"Content-Security-Policy": csp})


async def manifest(request):
    t = request.query.get("t", "")
    t = t if TOKEN_RE.match(t) else ""
    q = f"?t={t}" if t else ""
    return web.json_response({
        "name": "PC Remote", "short_name": "PC Remote", "start_url": "/" + q,
        "display": "standalone", "orientation": "any",
        "background_color": "#0e1116", "theme_color": "#0e1116",
        "icons": [{"src": "/icon.png", "sizes": "512x512", "type": "image/png"}],
        "share_target": {"action": "/share" + q, "method": "POST", "enctype": "multipart/form-data",
                         "params": {"title": "title", "text": "text", "url": "url",
                                    "files": [{"name": "f", "accept": ["*/*"]}]}},
    })


ICON = assets.icon_png()


async def icon(request):
    return web.Response(body=ICON, content_type="image/png")


async def ping(request):
    return web.json_response({"ok": True})


# -------------------------------------------------------------- pairing ----
async def api_pair(request):
    hub = request.app["hub"]
    ip = request["ip"]
    if not hub.enabled:
        return jerr("paused", 503)
    if hub.auth.locked(ip):
        return jerr("too many attempts", 429)
    d = await read_json(request)
    if not hub.auth.check_pair_key(d.get("key", "")):
        hub.auth.fail(ip)
        logs.audit("pair_badkey", ip=ip)
        return jerr("رمز الاقتران غير صحيح", 401)
    name = re.sub(r"\s+", " ", str(d.get("name", ""))).strip()[:40] or "جهاز"
    rid = hub.auth.new_request(ip, name, request.headers.get("User-Agent", ""))
    if rid is None:
        return jerr("يوجد طلب اقتران قيد الانتظار", 429)
    if hub.on_pair:
        try:
            hub.on_pair(rid)
        except Exception:
            logs.error("on_pair failed", exc=True)
    return web.json_response({"ok": True, "rid": rid, "ttl": authmod.PENDING_TTL})


async def api_pair_status(request):
    hub = request.app["hub"]
    r = hub.auth.poll(request.query.get("rid", ""))
    if r["status"] == "denied":
        hub.auth.fail(request["ip"])
    return web.json_response({"ok": True, **r})


async def page_privacy(request):
    txt = resource("PRIVACY.md").read_text("utf-8") if resource("PRIVACY.md").exists() else "الخصوصية: محلي بالكامل عبر Tailscale."
    esc = txt.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    html = (
        "<!doctype html><html lang='ar' dir='rtl'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>سياسة الخصوصية - PC Remote</title>"
        "<style>body{font-family:system-ui,sans-serif;background:#0f1419;color:#e6edf3;"
        "max-width:720px;margin:0 auto;padding:24px;line-height:1.7}"
        "pre{white-space:pre-wrap;font-family:inherit;background:#161d26;padding:18px;border-radius:12px}</style>"
        "</head><body><pre>" + esc + "</pre></body></html>"
    )
    return web.Response(text=html, content_type="text/html")


async def api_update(request):
    hub = request.app["hub"]
    loop = asyncio.get_running_loop()
    res = await loop.run_in_executor(None, updater.check_for_update, VERSION, hub.cfg.get("update_url", ""), hub.cfg.get("github_repo", ""))
    return web.json_response(res)


async def api_unlock(request):
    hub = request.app["hub"]
    d = await read_json(request)
    bad = await pin_gate(request, d)
    if bad:
        return bad
    hub.auth.touch_active(request["dev"]["id"])
    return web.json_response({"ok": True})


async def api_logout(request):
    hub = request.app["hub"]
    hub.auth.revoke(request["dev"]["id"], "logout")
    return web.json_response({"ok": True})


# -------------------------------------------------------------- streams ----
STREAM_PRESETS = {
    "fast":     {"q": 55, "w": 1280, "fps": 60, "br": 6500},
    "balanced": {"q": 68, "w": 1600, "fps": 30, "br": 9000},
    "sharp":    {"q": 86, "w": 1920, "fps": 30, "br": 15000},
}


def _stream_preset(cfg):
    key = str(cfg.get("stream_preset", "balanced"))
    return STREAM_PRESETS.get(key, STREAM_PRESETS["balanced"])


async def stream(request):
    need(request, "view")
    hub = request.app["hub"]
    pr = _stream_preset(hub.cfg)
    try:
        q = min(max(int(request.query.get("q", pr["q"])), 20), 95)
        w = min(max(int(request.query.get("w", pr["w"])), 480), 2560)
        fps = min(max(int(request.query.get("fps", pr["fps"])), 5), 60)
        mon = int(request.query.get("mon", 1))
    except ValueError:
        return jerr("bad params", 400)
    if hub.count("stream") >= 4:
        return jerr("too many streams", 429)
    dev = request["dev"]
    _set_nodelay(request)
    resp = web.StreamResponse(headers={"Content-Type": "multipart/x-mixed-replace; boundary=frame"})
    await resp.prepare(request)
    conn = hub.add("stream", request["ip"], dev["name"], None, dev["id"])
    loop = asyncio.get_running_loop()
    base_interval = 1.0 / fps
    prev, interval, ema, good = None, base_interval, 0.0, 0
    q_eff, w_eff, last_sent = q, w, time.monotonic()
    try:
        while not conn["kill"] and hub.enabled:
            t0 = time.monotonic()
            if t0 - last_sent > 1.5:
                prev = None                              # periodic refresh even if diff missed something
            jpg, prev = await loop.run_in_executor(screen.EXEC, screen.grab, mon, int(w_eff), int(q_eff), prev)
            if jpg is None:
                idle_for = t0 - last_sent
                await asyncio.sleep(0.035 if idle_for > 0.8 else 0.008)  # drop poll rate when static to save CPU/battery
                continue
            head = b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(jpg)
            tw = time.monotonic()
            await resp.write(head + jpg + b"\r\n")
            last_sent = time.monotonic()
            # Adaptive quality + FPS: slow link shrinks quickly; fast link restores crisp high-FPS stream
            ema = 0.65 * ema + 0.35 * (last_sent - tw)
            if ema > interval * 1.1:
                q_eff = max(28, q_eff - 6)
                w_eff = max(640, w_eff * 0.88)
                interval = min(1.0 / 12, interval * 1.15)
                good = 0
            elif ema < base_interval * 0.4:
                good += 1
                if good >= 18:
                    q_eff = min(q, q_eff + 5)
                    w_eff = min(w, w_eff * 1.1)
                    interval = max(base_interval, interval * 0.88)
                    good = 0
            else:
                good = 0
            await asyncio.sleep(max(0.0, interval - (time.monotonic() - t0)))
    except (ConnectionResetError, asyncio.CancelledError, ConnectionError):
        pass
    finally:
        hub.remove(conn["id"])
    return resp


async def stream_h264(request):
    """Low-latency GPU H.264 fMP4 stream via FFmpeg (NVENC/AMF/QSV/x264)."""
    need(request, "view")
    hub = request.app["hub"]
    if hub.count("stream") >= 4:
        return jerr("too many streams", 429)
    info = engine.probe()
    if not info["ffmpeg"] or not info["encoder"]:
        return jerr("h264 unavailable", 503)
    pr = _stream_preset(hub.cfg)
    try:
        fps = min(max(int(request.query.get("fps", pr["fps"])), 15), 60)
        br = min(max(int(request.query.get("br", pr["br"])), 1000), 25000)
        mon = int(request.query.get("mon", 1))
        mw = min(max(int(request.query.get("w", pr["w"])), 640), 2560)
    except ValueError:
        return jerr("bad params", 400)
    rect = await monitor_rect(mon)
    if not rect:
        rect = {"left": 0, "top": 0, "width": 1920, "height": 1080}
    cmd = engine.build_h264_cmd(info["ffmpeg"], info["encoder"], rect, fps=fps, bitrate_kbps=br, max_width=mw)
    _set_nodelay(request)
    creationflags = 0x08000000 if os.name == "nt" else 0
    proc = None
    err_task = None
    sent_any = False
    dev = request["dev"]
    conn = hub.add("stream", request["ip"], dev["name"], None, dev["id"])

    async def _drain_stderr(pipe):
        buf = bytearray()
        try:
            while True:
                c = await pipe.read(4096)
                if not c:
                    break
                buf.extend(c)
                if len(buf) > 4096:
                    del buf[:-4096]
        except Exception:
            pass
        return bytes(buf).decode("utf-8", "replace").strip()

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=creationflags,
        )
        err_task = asyncio.create_task(_drain_stderr(proc.stderr))
        first = await asyncio.wait_for(proc.stdout.read(32768), timeout=5.0)
        if not first:
            err = await err_task
            logs.error("h264 ffmpeg failed (%s): %s", info["encoder"], err[-400:])
            hub.remove(conn["id"])
            return jerr(f"ffmpeg: {err[-180:] or 'no output'}", 502)
        resp = web.StreamResponse(headers={
            "Content-Type": "video/mp4",
            "Cache-Control": "no-store",
            "X-PCR-Encoder": info["encoder"],
        })
        await resp.prepare(request)
        await resp.write(first)
        sent_any = True
        while not conn["kill"] and hub.enabled:
            chunk = await proc.stdout.read(32768)
            if not chunk:
                break
            await resp.write(chunk)
    except asyncio.TimeoutError:
        logs.error("h264 ffmpeg timed out (%s)", info["encoder"])
        if not sent_any:
            return jerr("ffmpeg timeout", 504)
    except (ConnectionResetError, asyncio.CancelledError, ConnectionError):
        pass
    finally:
        if err_task is not None and not err_task.done():
            err_task.cancel()
        if proc is not None and proc.returncode is None:
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        hub.remove(conn["id"])
    return resp


async def monitor_rect(i):
    loop = asyncio.get_running_loop()
    mons = await loop.run_in_executor(screen.EXEC, screen.monitors)
    for m in mons:
        if m["i"] == i:
            return m
    return None


async def ws_handler(request):
    need(request, "view")
    hub = request.app["hub"]
    dev = request["dev"]
    can_input = authmod.can(dev["role"], "input")
    _set_nodelay(request)
    ws = web.WebSocketResponse(heartbeat=20, max_msg_size=1 << 16, compress=False)
    await ws.prepare(request)
    conn = hub.add("ws" if can_input else "view", request["ip"], dev["name"], ws, dev["id"])
    state = {"mon": None, "gm": False, "held": set()}
    bucket, errors = Bucket(600, 300), 0
    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT or not bucket.take():
                continue
            try:
                m = json.loads(msg.data)
                t = m.get("t")
                if t == "p":
                    await ws.send_str(json.dumps({"p": m.get("n")}))
                elif not authmod.can((hub.cfg["devices"].get(dev["id"]) or {}).get("role"), "input"):
                    continue
                elif t == "mon":
                    state["mon"] = await monitor_rect(int(m.get("i", 1)))
                elif t == "gm":
                    state["gm"] = bool(m.get("on"))
                else:
                    inputctl.handle(m, state)
            except Exception as e:
                errors += 1
                if errors <= 5:
                    logs.error("input error: %s", e)
    finally:
        inputctl.release_all(state)
        hub.remove(conn["id"])
    return ws


async def audio_ws(request):
    need(request, "audio")
    hub = request.app["hub"]
    dev = request["dev"]
    try:
        mode = int(request.query.get("aq", 0))
    except ValueError:
        mode = 0
    loop = asyncio.get_running_loop()
    _set_nodelay(request)
    ws = web.WebSocketResponse(heartbeat=20, compress=False)
    await ws.prepare(request)
    conn = hub.add("audio", request["ip"], dev["name"], ws, dev["id"])
    q = hub.audio.subscribe(loop, mode)
    mode = hub.audio.subs.get(q, 0)

    async def drain():
        async for _ in ws:
            pass
    reader = asyncio.ensure_future(drain())
    try:
        await ws.send_str(json.dumps(AudioHub.HEAD[mode]))
        while not reader.done() and not conn["kill"] and hub.enabled:
            try:
                data = await asyncio.wait_for(q.get(), 1.0)
            except asyncio.TimeoutError:
                if hub.audio.error:
                    await ws.send_str(json.dumps({"error": hub.audio.error}))
                    break
                continue
            await ws.send_bytes(data)
    except (ConnectionResetError, ConnectionError):
        pass
    finally:
        reader.cancel()
        hub.audio.unsubscribe(q)
        hub.remove(conn["id"])
    return ws


# ------------------------------------------------------------------ api ----
def _automation(hub):
    return ([{"id": s["id"], "name": s["name"]} for s in hub.cfg["shortcuts"]],
            [{"id": s["id"], "name": s["name"]} for s in hub.cfg["scenes"]])




async def api_changelog(request):
    """Return structured Arabic release notes / changelog JSON for the What's New modal."""
    try:
        base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
        p_cl = base / "CHANGELOG.json"
        if not p_cl.exists():
            p_cl = Path(__file__).resolve().parent / "CHANGELOG.json"
        if not p_cl.exists():
            return web.json_response({"ok": False, "error": "changelog missing"}, status=404)
        data = json.loads(p_cl.read_text(encoding="utf-8"))
        data["ok"] = True
        return web.json_response(data)
    except Exception as e:
        return web.json_response({"ok": False, "error": str(e)}, status=500)


async def api_info(request):
    hub = request.app["hub"]
    dev = request["dev"]
    role = dev["role"]
    loop = asyncio.get_running_loop()
    sc, scn = _automation(hub)
    out = {"ok": True, "version": VERSION, "name": dev["name"], "role": role,
           "caps": sorted(authmod.CAPS[role]), "pin": hub.auth.has_pin(),
           "platform": sys.platform,
           "features": {
               "mixer": sys.platform == "win32",
               "brightness": sys.platform == "win32",
               "switch_output": bool(sys.platform == "win32" or (hasattr(sysctl, "_find_switch_audio") and sysctl._find_switch_audio())),
           },
           "privacy": {"available": bool(hub.cfg["privacy_feature"]), "on": hub.privacy, "hotkey": "Ctrl+Alt+Shift+P"},
           "shortcuts": sc if authmod.can(role, "apps") else [], "scenes": scn if authmod.can(role, "apps") else [],
           "h264": {"ready": False, "encoder": None, "label": "", "gpu": False}}
    try:
        _hi = await loop.run_in_executor(None, engine.probe)
        out["h264"] = {"ready": bool(_hi["encoder"]), "encoder": _hi["encoder"], "label": _hi["label"], "gpu": _hi["gpu"]}
    except Exception:
        pass
    try:
        out["monitors"] = await loop.run_in_executor(screen.EXEC, screen.monitors)
    except Exception as e:
        out["monitors"], out["mon_error"] = [], str(e)
    if authmod.can(role, "input"):
        for key, fn in (("volume", sysctl.get_volume), ("devices", sysctl.list_devices)):
            try:
                out[key] = await loop.run_in_executor(sysctl.AUDIO_EXEC, fn)
            except Exception as e:
                out[key], out[key + "_error"] = None, str(e)
    return web.json_response(out)


async def api_vol(request):
    need(request, "input")
    loop = asyncio.get_running_loop()
    try:
        d = await read_json(request)
        r = await loop.run_in_executor(sysctl.AUDIO_EXEC, lambda: sysctl.set_volume(d.get("v"), d.get("mute")))
        return web.json_response({"ok": True, **r})
    except web.HTTPException:
        raise
    except Exception as e:
        return jerr(e)


async def api_device(request):
    need(request, "input")
    loop = asyncio.get_running_loop()
    try:
        d = await read_json(request)
        await loop.run_in_executor(sysctl.AUDIO_EXEC, sysctl.set_default_device, str(d["id"]))
        devs = await loop.run_in_executor(sysctl.AUDIO_EXEC, sysctl.list_devices)
        return web.json_response({"ok": True, "devices": devs})
    except web.HTTPException:
        raise
    except Exception as e:
        return jerr(e)


async def api_mixer(request):
    need(request, "input")
    loop = asyncio.get_running_loop()
    try:
        if request.method == "POST":
            d = await read_json(request)
            apps = await loop.run_in_executor(sysctl.AUDIO_EXEC, lambda: sysctl.mixer_set(d["pid"], d.get("v"), d.get("mute")))
        else:
            apps = await loop.run_in_executor(sysctl.AUDIO_EXEC, sysctl.mixer_list)
        note = "نظام macOS لا يوفر خلاط صوت مدمج لكل برنامج على حدة" if (sys.platform == "darwin" and not apps) else ""
        return web.json_response({"ok": True, "apps": apps, **({"note": note} if note else {})})
    except web.HTTPException:
        raise
    except Exception as e:
        return jerr(e)


async def api_power(request):
    need(request, "power")
    try:
        d = await read_json(request)
        bad = await pin_gate(request, d)
        if bad:
            return bad
        action, delay = str(d.get("action")), int(d.get("delay") or 0)
        sysctl.power(action, delay)
        logs.audit("power", dev=request["dev"]["name"], action=action, delay=delay)
        return web.json_response({"ok": True})
    except web.HTTPException:
        raise
    except Exception as e:
        return jerr(e, 400)


async def api_power_cancel(request):
    need(request, "power")
    await asyncio.get_running_loop().run_in_executor(None, sysctl.cancel_power)
    logs.audit("power_cancel", dev=request["dev"]["name"])
    return web.json_response({"ok": True})


async def api_clip(request):
    need(request, "clip")
    loop = asyncio.get_running_loop()
    try:
        if request.method == "POST":
            d = await read_json(request)
            await loop.run_in_executor(None, sysctl.clip_set, str(d.get("text", ""))[:200000])
            return web.json_response({"ok": True})
        text = await loop.run_in_executor(None, sysctl.clip_get)
        logs.audit("clip_read", dev=request["dev"]["name"])
        return web.json_response({"ok": True, "text": text})
    except web.HTTPException:
        raise
    except Exception as e:
        return jerr(e)


async def api_wol(request):
    need(request, "input")
    try:
        d = await read_json(request)
        sysctl.wake(str(d.get("mac", "")), (d.get("bcast") or "").strip() or None)
        return web.json_response({"ok": True})
    except web.HTTPException:
        raise
    except Exception as e:
        return jerr(e, 400)


async def api_shot(request):
    need(request, "view")
    loop = asyncio.get_running_loop()
    try:
        data = await loop.run_in_executor(screen.EXEC, screen.shot, int(request.query.get("mon", 1)))
    except Exception as e:
        return jerr(e)
    logs.audit("screenshot", dev=request["dev"]["name"])
    name = time.strftime("screenshot-%Y%m%d-%H%M%S.jpg")
    return web.Response(body=data, content_type="image/jpeg",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ---------------------------------------------------- windows / processes ----
async def api_windows(request):
    loop = asyncio.get_running_loop()
    try:
        if request.method == "POST":
            d = await read_json(request)
            act = str(d.get("act", "focus"))
            need(request, "apps" if act == "close" else "input")
            if act == "focus":
                await loop.run_in_executor(None, winctl.focus_window, d["h"])
            else:
                await loop.run_in_executor(None, winctl.window_action, d["h"], act)
                logs.audit("window", dev=request["dev"]["name"], act=act)
            return web.json_response({"ok": True})
        need(request, "input")
        return web.json_response({"ok": True, "windows": await loop.run_in_executor(None, winctl.list_windows)})
    except web.HTTPException:
        raise
    except Exception as e:
        return jerr(e, 400)


async def api_procs(request):
    loop = asyncio.get_running_loop()
    need(request, "apps")
    try:
        if request.method == "POST":
            d = await read_json(request)
            bad = await pin_gate(request, d)
            if bad:
                return bad
            name = await loop.run_in_executor(None, winctl.kill_proc, d["pid"], bool(d.get("force")))
            logs.audit("kill", dev=request["dev"]["name"], proc=name, pid=d["pid"])
            return web.json_response({"ok": True})
        return web.json_response({"ok": True, "procs": await loop.run_in_executor(None, winctl.list_procs)})
    except web.HTTPException:
        raise
    except Exception as e:
        return jerr(e, 400)


async def api_stats(request):
    need(request, "view")
    try:
        return web.json_response({"ok": True, **await asyncio.get_running_loop().run_in_executor(None, winctl.stats)})
    except Exception as e:
        return jerr(e)


async def api_brightness(request):
    need(request, "input")
    loop = asyncio.get_running_loop()
    try:
        if request.method == "POST":
            d = await read_json(request)
            return web.json_response({"ok": True, "v": await loop.run_in_executor(None, winctl.brightness_set, d["v"])})
        return web.json_response({"ok": True, "v": await loop.run_in_executor(None, winctl.brightness_get)})
    except web.HTTPException:
        raise
    except Exception as e:
        return jerr(e)


async def api_run(request):
    need(request, "apps")
    hub = request.app["hub"]
    try:
        d = await read_json(request)
        sc = next((s for s in hub.cfg["shortcuts"] if s["id"] == d.get("id")), None)
        if not sc:
            return jerr("اختصار غير موجود", 404)
        await asyncio.get_running_loop().run_in_executor(None, winctl.launch, sc["target"])
        logs.audit("run", dev=request["dev"]["name"], shortcut=sc["id"])
        return web.json_response({"ok": True})
    except web.HTTPException:
        raise
    except Exception as e:
        return jerr(e)


def _scene_volume(v):
    sysctl.AUDIO_EXEC.submit(sysctl.set_volume, v, None).result(5)


async def api_scene(request):
    need(request, "apps")
    hub = request.app["hub"]
    try:
        d = await read_json(request)
        sc = next((s for s in hub.cfg["scenes"] if s["id"] == d.get("id")), None)
        if not sc:
            return jerr("مشهد غير موجود", 404)
        logs.audit("scene", dev=request["dev"]["name"], scene=sc["id"])
        await asyncio.get_running_loop().run_in_executor(
            None, automation.run_scene, sc, hub.cfg["shortcuts"], _scene_volume, winctl.launch, inputctl.combo)
        return web.json_response({"ok": True})
    except web.HTTPException:
        raise
    except Exception as e:
        return jerr(e)


async def api_privacy(request):
    need(request, "privacy")
    hub = request.app["hub"]
    try:
        d = await read_json(request)
        ok, msg = await asyncio.get_running_loop().run_in_executor(None, hub.set_privacy, bool(d.get("on")))
        logs.audit("privacy", dev=request["dev"]["name"], on=bool(d.get("on")), ok=ok)
        return web.json_response({"ok": ok, "on": hub.privacy, "msg": msg, "error": None if ok else msg})
    except web.HTTPException:
        raise
    except Exception as e:
        return jerr(e)


# ---------------------------------------------------------------- files ----
def share_root(hub):
    r = Path(hub.cfg["share_dir"]).resolve()
    r.mkdir(parents=True, exist_ok=True)
    return r


def safe_path(root, rel):
    p = (root / rel.lstrip("/\\")).resolve()
    if p != root and root not in p.parents:
        raise PermissionError("خارج مجلد المشاركة")
    return p


def unique(p):
    if not p.exists():
        return p
    n = 1
    while True:
        c = p.with_name(f"{p.stem} ({n}){p.suffix}")
        if not c.exists():
            return c
        n += 1


async def api_files(request):
    need(request, "files_read")
    try:
        root = share_root(request.app["hub"])
        d = safe_path(root, request.query.get("path", ""))
        items = []
        for e in list(d.iterdir())[:3000]:
            try:
                st = e.stat()
            except OSError:
                continue
            items.append({"name": e.name, "dir": e.is_dir(), "size": 0 if e.is_dir() else st.st_size})
        items.sort(key=lambda x: (not x["dir"], x["name"].lower()))
        rel = "" if d == root else str(d.relative_to(root)).replace("\\", "/")
        return web.json_response({"ok": True, "path": rel, "items": items})
    except web.HTTPException:
        raise
    except Exception as e:
        return jerr(e, 400)


async def api_dl(request):
    need(request, "files_read")
    try:
        root = share_root(request.app["hub"])
        p = safe_path(root, request.query.get("path", ""))
        if not p.is_file():
            raise FileNotFoundError("الملف غير موجود")
        ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        inline = request.query.get("inline") == "1" and ctype in IMG_INLINE     # images only, never html/svg
        if not inline:
            logs.audit("download", dev=request["dev"]["name"], file=p.name)
        return web.FileResponse(p, headers={
            "Content-Type": ctype if inline else "application/octet-stream",
            "Content-Disposition": ("inline" if inline else "attachment") + "; filename*=UTF-8''" + quote(p.name),
            "Content-Security-Policy": "sandbox; default-src 'none'"})
    except web.HTTPException:
        raise
    except Exception as e:
        return jerr(e, 404)


def _build_zip(root, folder, limit):
    total, files = 0, []
    for dp, dn, fn in os.walk(folder, followlinks=False):
        for name in fn:
            fp = Path(dp) / name
            try:
                if fp.is_symlink():
                    continue
                size = fp.stat().st_size
                fp.resolve().relative_to(root)
            except (OSError, ValueError):
                continue
            total += size
            if total > limit:
                raise ValueError("المجلد أكبر من الحد المسموح")
            files.append(fp)
    base = folder.parent if folder != root else folder
    fd, tmp = tempfile.mkstemp(suffix=".zip")
    os.close(fd)
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED, allowZip64=True) as zf:
            for fp in files:
                try:
                    zf.write(fp, str(fp.relative_to(base)))
                except OSError:
                    continue
    except Exception:
        os.unlink(tmp)
        raise
    return tmp


async def api_zip(request):
    need(request, "files_read")
    hub = request.app["hub"]
    loop = asyncio.get_running_loop()
    tmp = None
    try:
        root = share_root(hub)
        p = safe_path(root, request.query.get("path", ""))
        if not p.is_dir():
            raise NotADirectoryError("المجلد غير موجود")
        tmp = await loop.run_in_executor(None, _build_zip, root, p, int(hub.cfg["max_upload_mb"]) << 20)
        logs.audit("download_zip", dev=request["dev"]["name"], folder=p.name or "share")
        name = (p.name or "share") + ".zip"
        resp = web.StreamResponse(headers={
            "Content-Type": "application/zip", "Content-Length": str(os.path.getsize(tmp)),
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(name)})
        await resp.prepare(request)
        with open(tmp, "rb") as f:
            while True:
                chunk = await loop.run_in_executor(None, f.read, 1 << 20)
                if not chunk:
                    break
                await resp.write(chunk)
        await resp.write_eof()
        return resp
    except web.HTTPException:
        raise
    except Exception as e:
        return jerr(e, 400)
    finally:
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)


async def _save_one(part, target, loop, limit):
    """Stream one multipart file part to disk without blocking the event loop. -> saved name"""
    free = shutil.disk_usage(target).free - (256 << 20)
    dest = unique(target / safe_filename(part.filename))
    total = 0
    f = await loop.run_in_executor(None, open, dest, "wb")
    try:
        while True:
            chunk = await part.read_chunk(1 << 20)
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                raise ValueError("حجم الرفع أكبر من الحد المسموح")
            if total > free:
                raise OSError("لا توجد مساحة كافية على القرص")
            await loop.run_in_executor(None, f.write, chunk)
    except Exception:
        await loop.run_in_executor(None, f.close)
        try:
            dest.unlink()
        except OSError:
            pass
        raise
    await loop.run_in_executor(None, f.close)
    return dest.name


async def api_upload(request):
    need(request, "files_write")
    hub = request.app["hub"]
    try:
        root = share_root(hub)
        target = safe_path(root, request.query.get("path", ""))
        if not target.is_dir():
            raise NotADirectoryError("المجلد غير موجود")
        loop, limit, saved = asyncio.get_running_loop(), int(hub.cfg["max_upload_mb"]) << 20, []
        reader = await request.multipart()
        while True:
            part = await reader.next()
            if part is None:
                break
            if part.filename:
                saved.append(await _save_one(part, target, loop, limit))
        logs.audit("upload", dev=request["dev"]["name"], files=",".join(saved))
        return web.json_response({"ok": True, "saved": saved})
    except web.HTTPException:
        raise
    except Exception as e:
        return jerr(e, 400)


async def api_fs(request):
    need(request, "files_write")
    hub = request.app["hub"]
    loop = asyncio.get_running_loop()
    try:
        d = await read_json(request)
        root = share_root(hub)
        op = d.get("op")
        if op == "mkdir":
            parent = safe_path(root, str(d.get("path", "")))
            new = safe_path(root, str((parent / safe_filename(d.get("name"), True)).relative_to(root)))
            new.mkdir()
        elif op == "rename":
            p = safe_path(root, str(d.get("path", "")))
            if p == root:
                raise PermissionError("لا يمكن تعديل المجلد الرئيسي")
            new = safe_path(root, str(p.with_name(safe_filename(d.get("name"), True)).relative_to(root)))
            if new.exists():
                raise FileExistsError("الاسم مستخدم")
            p.rename(new)
        elif op == "delete":
            bad = await pin_gate(request, d)
            if bad:
                return bad
            p = safe_path(root, str(d.get("path", "")))
            if p == root:
                raise PermissionError("لا يمكن حذف المجلد الرئيسي")
            if p.is_dir() and not p.is_symlink():
                await loop.run_in_executor(None, shutil.rmtree, p)
            else:
                p.unlink()
        else:
            raise ValueError("op")
        logs.audit("fs_" + op, dev=request["dev"]["name"], path=d.get("path", ""))
        return web.json_response({"ok": True})
    except web.HTTPException:
        raise
    except Exception as e:
        return jerr(e, 400)


async def share_target(request):
    """Android 'Share to PC Remote': text/links go to the PC clipboard, files to the share folder."""
    hub = request.app["hub"]
    dev = request["dev"]
    loop = asyncio.get_running_loop()
    fields, saved = {}, []
    try:
        root = share_root(hub)
        reader = await request.multipart()
        while True:
            part = await reader.next()
            if part is None:
                break
            if part.filename:
                if authmod.can(dev["role"], "files_write"):
                    saved.append(await _save_one(part, root, loop, int(hub.cfg["max_upload_mb"]) << 20))
                continue
            fields[part.name] = (await part.read(decode=True))[:20000].decode("utf-8", "replace")
        text = "\n".join(fields[k] for k in ("title", "text", "url") if fields.get(k))
        if text and authmod.can(dev["role"], "clip"):
            await loop.run_in_executor(None, sysctl.clip_set, text)
        logs.audit("share", dev=dev["name"], files=len(saved), text=bool(text))
    except Exception as e:
        logs.error("share failed: %s", e)
    raise web.HTTPSeeOther("/?t=" + quote(request.query.get("t", ""), safe=""))



# ----------------------------------------------------- local desktop API ----
_DESKTOP_UPDATE_CACHE = {"ts": 0.0, "data": None}


def _desktop_update_snapshot(cfg, force=False):
    now = time.time()
    if not force and _DESKTOP_UPDATE_CACHE["data"] is not None and (now - _DESKTOP_UPDATE_CACHE["ts"]) < 600:
        return _DESKTOP_UPDATE_CACHE["data"]
    data = updater.check_for_update(
        VERSION,
        update_url=cfg.get("update_url", ""),
        github_repo=cfg.get("github_repo", ""),
        timeout=5,
    )
    _DESKTOP_UPDATE_CACHE["ts"] = now
    _DESKTOP_UPDATE_CACHE["data"] = data
    return data


async def api_desktop_state(request):
    hub = request.app["hub"]
    cfg = hub.cfg
    loop = asyncio.get_running_loop()
    port = int(cfg.get("port", 8765))
    pk = hub.auth.pair_key()
    ts_ip = await loop.run_in_executor(None, netinfo.tailscale_ip)
    _lans = await loop.run_in_executor(None, netinfo.lan_ips)
    lan_ip = _lans[0] if _lans else ""
    mac_addr = await loop.run_in_executor(None, netinfo.mac_of, lan_ip) if (lan_ip and hasattr(netinfo, "mac_of")) else ""
    ts_url = f"http://{ts_ip}:{port}/?p={pk}" if ts_ip else ""
    lan_url = f"http://{lan_ip}:{port}/?p={pk}" if lan_ip else ""
    best_url = ts_url or lan_url or f"http://127.0.0.1:{port}/?p={pk}"
    bh_ok = False
    if sys.platform == "darwin":
        bh_ok = os.path.exists("/Library/Audio/Plug-Ins/HAL/BlackHole2ch.driver") or os.path.exists("/Library/Audio/Plug-Ins/HAL/BlackHole16ch.driver")
    ff_ok = bool(engine.find_ffmpeg()) if hasattr(engine, "find_ffmpeg") else False
    devices = []
    for d in hub.devices():
        devices.append({
            "dev": d.get("dev") or "",
            "ip": d.get("ip") or "",
            "name": d.get("name") or d.get("ip") or "",
            "control": bool(d.get("control")),
            "since": d.get("since") or 0,
        })
    paired = []
    for did, info in (cfg.get("devices") or {}).items():
        paired.append({
            "id": did,
            "name": info.get("name") or did,
            "role": info.get("role") or "limited",
            "ip": info.get("ip") or "",
            "last_seen": info.get("last_seen") or 0,
        })
    upd = _DESKTOP_UPDATE_CACHE["data"]
    return web.json_response({
        "ok": True,
        "version": VERSION,
        "platform": sys.platform,
        "enabled": bool(hub.enabled),
        "port": port,
        "pair_code": pk,
        "tailscale_ip": ts_ip or "",
        "tailscale_url": ts_url,
        "lan_ip": lan_ip or "",
        "lan_url": lan_url,
        "best_url": best_url,
        "mac_addr": mac_addr or "",
        "clients": devices,
        "paired": paired,
        "pending": hub.auth.list_pending(),
        "pin_set": hub.auth.has_pin(),
        "autostart": bool(cfg.get("autostart", False)),
        "start_hidden": bool(cfg.get("start_hidden", False)),
        "auto_update": bool(cfg.get("auto_update", False)),
        "stream_preset": str(cfg.get("stream_preset", "balanced")),
        "saved_peers": list(cfg.get("saved_peers") or []),
        "share_dir": str(cfg.get("share_dir", "")),
        "blackhole": bh_ok,
        "ffmpeg": ff_ok,
        "update": upd,
    })


async def api_desktop_action(request):
    hub = request.app["hub"]
    cfg = hub.cfg
    try:
        body = await request.json()
    except Exception:
        body = {}
    act = str(body.get("action") or "").strip()
    loop = asyncio.get_running_loop()

    if act == "kill_switch":
        hub.enabled = False
        logs.audit("kill_switch_desktop")
        await hub.kick_all()
        return web.json_response({"ok": True, "enabled": False})

    if act == "toggle_enabled":
        on = bool(body.get("on", not hub.enabled))
        hub.enabled = on
        logs.audit("control_" + ("on" if on else "off"))
        if not on:
            await hub.kick_all()
        return web.json_response({"ok": True, "enabled": on})

    if act == "rotate_pair":
        hub.auth.rotate_pair_key()
        return web.json_response({"ok": True, "pair_code": hub.auth.pair_key()})

    if act == "approve":
        rid = str(body.get("rid") or "")
        role = str(body.get("role") or "full")
        dev_id = hub.auth.approve(rid, role=role)
        return web.json_response({"ok": bool(dev_id), "dev_id": dev_id})

    if act == "deny":
        rid = str(body.get("rid") or "")
        hub.auth.deny(rid)
        return web.json_response({"ok": True})

    if act == "revoke":
        did = str(body.get("dev_id") or "")
        ok = hub.auth.revoke(did)
        return web.json_response({"ok": bool(ok)})

    if act == "revoke_all":
        hub.auth.revoke_all()
        return web.json_response({"ok": True})

    if act == "set_role":
        did = str(body.get("dev_id") or "")
        role = str(body.get("role") or "limited")
        ok = hub.auth.set_role(did, role)
        return web.json_response({"ok": bool(ok)})

    if act == "set_pin":
        pin = str(body.get("pin") or "").strip()
        hub.auth.set_pin(pin)
        return web.json_response({"ok": True, "pin_set": hub.auth.has_pin()})

    if act == "set_autostart":
        on = bool(body.get("on", False))
        cfg.set("autostart", on)
        if hasattr(sysctl, "set_autostart"):
            try:
                await loop.run_in_executor(None, sysctl.set_autostart, on)
            except Exception as e:
                logs.error("set_autostart: %s", e)
        return web.json_response({"ok": True, "autostart": on})

    if act == "set_start_hidden":
        on = bool(body.get("on", False))
        cfg.set("start_hidden", on)
        return web.json_response({"ok": True, "start_hidden": on})

    if act == "set_auto_update":
        on = bool(body.get("on", False))
        cfg.set("auto_update", on)
        return web.json_response({"ok": True, "auto_update": on})

    if act == "set_stream_preset":
        preset = str(body.get("preset") or "balanced")
        if preset not in ("fast", "balanced", "sharp"):
            preset = "balanced"
        cfg.set("stream_preset", preset)
        return web.json_response({"ok": True, "stream_preset": preset})

    if act == "media":
        key = str(body.get("key") or "")
        if key in ("playpause", "next", "prev", "volup", "voldown", "mute"):
            await loop.run_in_executor(None, inputctl.key, key)
            return web.json_response({"ok": True})
        return web.json_response({"ok": False, "error": "invalid key"}, status=400)

    if act == "open_url":
        url = str(body.get("url") or "").strip()
        if url.lower().startswith(("http://", "https://")):
            import webbrowser
            await loop.run_in_executor(None, webbrowser.open, url)
            return web.json_response({"ok": True})
        return web.json_response({"ok": False, "error": "invalid url"}, status=400)

    if act == "sleep_timer":
        mins = max(0, min(1440, int(body.get("minutes") or 0)))
        if hasattr(sysctl, "cancel_power") and mins == 0:
            await loop.run_in_executor(None, sysctl.cancel_power)
            return web.json_response({"ok": True, "minutes": 0})
        if hasattr(sysctl, "schedule_power"):
            await loop.run_in_executor(None, sysctl.schedule_power, "sleep", mins * 60)
            return web.json_response({"ok": True, "minutes": mins})
        return web.json_response({"ok": False, "error": "not supported"}, status=400)

    if act == "clip_get":
        val = await loop.run_in_executor(None, sysctl.clip_get)
        return web.json_response({"ok": True, "text": val or ""})

    if act == "clip_set":
        val = str(body.get("text") or "")
        await loop.run_in_executor(None, sysctl.clip_set, val)
        return web.json_response({"ok": True})

    if act == "check_update":
        upd = await loop.run_in_executor(None, _desktop_update_snapshot, cfg, True)
        return web.json_response({"ok": True, "update": upd})

    return web.json_response({"ok": False, "error": "unknown action"}, status=400)


# --------------------------------------------------------------- server ----
def build_app(hub):
    app = web.Application(middlewares=[guard], client_max_size=1 << 20)
    app["hub"] = hub
    app.on_response_prepare.append(sec_headers)
    app.add_routes([
        web.get("/", index), web.get("/manifest.json", manifest), web.get("/icon.png", icon),
        web.post("/api/pair", api_pair), web.get("/api/pair/status", api_pair_status),
        web.get("/stream", stream), web.get("/h264", stream_h264), web.get("/ws", ws_handler), web.get("/audio", audio_ws),
        web.get("/privacy", page_privacy), web.get("/api/update", api_update),
        web.post("/api/unlock", api_unlock),
        web.get("/api/ping", ping), web.get("/api/info", api_info), web.get("/api/changelog", api_changelog), web.post("/api/logout", api_logout),
        web.post("/api/vol", api_vol), web.post("/api/device", api_device),
        web.get("/api/mixer", api_mixer), web.post("/api/mixer", api_mixer),
        web.post("/api/power", api_power), web.post("/api/power/cancel", api_power_cancel),
        web.get("/api/clip", api_clip), web.post("/api/clip", api_clip),
        web.post("/api/wol", api_wol), web.get("/api/shot", api_shot),
        web.get("/api/windows", api_windows), web.post("/api/windows", api_windows),
        web.get("/api/procs", api_procs), web.post("/api/procs", api_procs),
        web.get("/api/stats", api_stats),
        web.get("/api/brightness", api_brightness), web.post("/api/brightness", api_brightness),
        web.post("/api/run", api_run), web.post("/api/scene", api_scene), web.post("/api/privacy", api_privacy),
        web.get("/api/files", api_files), web.get("/api/dl", api_dl), web.get("/api/zip", api_zip),
        web.post("/api/upload", api_upload), web.post("/api/fs", api_fs), web.post("/share", share_target),
        web.get("/api/desktop/state", api_desktop_state), web.post("/api/desktop/action", api_desktop_action),
    ])
    return app


class Server:
    def __init__(self, cfg, hub, on_error=None):
        self.cfg, self.hub, self.on_error = cfg, hub, on_error
        self.loop = None

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.hub.loop = self.loop
        try:
            self.loop.run_until_complete(self._start())
            self.loop.run_forever()
        except Exception as e:
            logs.error("server error: %s", e, exc=True)
            if self.on_error:
                self.on_error(str(e))

    async def _start(self):
        self.runner = web.AppRunner(build_app(self.hub))
        await self.runner.setup()
        hosts = netinfo.bind_hosts(self.cfg.get("allow_lan", False))
        for h in hosts:
            try:
                await web.TCPSite(self.runner, h, self.cfg["port"]).start()
                logs.info("listening on %s:%s", h, self.cfg["port"])
            except OSError as e:
                logs.error("bind failed on %s:%s: %s", h, self.cfg["port"], e)

    def set_enabled(self, on):
        self.hub.enabled = on
        logs.audit("control_" + ("on" if on else "off"))
        if not on and self.loop:
            asyncio.run_coroutine_threadsafe(self.hub.kick_all(), self.loop)

    def kick_all(self):
        if self.loop:
            asyncio.run_coroutine_threadsafe(self.hub.kick_all(), self.loop)
