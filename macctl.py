"""macOS host backend (Phase 1): Quartz CGEvent input, osascript/pmset system controls,
window & process helpers, clipboard, stats, and LaunchAgent autostart."""
import os
import plistlib
import socket
import subprocess
import time
import urllib.request
import webbrowser
from pathlib import Path

try:
    import psutil
except Exception:
    psutil = None

# Lazy Quartz import so this module can be syntax-checked / imported on Linux/Windows too.
_Q = None
_KEYCODES = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9,
    "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19,
    "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25, "7": 26, "-": 27, "8": 28,
    "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "enter": 36, "return": 36,
    "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45,
    "m": 46, ".": 47, "tab": 48, "space": 49, "`": 50, "backspace": 51, "esc": 53,
    "escape": 53, "cmd": 55, "win": 55, "meta": 55, "super": 55, "command": 55,
    "shift": 56, "caps": 57, "capslock": 57, "alt": 58, "option": 58, "ctrl": 59,
    "control": 59, "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97,
    "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
    "delete": 117, "del": 117, "home": 115, "end": 119, "pgup": 116, "pageup": 116,
    "pgdn": 121, "pagedown": 121, "left": 123, "right": 124, "down": 125, "up": 126,
    "mute": 74, "volup": 72, "voldown": 73,
}
_PROTECTED = {"kernel_task", "launchd", "WindowServer", "loginwindow", "Finder", "SystemUIServer"}


def _q():
    global _Q
    if _Q is None:
        import Quartz
        _Q = Quartz
    return _Q


def _osa(script, timeout=4):
    try:
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=timeout)
        return r.returncode == 0, (r.stdout or "").strip()
    except Exception as e:
        return False, str(e)


# ------------------------------------------------------------------ input ----
def resolve(name):
    return _KEYCODES.get(str(name or "").strip().lower())


def cursor_pos():
    try:
        q = _q()
        loc = q.CGEventGetLocation(q.CGEventCreate(None))
        return int(loc.x), int(loc.y)
    except Exception:
        return 0, 0


_HELD_BTNS = set()


def _move_evt_type():
    q = _q()
    if "l" in _HELD_BTNS or "left" in _HELD_BTNS:
        return q.kCGEventLeftMouseDragged, q.kCGMouseButtonLeft
    if "r" in _HELD_BTNS or "right" in _HELD_BTNS:
        return q.kCGEventRightMouseDragged, q.kCGMouseButtonRight
    if "m" in _HELD_BTNS or "middle" in _HELD_BTNS:
        return q.kCGEventOtherMouseDragged, q.kCGMouseButtonCenter
    return q.kCGEventMouseMoved, q.kCGMouseButtonLeft


def _post_mouse(evt_type, x, y, btn=0, dx=0.0, dy=0.0):
    q = _q()
    fx, fy = float(x), float(y)
    ev = q.CGEventCreateMouseEvent(None, evt_type, (fx, fy), btn)
    if dx or dy:
        q.CGEventSetDoubleValueField(ev, q.kCGMouseEventDeltaX, float(dx))
        q.CGEventSetDoubleValueField(ev, q.kCGMouseEventDeltaY, float(dy))
    q.CGEventPost(q.kCGHIDEventTap, ev)


def move_rel(dx, dy, game=False):
    cx, cy = cursor_pos()
    nx, ny = cx + float(dx), cy + float(dy)
    q = _q()
    et, btn = _move_evt_type()
    if not _HELD_BTNS:
        try:
            q.CGWarpMouseCursorPosition((nx, ny))
        except Exception:
            pass
    _post_mouse(et, nx, ny, btn, dx=dx, dy=dy)


def move_abs(nx, ny, mon=None):
    q = _q()
    if mon and isinstance(mon, dict) and mon.get("width") and mon.get("height"):
        ox = float(mon.get("left", 0))
        oy = float(mon.get("top", 0))
        w = float(mon["width"])
        h = float(mon["height"])
    else:
        b = q.CGDisplayBounds(q.CGMainDisplayID())
        ox, oy, w, h = float(b.origin.x), float(b.origin.y), float(b.size.width), float(b.size.height)
    x = ox + max(0.0, min(1.0, float(nx))) * w
    y = oy + max(0.0, min(1.0, float(ny))) * h
    et, btn = _move_evt_type()
    if not _HELD_BTNS:
        try:
            q.CGWarpMouseCursorPosition((x, y))
        except Exception:
            pass
    _post_mouse(et, x, y, btn)


