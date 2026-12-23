"""System actions: power, volume, audio devices, clipboard, Wake-on-LAN, autostart."""
import ctypes
import re
import socket
import subprocess
import sys
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import netinfo


def _com_init():
    try:
        import comtypes
        comtypes.CoInitialize()
    except Exception:
        pass


AUDIO_EXEC = ThreadPoolExecutor(max_workers=1, initializer=_com_init)   # COM wants one fixed thread
NOWIN = 0x08000000


# ---------------------------------------------------------------- power ----
_timer = None
ACTIONS = ("shutdown", "restart", "hibernate", "sleep", "lock")


def _do(action):
    if action == "shutdown":
        subprocess.Popen(["shutdown", "/s", "/t", "0"], creationflags=NOWIN)
    elif action == "restart":
        subprocess.Popen(["shutdown", "/r", "/t", "0"], creationflags=NOWIN)
    elif action == "hibernate":
        subprocess.Popen(["shutdown", "/h"], creationflags=NOWIN)
    elif action == "sleep":
        ctypes.windll.powrprof.SetSuspendState(0, 1, 0)
    elif action == "lock":
        ctypes.windll.user32.LockWorkStation()


def power(action, delay=0):
    """delay in seconds (max 24 h). Delayed shutdown/restart use Windows' own timer so they survive us."""
    global _timer
    if action not in ACTIONS:
        raise ValueError(action)
    delay = min(max(int(delay or 0), 0), 86400)
    cancel_power()
    if delay and action in ("shutdown", "restart"):
        subprocess.Popen(["shutdown", "/s" if action == "shutdown" else "/r", "/t", str(delay)], creationflags=NOWIN)
        return
    _timer = threading.Timer(delay or 0.8, _do, args=(action,))    # 0.8 s: let the HTTP reply go out first
    _timer.daemon = True
    _timer.start()


def cancel_power():
    global _timer
    if _timer:
        _timer.cancel()
        _timer = None
    try:
        subprocess.run(["shutdown", "/a"], creationflags=NOWIN, capture_output=True, timeout=5)
    except Exception:
        pass


# --------------------------------------------------------------- volume ----
def _endpoint():
    from ctypes import POINTER, cast
    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
    dev = AudioUtilities.GetSpeakers()
    ev = getattr(dev, "EndpointVolume", None)
    if ev is not None:
        return ev
    iface = dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
    return cast(iface, POINTER(IAudioEndpointVolume))


def get_volume():
    ev = _endpoint()
    return {"v": round(float(ev.GetMasterVolumeLevelScalar()), 3), "m": bool(ev.GetMute())}


def set_volume(v=None, mute=None):
    ev = _endpoint()
    if v is not None:
        ev.SetMasterVolumeLevelScalar(min(max(float(v), 0.0), 1.0), None)
    if mute is not None:
        ev.SetMute(1 if mute else 0, None)
    return get_volume()


def list_devices():
    from pycaw.pycaw import AudioUtilities
    spk = AudioUtilities.GetSpeakers()
    cur = getattr(spk, "id", None) or spk.GetId()
    out = []
    for d in AudioUtilities.GetAllDevices():
        did = getattr(d, "id", "") or ""
        if not did.startswith("{0.0.0.00000000}"):          # playback devices only
            continue
        st = getattr(d, "state", None)
        if st is not None and "ACTIVE" not in str(getattr(st, "name", st)).upper():
            continue
        out.append({"id": did, "name": d.FriendlyName, "cur": did == cur})
    return out


def set_default_device(dev_id):
    """Switch the default playback device (uses the undocumented IPolicyConfig COM interface)."""
    from comtypes import COMMETHOD, GUID, HRESULT, CoCreateInstance, IUnknown
    from ctypes import c_int, c_wchar_p

    def dummy(name):
        return COMMETHOD([], HRESULT, name)

    class IPolicyConfig(IUnknown):
        _iid_ = GUID("{f8679f50-850a-41cf-9c72-430f290290c8}")
        _methods_ = (
            dummy("GetMixFormat"), dummy("GetDeviceFormat"), dummy("ResetDeviceFormat"),
            dummy("SetDeviceFormat"), dummy("GetProcessingPeriod"), dummy("SetProcessingPeriod"),
            dummy("GetShareMode"), dummy("SetShareMode"), dummy("GetPropertyValue"), dummy("SetPropertyValue"),
            COMMETHOD([], HRESULT, "SetDefaultEndpoint",
                      (["in"], c_wchar_p, "wszDeviceId"), (["in"], c_int, "role")),
            dummy("SetEndpointVisibility"),
        )

    pc = CoCreateInstance(GUID("{870af99c-171d-4f9e-af0d-e63df40c2bc9}"), IPolicyConfig)
    for role in (0, 1, 2):          # console, multimedia, communications
        pc.SetDefaultEndpoint(dev_id, role)


