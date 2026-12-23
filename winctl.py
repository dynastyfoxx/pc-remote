"""Windows helpers: window list/switch, process list/kill, stats, brightness, launching.
ctypes handles are fetched lazily so the module imports anywhere (tests run on Linux)."""
import ctypes
import os
import subprocess
import sys
import time
import webbrowser
from ctypes import wintypes

import psutil

NOWIN = 0x08000000
PROTECTED = {"system", "system idle process", "registry", "smss.exe", "csrss.exe", "wininit.exe",
             "winlogon.exe", "services.exe", "lsass.exe", "svchost.exe", "dwm.exe", "fontdrvhost.exe"}


def _u():
    u = ctypes.windll.user32
    u.IsWindowVisible.argtypes = [wintypes.HWND]
    u.IsWindow.argtypes = [wintypes.HWND]
    u.IsIconic.argtypes = [wintypes.HWND]
    u.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    u.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    u.GetWindow.restype = wintypes.HWND
    u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    u.SetForegroundWindow.argtypes = [wintypes.HWND]
    u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    u.GetForegroundWindow.restype = wintypes.HWND
    return u


# ------------------------------------------------------------- windows ----
def list_windows():
    u = _u()
    dwm = ctypes.windll.dwmapi
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    fg = u.GetForegroundWindow()
    out = []

    def cb(hwnd, _lp):
        try:
            if not u.IsWindowVisible(hwnd):
                return True
            n = u.GetWindowTextLengthW(hwnd)
            if n == 0:
                return True
            ex = u.GetWindowLongW(hwnd, -20)
            if (ex & 0x80) and not (ex & 0x40000):      # tool window without WS_EX_APPWINDOW
                return True
            if u.GetWindow(hwnd, 4):                    # owned window
                return True
            cloaked = wintypes.DWORD(0)
            dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), 4)
            if cloaked.value:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            u.GetWindowTextW(hwnd, buf, n + 1)
            pid = wintypes.DWORD(0)
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            out.append({"h": int(hwnd or 0), "title": buf.value[:120], "pid": int(pid.value), "fg": hwnd == fg})
        except Exception:
            pass
        return True

    u.EnumWindows(proc(cb), 0)
    return out[:50]


def _valid_window(h):
    return any(w["h"] == int(h) for w in list_windows())


def focus_window(h):
    u = _u()
    h = int(h)
    if not _valid_window(h):
        raise ValueError("النافذة لم تعد موجودة")
    if u.IsIconic(h):
        u.ShowWindow(h, 9)                        # SW_RESTORE
    u.keybd_event(0x12, 0, 0, 0)                  # a tap on Alt lets SetForegroundWindow succeed
    u.keybd_event(0x12, 0, 2, 0)
    u.SetForegroundWindow(h)


def window_action(h, act):
    u = _u()
    h = int(h)
    if not _valid_window(h):
        raise ValueError("النافذة لم تعد موجودة")
    if act == "close":
        u.PostMessageW(h, 0x0010, 0, 0)           # WM_CLOSE: the app may ask to save first
    elif act == "min":
        u.ShowWindow(h, 6)
    elif act == "max":
        u.ShowWindow(h, 3)
    elif act == "restore":
        u.ShowWindow(h, 9)
    else:
        raise ValueError(act)


# ------------------------------------------------------------ processes ----
_pcache = {}


def list_procs(limit=40):
    cur, rows = {}, []
    for p in psutil.process_iter():
        try:
            pp = _pcache.get(p.pid) or p
            cur[p.pid] = pp
            with pp.oneshot():
                rows.append({"pid": pp.pid, "name": pp.name(), "mem": round(pp.memory_info().rss / 1048576, 1),
                             "cpu": round(pp.cpu_percent(None), 1)})
        except psutil.Error:
            continue
    _pcache.clear()
    _pcache.update(cur)
    rows.sort(key=lambda r: r["mem"], reverse=True)
    return rows[:limit]


def kill_proc(pid, force=False):
    pid = int(pid)
    if pid == os.getpid() or pid <= 4:
        raise ValueError("لا يمكن إنهاء هذه العملية")
    p = psutil.Process(pid)
    if p.name().lower() in PROTECTED:
        raise ValueError("عملية نظام محمية")
    name = p.name()
    p.kill() if force else p.terminate()
    try:
        p.wait(2)
    except psutil.TimeoutExpired:
        if not force:
            p.kill()
    return name


# ---------------------------------------------------------------- stats ----
_net = {"t": 0.0, "sent": 0, "recv": 0}


def stats():
    vm = psutil.virtual_memory()
    anchor = os.environ.get("SystemDrive", "C:") + "\\" if sys.platform == "win32" else "/"
    try:
        du = psutil.disk_usage(anchor)
        disk = {"used": du.used, "total": du.total, "pct": du.percent}
    except OSError:
        disk = None
    n, now = psutil.net_io_counters(), time.time()
    up = down = 0.0
    if _net["t"]:
        dt = max(now - _net["t"], 0.001)
        up, down = (n.bytes_sent - _net["sent"]) / dt, (n.bytes_recv - _net["recv"]) / dt
    _net.update(t=now, sent=n.bytes_sent, recv=n.bytes_recv)
    bat = None
    try:
        b = psutil.sensors_battery()
        if b is not None:
            bat = {"pct": round(b.percent), "plugged": bool(b.power_plugged)}
    except Exception:
        pass
    return {"cpu": psutil.cpu_percent(None), "ram": {"used": vm.used, "total": vm.total, "pct": vm.percent},
            "disk": disk, "net": {"up": round(up), "down": round(down)}, "battery": bat,
            "uptime": int(now - psutil.boot_time())}


# ----------------------------------------------------------- brightness ----
def _ps(cmd):
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
                       capture_output=True, timeout=8, creationflags=NOWIN)
    return r.stdout.decode("utf-8", "replace").strip()


def brightness_get():
    out = _ps("(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightness).CurrentBrightness")
    try:
        return int(out.split()[0])
    except (ValueError, IndexError):
        raise RuntimeError("التحكم بالسطوع يعمل مع شاشة اللابتوب فقط (الشاشات الخارجية لا تدعمه)")


def brightness_set(v):
    v = min(max(int(v), 0), 100)
    _ps(f"(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods).WmiSetBrightness(1,{v})")
    return v


# --------------------------------------------------------------- launch ----
def launch(target):
    """target comes from the PC-side shortcut list, never from the phone."""
    t = str(target).strip()
    if t.lower().startswith(("http://", "https://")):
        webbrowser.open(t)
    else:
        os.startfile(t)


if sys.platform == "darwin":
    from macctl import (list_windows, focus_window, window_action, list_procs,
                        kill_proc, stats, brightness_get, brightness_set, launch)
