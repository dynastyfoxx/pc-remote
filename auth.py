"""Pairing, per-device tokens, roles, PIN and brute-force lock.

Model:
  * The QR / link carries a *pair key*. It can only START a pairing: the PC owner has to
    press "Allow" on the PC. A leaked pair key alone gives no control.
  * An approved device gets its own random token (only its SHA-256 is stored). Each device
    can be revoked or limited separately, and unused devices expire.
"""
import hashlib
import hmac
import os
import secrets
import threading
import time

MAX_FAILS, LOCK_SECONDS = 6, 300
PENDING_TTL = 90
ROLES = ("full", "limited", "view")
CAPS = {
    "full": {"view", "audio", "input", "files_read", "files_write", "clip", "power", "apps", "privacy"},
    "limited": {"view", "audio", "input", "files_read"},
    "view": {"view", "audio"},
}
ROLE_NAMES = {"full": "كامل", "limited": "محدود", "view": "مشاهدة فقط"}
LOOPBACK = ("127.0.0.1", "::1")


def can(role, cap):
    return cap in CAPS.get(role, ())


def _h(token):
    return hashlib.sha256(token.encode()).hexdigest()


class Auth:
    def __init__(self, cfg, audit=None, on_revoke=None):
        self.cfg = cfg
        self.audit = audit or (lambda *a, **k: None)
        self.on_revoke = on_revoke
        self._lock = threading.RLock()
        self._index = {}
        self._pending = {}
        self._fails = {}
        self._pin_fails = {}
        self._active = {}
        self._last_save = 0.0
        self.rebuild()

    def rebuild(self):
        with self._lock:
            self._index = {d["hash"]: i for i, d in self.cfg["devices"].items() if d.get("hash")}

    # ---------------------------------------------------------- pair key ----
    def pair_key(self):
        return self.cfg["pair_key"]

    def check_pair_key(self, key):
        cleaned = str(key).strip().replace(" ", "").replace("-", "")
        return hmac.compare_digest(cleaned.encode(), str(self.cfg["pair_key"]).encode())

    def rotate_pair_key(self):
        self.cfg.set("pair_key", f"{secrets.randbelow(900000) + 100000}")

    # ------------------------------------------------------------ pairing ----
    def _gc(self, now):
        for rid in [r for r, v in self._pending.items() if now - v["ts"] > PENDING_TTL + 30]:
            self._pending.pop(rid, None)
        for v in self._pending.values():
            if v["status"] == "pending" and now - v["ts"] > PENDING_TTL:
                v["status"] = "expired"

    def new_request(self, ip, name, ua=""):
        now = time.time()
        with self._lock:
            self._gc(now)
            live = [v for v in self._pending.values() if v["status"] == "pending"]
            if len(live) >= 3 or any(v["ip"] == ip for v in live):
                return None
            rid = secrets.token_urlsafe(12)
            self._pending[rid] = {"rid": rid, "ip": ip, "name": name, "ua": ua[:120], "ts": now,
                                  "status": "pending", "token": None, "role": None, "dev": None}
        self.audit("pair_request", ip=ip, name=name)
        return rid

    def list_pending(self):
        with self._lock:
            self._gc(time.time())
            return [
                {"rid": v["rid"], "ip": v["ip"], "name": v["name"], "ts": v["ts"]}
                for v in self._pending.values() if v["status"] == "pending"
            ]

    def pending_info(self, rid):
        with self._lock:
            self._gc(time.time())
            v = self._pending.get(rid)
            return dict(v) if v and v["status"] == "pending" else None

    def approve(self, rid, role="full"):
        if role not in ROLES:
            role = "limited"
        with self._lock:
            v = self._pending.get(rid)
            if not v or v["status"] != "pending" or time.time() - v["ts"] > PENDING_TTL:
                return None
            token = secrets.token_urlsafe(24)
            dev_id = secrets.token_hex(4)
            now = time.time()
            self.cfg["devices"][dev_id] = {"name": v["name"], "hash": _h(token), "role": role,
                                           "created": now, "last_seen": now, "ip": v["ip"]}
            self.cfg.save()
            self._index[_h(token)] = dev_id
            v.update(status="approved", token=token, role=role, dev=dev_id)
            self.audit("pair_approved", ip=v["ip"], name=v["name"], role=role, dev=dev_id)
        if self.cfg["rotate_pair_key"]:
            self.rotate_pair_key()
        return dev_id

    def deny(self, rid):
        with self._lock:
            v = self._pending.get(rid)
            if v and v["status"] == "pending":
                v["status"] = "denied"
                self.audit("pair_denied", ip=v["ip"], name=v["name"])
                return v["ip"]
        return None

    def poll(self, rid):
        """Phone polls this. The token is handed out exactly once."""
        with self._lock:
            self._gc(time.time())
            v = self._pending.get(rid)
            if not v:
                return {"status": "expired"}
            out = {"status": v["status"]}
            if v["status"] == "approved":
                out.update(token=v["token"], role=v["role"])
            if v["status"] != "pending":
                self._pending.pop(rid, None)        # every final answer is delivered exactly once
            return out

    # ------------------------------------------------------------- tokens ----
    def verify(self, token):
        if not token or len(token) > 100:
            return None
        dev_id = self._index.get(_h(token))
        if not dev_id:
            return None
        revoked = None
        with self._lock:
            d = self.cfg["devices"].get(dev_id)
            if not d:
                return None
            now = time.time()
            days = self.cfg["expire_days"]
            if days and now - d.get("last_seen", d.get("created", now)) > days * 86400:
                revoked = dev_id
            else:
                d["last_seen"] = now
                if now - self._last_save > 300:
                    self._last_save = now
                    self.cfg.save()
                res = {"id": dev_id, "name": d["name"], "role": d["role"]}
        if revoked:
            self.revoke(revoked, "expired")
            return None
        return res

    def list_devices(self):
        with self._lock:
            return [{"id": i, "name": d["name"], "role": d["role"], "created": d.get("created", 0),
                     "last_seen": d.get("last_seen", 0), "ip": d.get("ip", "")}
                    for i, d in self.cfg["devices"].items()]

    def revoke(self, dev_id, why="revoked"):
        with self._lock:
            d = self.cfg["devices"].pop(dev_id, None)
            if not d:
                return False
            self._index.pop(d.get("hash"), None)
            self.cfg.save()
        self.audit("device_" + why, dev=dev_id, name=d.get("name"))
        if self.on_revoke:
            self.on_revoke(dev_id)
        return True

    def revoke_all(self):
        for i in [d["id"] for d in self.list_devices()]:
            self.revoke(i)

    def set_role(self, dev_id, role):
        if role not in ROLES:
            return False
        with self._lock:
            d = self.cfg["devices"].get(dev_id)
            if not d:
                return False
            d["role"] = role
            self.cfg.save()
        self.audit("device_role", dev=dev_id, role=role)
        if self.on_revoke:
            self.on_revoke(dev_id)   # force reconnect so WebSocket & UI apply the new role immediately
        return True

    # ------------------------------------------------------- brute force ----
    @staticmethod
    def _exempt(ip):
        return ip in LOOPBACK

    def locked(self, ip):
        if self._exempt(ip):
            return False
        now = time.time()
        with self._lock:
            t = [x for x in self._fails.get(ip, []) if now - x < LOCK_SECONDS]
            if t:
                self._fails[ip] = t
            else:
                self._fails.pop(ip, None)
            return len(t) >= MAX_FAILS

    def fail(self, ip):
        if self._exempt(ip):
            return
        with self._lock:
            self._fails.setdefault(ip, []).append(time.time())
            if len(self._fails) > 500:
                self._fails.pop(next(iter(self._fails)))

    # ------------------------------------------------------ idle timeout ----
    def touch_active(self, dev_id):
        with self._lock:
            self._active[dev_id] = time.time()

    def is_idle(self, dev_id):
        mins = int(self.cfg.get("idle_minutes", 0) or 0)
        if mins <= 0 or not self.has_pin():
            return False
        with self._lock:
            last = self._active.get(dev_id, time.time())
        return (time.time() - last) > (mins * 60)

    # --------------------------------------------------------------- PIN ----
    def has_pin(self):
        return bool(self.cfg["pin_hash"])

    @staticmethod
    def _pin_hash(pin, salt):
        return hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt), 200_000).hex()

    def set_pin(self, pin):
        if not pin:
            self.cfg.set("pin_hash", "")
            self.cfg.set("pin_salt", "")
            self.audit("pin_cleared")
            return
        if not (4 <= len(pin) <= 12):
            raise ValueError("PIN من 4 إلى 12 خانة")
        salt = os.urandom(16).hex()
        self.cfg.set("pin_salt", salt)
        self.cfg.set("pin_hash", self._pin_hash(pin, salt))
        self.audit("pin_set")

    def check_pin(self, ip, pin):
        """-> (ok, locked). An empty PIN is 'not supplied yet', not a failed attempt."""
        if not self.has_pin():
            return True, False
        if not pin:
            return False, False
        now = time.time()
        with self._lock:
            t = [x for x in self._pin_fails.get(ip, []) if now - x < LOCK_SECONDS]
            self._pin_fails[ip] = t
            if len(t) >= 5 and not self._exempt(ip):
                return False, True
        ok = hmac.compare_digest(self._pin_hash(str(pin), self.cfg["pin_salt"]), self.cfg["pin_hash"])
        if not ok:
            with self._lock:
                self._pin_fails.setdefault(ip, []).append(time.time())
            self.audit("pin_wrong", ip=ip)
        return ok, False