# ---------------------------------------------------------- app mixer ----
def mixer_list():
    from pycaw.pycaw import AudioUtilities
    out, seen = [], set()
    for ses in AudioUtilities.GetAllSessions():
        try:
            if ses.Process is None or ses.ProcessId in seen:
                continue
            vol = ses.SimpleAudioVolume
            seen.add(ses.ProcessId)
            out.append({"pid": ses.ProcessId, "name": ses.Process.name(),
                        "v": round(float(vol.GetMasterVolume()), 3), "m": bool(vol.GetMute())})
        except Exception:
            continue
    return out


def mixer_set(pid, v=None, mute=None):
    from pycaw.pycaw import AudioUtilities
    for ses in AudioUtilities.GetAllSessions():
        try:
            if ses.ProcessId != int(pid):
                continue
            vol = ses.SimpleAudioVolume
            if v is not None:
                vol.SetMasterVolume(min(max(float(v), 0.0), 1.0), None)
            if mute is not None:
                vol.SetMute(1 if mute else 0, None)
        except Exception:
            continue
    return mixer_list()


# ------------------------------------------------------------ clipboard ----
def clip_get():
    import pyperclip
    return pyperclip.paste()


def clip_set(text):
    import pyperclip
    pyperclip.copy(text)


# ---------------------------------------------------------- wake on lan ----
def wake(mac, bcast=None):
    raw = re.sub(r"[^0-9a-fA-F]", "", mac or "")
    if len(raw) != 12:
        raise ValueError("MAC غير صحيح")
    pkt = b"\xff" * 6 + bytes.fromhex(raw) * 16
    targets = {bcast} if bcast else set(netinfo.broadcasts()) | {"255.255.255.255"}
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    try:
        for t in targets:
            for port in (9, 7):
                s.sendto(pkt, (t, port))
    finally:
        s.close()


# ------------------------------------------------------------ autostart ----
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def set_autostart(on):
    import winreg
    if getattr(sys, "frozen", False):
        cmd = f'"{sys.executable}" --hidden'
    else:
        pyw = Path(sys.executable).with_name("pythonw.exe")
        cmd = f'"{pyw}" "{Path(__file__).with_name("app.py")}" --hidden'
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, "PCRemote", 0, winreg.REG_SZ, cmd)
        else:
            try:
                winreg.DeleteValue(k, "PCRemote")
            except FileNotFoundError:
                pass


# ------------------------------------------- admin helpers (UAC prompt) ----
FW_RULE = "PCRemote (Tailscale only)"
TS_RANGES = "100.64.0.0/10,fd7a:115c:a1e0::/48"


def _runas(cmdline):
    """Run a cmd.exe command line elevated (Windows shows its UAC prompt). True if it was launched."""
    r = ctypes.windll.shell32.ShellExecuteW(None, "runas", "cmd.exe", "/c " + cmdline, None, 0)
    return r > 32


def firewall_add(port, lan=False):
    remote = TS_RANGES + (",LocalSubnet" if lan else "")
    return _runas(f'netsh advfirewall firewall delete rule name="{FW_RULE}" & '
                  f'netsh advfirewall firewall add rule name="{FW_RULE}" dir=in action=allow protocol=TCP '
                  f'localport={int(port)} remoteip={remote} profile=any')


def firewall_remove():
    return _runas(f'netsh advfirewall firewall delete rule name="{FW_RULE}"')


def _launch_cmd():
    if getattr(sys, "frozen", False):
        return f'\"{sys.executable}\" --hidden'
    pyw = Path(sys.executable).with_name("pythonw.exe")
    return f'\"{pyw}\" \"{Path(__file__).with_name("app.py")}\" --hidden'


def set_elevated_autostart(on):
    """Scheduled task that starts the app with admin rights at logon (so it can control admin windows)."""
    if on:
        return _runas(f'schtasks /create /tn PCRemote /tr "{_launch_cmd()}" /sc onlogon /rl highest /f')
    return _runas("schtasks /delete /tn PCRemote /f")


def notify_ntfy(topic, title, message):
    """Fire-and-forget phone push through ntfy. Title goes in the body (headers must be ASCII)."""
    topic = (topic or "").strip()
    if not topic:
        return

    def _send():
        try:
            url = topic if topic.startswith(("http://", "https://")) else f"https://ntfy.sh/{topic}"
            req = urllib.request.Request(url, data=f"{title}\n{message}".encode("utf-8"),
                                         headers={"Title": "PC Remote"}, method="POST")
            urllib.request.urlopen(req, timeout=5).read()
        except Exception:
            pass

    threading.Thread(target=_send, daemon=True).start()


if sys.platform == "darwin":
    from macctl import (power, cancel_power, get_volume, set_volume, list_devices,
                        set_default_device, mixer_list, mixer_set, clip_get, clip_set,
                        wake, set_autostart, firewall_add, firewall_remove,
                        set_elevated_autostart, notify_ntfy)
