"""Network helpers: Tailscale detection, LAN addresses, who is allowed to connect."""
import ipaddress
import json
import os
import shutil
import subprocess
import sys
import time

import psutil

CGNAT = ipaddress.ip_network("100.64.0.0/10")          # Tailscale IPv4 range
TS6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")      # Tailscale IPv6 range
PRIVATE = [ipaddress.ip_network(n) for n in
           ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "fc00::/7", "fe80::/10")]


def ip_kind(ip):
    """'local' | 'tailscale' | 'lan' | 'other'"""
    try:
        a = ipaddress.ip_address(str(ip).split("%")[0])
    except ValueError:
        return "other"
    if getattr(a, "ipv4_mapped", None):
        a = a.ipv4_mapped
    if a.is_loopback:
        return "local"
    if a in CGNAT or a in TS6:
        return "tailscale"
    if any(a in n for n in PRIVATE):
        return "lan"
    return "other"


_cache = {}


def _cached(key, ttl, fn):
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    val = fn()
    _cache[key] = (now, val)
    return val


def tailscale_ip():
    def f():
        for nic, addrs in psutil.net_if_addrs().items():
            for a in addrs:
                if a.family.name == "AF_INET" and ip_kind(a.address) == "tailscale":
                    return a.address
        return None
    return _cached("ts", 10, f)


def lan_ips():
    def f():
        out = []
        for nic, addrs in psutil.net_if_addrs().items():
            for a in addrs:
                if a.family.name == "AF_INET" and ip_kind(a.address) == "lan" \
                        and not a.address.startswith("169.254."):
                    out.append(a.address)
        return out
    return _cached("lan", 10, f)


def mac_of(ip):
    for nic, addrs in psutil.net_if_addrs().items():
        if any(a.family.name == "AF_INET" and a.address == ip for a in addrs):
            for a in addrs:
                if a.family == psutil.AF_LINK:
                    return a.address.replace("-", ":").upper()
    return None


def broadcasts():
    out = set()
    for nic, addrs in psutil.net_if_addrs().items():
        for a in addrs:
            if a.family.name == "AF_INET" and a.netmask and ip_kind(a.address) == "lan":
                try:
                    out.add(str(ipaddress.ip_network(f"{a.address}/{a.netmask}", strict=False).broadcast_address))
                except ValueError:
                    pass
    return sorted(out)


def ip_allowed(ip, allow_lan):
    k = ip_kind(ip)
    if k in ("local", "tailscale"):
        return True
    # No Tailscale on this PC at all -> the home network is the only way in.
    return k == "lan" and (allow_lan or tailscale_ip() is None)


# ---- Tailscale CLI helpers (best effort, need the tailscale CLI) ----
def _cli():
    p = shutil.which("tailscale")
    if p:
        return p
    for c in (
        r"C:\Program Files\Tailscale\tailscale.exe",
        r"C:\Program Files (x86)\Tailscale\tailscale.exe",
        "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
    ):
        if os.path.exists(c):
            return c
    return None


_NOWIN = 0x08000000 if sys.platform == "win32" else 0     # CREATE_NO_WINDOW


def _run(args, timeout=15):
    cli = _cli()
    if not cli:
        return False, "لم أجد برنامج tailscale على الكمبيوتر"
    try:
        r = subprocess.run([cli] + args, capture_output=True, timeout=timeout, creationflags=_NOWIN)
    except Exception as e:
        return False, str(e)
    out = (r.stdout + r.stderr).decode("utf-8", "replace").strip()
    return r.returncode == 0, out[-500:]


def _status_json():
    ok, out = _run(["status", "--json"], timeout=4)
    if not ok:
        return {}
    try:
        return json.loads(out)
    except Exception:
        return {}


def _status():
    data = _cached("status", 30, _status_json)
    names = {}
    for peer in (data.get("Peer") or {}).values():
        for ip in peer.get("TailscaleIPs") or []:
            names[ip] = peer.get("HostName") or peer.get("DNSName", "").split(".")[0]
    return names


def name_for(ip):
    return _status().get(ip) or ip


def tailscale_dns():
    """This PC's MagicDNS name, e.g. mypc.tail1234.ts.net (None if unknown)."""
    me = _cached("status", 30, _status_json).get("Self") or {}
    n = (me.get("DNSName") or "").rstrip(".")
    return n or None


def serve_enable(port):
    """HTTPS in front of the app: https://<name>.ts.net -> 127.0.0.1:port (inside the tailnet only)."""
    return _run(["serve", "--bg", "--https=443", f"http://127.0.0.1:{int(port)}"])


def serve_disable():
    return _run(["serve", "--https=443", "off"])


def bind_hosts(allow_lan=False):
    """Return host addresses the HTTP server should bind to.
    By default binds ONLY to the Tailscale IP (plus 127.0.0.1 for tailscale serve / local health),
    never exposing the port on the local Wi-Fi/LAN unless allow_lan is explicitly enabled.
    """
    if allow_lan:
        return ["0.0.0.0"]
    ts = tailscale_ip()
    if ts:
        return [ts, "127.0.0.1"]
    return ["127.0.0.1"]


def is_installed():
    return bool(_cli())


def install_tailscale():
    """Attempt automatic Tailscale install via Windows winget.
    Returns (ok, message)."""
    wg = shutil.which("winget")
    if not wg:
        return False, "winget_missing"
    try:
        r = subprocess.run(
            [wg, "install", "--id", "Tailscale.Tailscale", "-e",
             "--accept-package-agreements", "--accept-source-agreements"],
            capture_output=True, timeout=300, creationflags=_NOWIN,
        )
        invalidate()
        if r.returncode == 0 or is_installed():
            return True, "تم تثبيت Tailscale بنجاح"
        out = (r.stdout + r.stderr).decode("utf-8", "replace").strip()
        return False, out[-300:] or f"رمز الخروج: {r.returncode}"
    except Exception as e:
        return False, str(e)


def invalidate():
    """Forget cached Tailscale answers (after turning HTTPS on/off)."""
    _cache.clear()