def _btn_info(b):
    q = _q()
    b = (b or "l").lower()
    if b in ("r", "right"):
        return q.kCGEventRightMouseDown, q.kCGEventRightMouseUp, q.kCGMouseButtonRight
    if b in ("m", "middle"):
        return q.kCGEventOtherMouseDown, q.kCGEventOtherMouseUp, q.kCGMouseButtonCenter
    return q.kCGEventLeftMouseDown, q.kCGEventLeftMouseUp, q.kCGMouseButtonLeft


def button(b, is_down):
    cx, cy = cursor_pos()
    key = (b or "l").lower()
    if is_down:
        _HELD_BTNS.add(key)
    else:
        _HELD_BTNS.discard(key)
    dn, up, btn = _btn_info(b)
    _post_mouse(dn if is_down else up, cx, cy, btn)


def click(b="l", n=1):
    cx, cy = cursor_pos()
    q = _q()
    dn, up, btn = _btn_info(b)
    for i in range(1, max(1, int(n)) + 1):
        e1 = q.CGEventCreateMouseEvent(None, dn, (cx, cy), btn)
        e2 = q.CGEventCreateMouseEvent(None, up, (cx, cy), btn)
        q.CGEventSetIntegerValueField(e1, q.kCGMouseEventClickState, i)
        q.CGEventSetIntegerValueField(e2, q.kCGMouseEventClickState, i)
        q.CGEventPost(q.kCGHIDEventTap, e1)
        q.CGEventPost(q.kCGHIDEventTap, e2)


def scroll(y=0, x=0):
    q = _q()
    ev = q.CGEventCreateScrollWheelEvent(None, q.kCGScrollEventUnitPixel, 2, int(y), int(x))
    q.CGEventPost(q.kCGHIDEventTap, ev)


_MEDIA_KEYS = {
    "volup": 0,       # NX_KEYTYPE_SOUND_UP
    "voldown": 1,     # NX_KEYTYPE_SOUND_DOWN
    "mute": 7,        # NX_KEYTYPE_MUTE
    "playpause": 16,  # NX_KEYTYPE_PLAY
    "next": 17,       # NX_KEYTYPE_NEXT
    "prev": 18,       # NX_KEYTYPE_PREVIOUS
}

_WIN_COMBO_MAP = {
    ("alt", "f4"): ["cmd", "q"],
    ("ctrl", "w"): ["cmd", "w"],
    ("ctrl", "t"): ["cmd", "t"],
    ("ctrl", "c"): ["cmd", "c"],
    ("ctrl", "v"): ["cmd", "v"],
    ("ctrl", "x"): ["cmd", "x"],
    ("ctrl", "a"): ["cmd", "a"],
    ("ctrl", "z"): ["cmd", "z"],
    ("ctrl", "y"): ["cmd", "shift", "z"],
    ("ctrl", "s"): ["cmd", "s"],
    ("ctrl", "f"): ["cmd", "f"],
    ("alt", "tab"): ["cmd", "tab"],
    ("alt", "shift", "tab"): ["cmd", "shift", "tab"],
    ("win", "d"): ["cmd", "h"],
    ("win", "l"): ["ctrl", "cmd", "q"],
    ("win", "shift", "s"): ["cmd", "shift", "4"],
    ("f5",): ["cmd", "r"],
    ("f11",): ["ctrl", "cmd", "f"],
    ("win", "tab"): ["ctrl", "up"],
}


def _translate_combo(keys):
    norm = tuple(str(k or "").strip().lower() for k in (keys or []) if str(k or "").strip())
    if norm in _WIN_COMBO_MAP:
        return list(_WIN_COMBO_MAP[norm])
    return list(norm)


def _media_key(name):
    key_name = str(name or "").strip().lower()
    if key_name not in _MEDIA_KEYS:
        return False
    # Fast osascript path for volume/mute works reliably on macOS
    if key_name == "volup":
        ok, _ = _osa("set volume output volume ((output volume of (get volume settings)) + 6)")
        if ok:
            return True
    elif key_name == "voldown":
        ok, _ = _osa("set volume output volume ((output volume of (get volume settings)) - 6)")
        if ok:
            return True
    elif key_name == "mute":
        ok, _ = _osa("set volume output muted (not (output muted of (get volume settings)))")
        if ok:
            return True
    # NSSystemDefined media event (subtype 8) for play/pause, next, prev, or volume fallback
    try:
        from AppKit import NSEvent
        q = _q()
        nx = _MEDIA_KEYS[key_name]
        for flags in (0xA00, 0xB00):
            ev = NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
                14, (0, 0), flags, 0, 0, None, 8, (nx << 16) | (flags << 1), -1
            )
            cg = ev.CGEvent()
            q.CGEventPost(q.kCGHIDEventTap, cg)
        return True
    except Exception:
        return False


