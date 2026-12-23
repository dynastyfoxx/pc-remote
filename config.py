"""Settings stored in %APPDATA%\\PCRemote\\config.json (atomic, thread-safe writes)."""
import copy
import json
import os
import secrets
import sys
import threading
from pathlib import Path

VERSION = "6.1"
APP_NAME = "BridgeOne"


def app_dir():
    base = os.environ.get("APPDATA") or str(Path.home() / ".config")
    d = Path(base) / "PCRemote"
    d.mkdir(parents=True, exist_ok=True)
    return d


def resource(name):
    """Find a bundled file (works from source and from the PyInstaller exe)."""
    return Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / name


DEFAULTS = {
    "pair_key": "",             # QR code secret: can only START a pairing (PC must approve)
    "port": 8765,
    "allow_lan": False,         # also accept the home Wi-Fi, not only Tailscale
    "share_dir": str(Path.home() / "PCRemote"),
    "autostart": False,
    "start_hidden": False,
    "glass_ui": False,
    "auto_update": False,
    "stream_preset": "balanced",
    "devices": {},              # id -> {name, hash, role, created, last_seen, ip}
    "pin_hash": "",
    "pin_salt": "",
    "expire_days": 90,          # a device unused this long must pair again (0 = never)
    "idle_minutes": 15,         # lock active session after inactivity when PIN is set (0 = off)
    "update_url": "",           # optional custom JSON URL for update check; empty = disabled
    "github_repo": "dynastyfoxx/pc-remote",  # auto GitHub Releases update check
    "saved_peers": [],          # saved remote PCs for the Viewer tab: [{"name": ..., "url": ...}]
    "rotate_pair_key": True,    # new QR secret after every successful pairing
    "autolock": False,          # lock Windows when the last controlling device leaves
    "autolock_secs": 60,
    "https_serve": False,       # phone link uses https://<name>.ts.net (tailscale serve)
    "privacy_feature": False,   # privacy mode available at all (opt-in)
    "privacy_black": True,      # black screen on the PC (hidden from the remote view)
    "privacy_block_input": True,  # ignore the PC's own mouse + keyboard
    "privacy_off_on_disconnect": True,
    "max_upload_mb": 4096,
    "ntfy_topic": "",           # optional phone push (ntfy.sh topic or full URL); empty = off
    "shortcuts": [],
    "scenes": [],
}


class Config:
    def __init__(self, path=None):
        self.path = Path(path) if path else app_dir() / "config.json"
        self._lock = threading.RLock()
        self.data = copy.deepcopy(DEFAULTS)
        try:
            loaded = json.loads(self.path.read_text("utf-8"))
            if isinstance(loaded, dict):
                self.data.update(loaded)
        except Exception:
            pass
        self.data.pop("key", None)      # v2 shared key is gone: devices pair again
        if not isinstance(self.data.get("devices"), dict):
            self.data["devices"] = {}
        try:
            p = int(self.data["port"])
            self.data["port"] = p if 1024 <= p <= 65535 else DEFAULTS["port"]
        except (TypeError, ValueError):
            self.data["port"] = DEFAULTS["port"]
        _pk = str(self.data.get("pair_key", ""))
        if not (_pk.isdigit() and len(_pk) == 6):
            self.data["pair_key"] = f"{secrets.randbelow(900000) + 100000}"
        self.save()
        try:
            Path(self.data["share_dir"]).mkdir(parents=True, exist_ok=True)
        except OSError as e:
            print("share dir:", e)

    def __getitem__(self, k):
        with self._lock:
            return self.data[k]

    def get(self, k, d=None):
        with self._lock:
            return self.data.get(k, d)

    def set(self, k, v):
        with self._lock:
            self.data[k] = v
            self.save()

    def save(self):
        with self._lock:
            try:
                tmp = self.path.with_name(self.path.name + ".tmp")
                tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), "utf-8")
                os.replace(tmp, self.path)
            except Exception as e:
                print("config save failed:", e)