def _flag_mask(q, name):
    return {
        "cmd": q.kCGEventFlagMaskCommand,
        "command": q.kCGEventFlagMaskCommand,
        "win": q.kCGEventFlagMaskCommand,
        "meta": q.kCGEventFlagMaskCommand,
        "super": q.kCGEventFlagMaskCommand,
        "ctrl": q.kCGEventFlagMaskControl,
        "control": q.kCGEventFlagMaskControl,
        "alt": q.kCGEventFlagMaskAlternate,
        "option": q.kCGEventFlagMaskAlternate,
        "shift": q.kCGEventFlagMaskShift,
    }.get(name, 0)


def _key_event(code, is_down, flags=0):
    q = _q()
    ev = q.CGEventCreateKeyboardEvent(None, int(code), bool(is_down))
    if flags:
        q.CGEventSetFlags(ev, int(flags))
    q.CGEventPost(q.kCGHIDEventTap, ev)


def combo(keys):
    translated = _translate_combo(keys)
    if len(translated) == 1 and translated[0] in _MEDIA_KEYS:
        return _media_key(translated[0])
    q = _q()
    mods = []
    regular = []
    flags = 0
    for k in translated:
        fm = _flag_mask(q, k)
        c = resolve(k)
        if c is None:
            continue
        if fm:
            mods.append(c)
            flags |= fm
        else:
            regular.append(c)
    if not mods and not regular:
        return False
    for c in mods:
        _key_event(c, True, flags)
    for c in regular:
        _key_event(c, True, flags)
    for c in reversed(regular):
        _key_event(c, False, flags)
    for c in reversed(mods):
        _key_event(c, False, 0)
    return True


def type_text(s):
    if not s:
        return
    q = _q()
    for ch in str(s):
        e_dn = q.CGEventCreateKeyboardEvent(None, 0, True)
        q.CGEventKeyboardSetUnicodeString(e_dn, len(ch), ch)
        q.CGEventPost(q.kCGHIDEventTap, e_dn)
        e_up = q.CGEventCreateKeyboardEvent(None, 0, False)
        q.CGEventKeyboardSetUnicodeString(e_up, len(ch), ch)
        q.CGEventPost(q.kCGHIDEventTap, e_up)


def release_all(state):
    for btn in list(state.get("btns", ())):
        try:
            button(btn, False)
        except Exception:
            pass
    state.get("btns", set()).clear()
    for c in list(state.get("keys", ())):
        try:
            _key_event(c, False)
        except Exception:
            pass
    state.get("keys", set()).clear()


def handle(m, state):
    t = m.get("t")
    if t == "m":
        move_rel(float(m.get("x", 0)), float(m.get("y", 0)), bool(m.get("gm", m.get("g", False))))
    elif t in ("a", "ma"):
        move_abs(m.get("x", 0), m.get("y", 0), state.get("mon") or m.get("mon"))
    elif t == "c":
        click(m.get("b", "l"), m.get("n", 1))
    elif t == "d":
        b = m.get("b", "l")
        state.setdefault("btns", set()).add(b)
        button(b, True)
    elif t == "u":
        b = m.get("b", "l")
        state.setdefault("btns", set()).discard(b)
        button(b, False)
    elif t == "b":
        b = m.get("b", "l")
        dn = bool(m.get("d"))
        button(b, dn)
        btns = state.setdefault("btns", set())
        btns.add(b) if dn else btns.discard(b)
    elif t == "s":
        scroll(float(m.get("y", 0)), float(m.get("x", 0)))
    elif t == "k":
        combo([str(k) for k in (m.get("keys") or m.get("k") or [])])
    elif t == "txt":
        type_text(str(m.get("s", "")))
    elif t == "rel":
        release_all(state)


# ----------------------------------------------------------------- sysctl ----
def power(action, delay=0):
    a = (action or "").lower()
    if a == "lock":
        _osa('tell application "System Events" to keystroke "q" using {command down, control down}')
        return True, "تم قفل الشاشة"
    if a == "sleep":
        subprocess.Popen(["pmset", "sleepnow"])
        return True, "جاري وضع السكون"
    if a == "restart":
        ok, _ = _osa('tell application "System Events" to restart')
        return ok, "جاري إعادة التشغيل" if ok else "تعذر إعادة التشغيل"
    if a == "shutdown":
        ok, _ = _osa('tell application "System Events" to shut down')
        return ok, "جاري إيقاف التشغيل" if ok else "تعذر إيقاف التشغيل"
    return False, "أمر غير معروف"


def cancel_power():
    return True, "لا يوجد مؤقت طاقة نشط على macOS"


def _parse_mac_volume(raw):
    s = str(raw or "").strip().lower()
    if not s or "missing value" in s:
        return None, True
    try:
        val = max(0, min(100, int(round(float(s)))))
        return round(val / 100.0, 3), False
    except ValueError:
        return None, True


def get_volume():
    ok, out = _osa("output volume of (get volume settings)")
    ok_m, m_out = _osa("output muted of (get volume settings)")
    vol, fixed = _parse_mac_volume(out if ok else "")
    muted = bool(ok_m and str(m_out or "").strip().lower() == "true")
    return {"v": (1.0 if vol is None else vol), "m": muted, "fixed": fixed}


def set_volume(v=None, mute=None):
    if v is not None:
        fv = float(v)
        pct = max(0, min(100, int(round(fv * 100.0 if fv <= 1.0 else fv))))
        _osa(f"set volume output volume {pct}")
    if mute is not None:
        _osa(f"set volume output muted {'true' if mute else 'false'}")
    return get_volume()


def _parse_sp_audio_outputs(raw_json):
    import json as _json
    data = _json.loads(raw_json) if isinstance(raw_json, str) else raw_json
    out = []
    seen = set()
    for block in data.get("SPAudioDataType", []):
        for item in block.get("_items", []):
            name = str(item.get("_name") or "").strip()
            if not name or name in seen:
                continue
            try:
                outs = int(item.get("coreaudio_device_output") or 0)
            except (TypeError, ValueError):
                outs = 0
            if outs <= 0:
                continue
            seen.add(name)
            cur = str(item.get("coreaudio_default_audio_output_device") or "").lower() == "spaudio_yes"
            out.append({"id": name, "name": name, "cur": cur})
    return out


def list_devices():
    try:
        r = subprocess.run(
            ["system_profiler", "SPAudioDataType", "-json"],
            capture_output=True, text=True, timeout=5,
        )
        if r.returncode != 0 or not r.stdout:
            return []
        return _parse_sp_audio_outputs(r.stdout)
    except Exception:
        return []


def _find_switch_audio():
    import shutil
    p = shutil.which("SwitchAudioSource")
    if p:
        return p
    for cand in ("/opt/homebrew/bin/SwitchAudioSource", "/usr/local/bin/SwitchAudioSource"):
        if os.path.exists(cand):
            return cand
    return None


def set_default_device(dev_id):
    sw = _find_switch_audio()
    if not sw:
        raise RuntimeError("لتبديل مخرج صوت الماك عن بُعد ثبّت: brew install switchaudio-osx")
    r = subprocess.run([sw, "-t", "output", "-s", str(dev_id)], capture_output=True, text=True, timeout=5)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout or "تعذر تبديل مخرج الصوت").strip())
    return True


def mixer_list():
    return []


def mixer_set(pid, v=None, mute=None):
    return False


def clip_get():
    try:
        r = subprocess.run(["pbpaste"], capture_output=True, text=True, timeout=3)
        return r.stdout if r.returncode == 0 else ""
    except Exception:
        return ""


def clip_set(text):
    try:
        subprocess.run(["pbcopy"], input=str(text or ""), text=True, timeout=3)
        return True
    except Exception:
        return False


def wake(mac, bcast=None):
    hx = "".join(ch for ch in str(mac or "") if ch in "0123456789abcdefABCDEF")
    if len(hx) != 12:
        return False, "عنوان MAC غير صالح"
    pkt = b"\xff" * 6 + bytes.fromhex(hx) * 16
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.sendto(pkt, (bcast or "255.255.255.255", 9))
        return True, "تم إرسال إشارة الإيقاظ"
    finally:
        s.close()


def set_autostart(on):
    plist_path = Path.home() / "Library" / "LaunchAgents" / "com.pcremote.app.plist"
    if not on:
        try:
            if plist_path.exists():
                plist_path.unlink()
        except Exception:
            pass
        return True
    plist_path.parent.mkdir(parents=True, exist_ok=True)
    app_py = str(Path(__file__).resolve().parent / "app.py")
    data = {
        "Label": "com.pcremote.app",
        "ProgramArguments": ["python3", app_py],
        "RunAtLoad": True,
        "KeepAlive": False,
    }
    with open(plist_path, "wb") as f:
        plistlib.dump(data, f)
    return True


def firewall_add(port, lan=False):
    return True, "macOS يطلب الإذن تلقائياً عند أول اتصال"


def firewall_remove():
    return True, "تم"


def set_elevated_autostart(on):
    return set_autostart(on)


def notify_ntfy(topic, title, message):
    t = (topic or "").strip()
    if not t:
        return False
    try:
        req = urllib.request.Request(
            f"https://ntfy.sh/{t}",
            data=str(message).encode("utf-8"),
            headers={"Title": str(title).encode("utf-8")},
            method="POST",
        )
        urllib.request.urlopen(req, timeout=5).read()
        return True
    except Exception:
        return False


# ----------------------------------------------------------------- winctl ----
def list_windows():
    script = (
        'set out to ""\n'
        'tell application "System Events"\n'
        '  repeat with p in (every process whose background only is false)\n'
        '    set pname to name of p\n'
        '    try\n'
        '      if (count of windows of p) > 0 then\n'
        '        set wname to name of window 1 of p\n'
        '        set out to out & pname & "||" & wname & linefeed\n'
        '      end if\n'
        '    end try\n'
        '  end repeat\n'
        'end tell\n'
        'return out\n'
    )
    ok, out = _osa(script, timeout=5)
    items = []
    if ok and out:
        for idx, line in enumerate(out.splitlines(), 1):
            parts = line.split("||", 1)
            pname = parts[0].strip()
            wname = (parts[1] if len(parts) > 1 else pname).strip()
            if pname:
                items.append({"h": idx, "title": f"{pname} — {wname}" if wname != pname else pname, "app": pname, "fg": idx == 1})
    return items


def focus_window(h):
    for w in list_windows():
        if w["h"] == int(h):
            safe_app = w["app"].replace("\\", "\\\\").replace('"', '\\"')
            ok, _ = _osa(f'tell application "{safe_app}" to activate')
            return ok
    return False


def window_action(h, act):
    if act == "focus":
        return focus_window(h)
    return False


def list_procs(limit=40):
    if psutil is None:
        return []
    out = []
    for p in psutil.process_iter(["pid", "name", "cpu_percent", "memory_info"]):
        try:
            name = p.info.get("name") or ""
            if not name or name in _PROTECTED:
                continue
            mem = (p.info["memory_info"].rss / 1048576.0) if p.info.get("memory_info") else 0.0
            out.append({"pid": p.info["pid"], "name": name, "cpu": round(p.info.get("cpu_percent") or 0.0, 1), "mem": round(mem, 1)})
        except Exception:
            continue
    out.sort(key=lambda x: x["mem"], reverse=True)
    return out[:int(limit)]


def kill_proc(pid, force=False):
    if psutil is None:
        return False, "psutil غير مثبت"
    try:
        p = psutil.Process(int(pid))
        if p.name() in _PROTECTED:
            return False, "عملية نظام محمية"
        p.kill() if force else p.terminate()
        return True, "تم"
    except Exception as e:
        return False, str(e)


def stats():
    if psutil is None:
        return {"ok": False, "error": "psutil غير مثبت"}
    vm = psutil.virtual_memory()
    disk = psutil.disk_usage("/")
    bat = psutil.sensors_battery()
    net = psutil.net_io_counters()
    return {
        "ok": True,
        "cpu": psutil.cpu_percent(interval=None),
        "ram": {"used": vm.used, "total": vm.total, "pct": vm.percent},
        "disk": {"used": disk.used, "total": disk.total, "pct": disk.percent},
        "battery": {"pct": round(bat.percent), "plugged": bool(bat.power_plugged)} if bat else None,
        "net": {"up": net.bytes_sent, "down": net.bytes_recv},
        "uptime": int(time.time() - psutil.boot_time()),
    }


def brightness_get():
    return None


def brightness_set(v):
    return False


def launch(target):
    t = str(target or "").strip()
    if not t:
        return False, "هدف فارغ"
    try:
        if t.startswith(("http://", "https://")):
            webbrowser.open(t)
        elif os.path.exists(t):
            subprocess.Popen(["open", t])
        else:
            subprocess.Popen(["open", "-a", t])
        return True, "تم التشغيل"
    except Exception as e:
        return False, str(e)
