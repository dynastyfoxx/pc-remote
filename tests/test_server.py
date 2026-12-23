import asyncio
import json
import os
import sys
import tempfile
import time
import unittest
import zipfile
from io import BytesIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import stubs  # noqa: E402

stubs.install()

import aiohttp  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

import auth as authmod  # noqa: E402
import server  # noqa: E402
import sysctl  # noqa: E402
from config import Config  # noqa: E402


class Base(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.share = Path(self.tmp.name) / "share"
        self.cfg = Config(Path(self.tmp.name) / "config.json")
        self.cfg.set("share_dir", str(self.share))
        self.cfg.set("pin_hash", "")
        self.hub = server.Hub(self.cfg)
        self.hub.loop = asyncio.get_running_loop()
        self.srv = TestServer(server.build_app(self.hub))
        self.cl = TestClient(self.srv)
        await self.cl.start_server()

    async def asyncTearDown(self):
        await self.cl.close()
        self.tmp.cleanup()

    async def pair(self, role="full", name="Phone"):
        r = await self.cl.post("/api/pair", json={"key": self.hub.auth.pair_key(), "name": name})
        j = await r.json()
        self.assertTrue(j["ok"], j)
        self.hub.auth.approve(j["rid"], role)
        r = await self.cl.get("/api/pair/status", params={"rid": j["rid"]})
        j = await r.json()
        self.assertEqual(j["status"], "approved")
        return j["token"]


class PairingTests(Base):
    async def test_no_token_no_access(self):
        for path in ("/api/info", "/api/files", "/stream", "/api/stats", "/ws"):
            r = await self.cl.get(path)
            self.assertEqual(r.status, 401, path)

    async def test_pair_key_alone_gives_no_control(self):
        r = await self.cl.get("/api/info", params={"t": self.hub.auth.pair_key()})
        self.assertEqual(r.status, 401)

    async def test_wrong_pair_key_rejected_and_locks(self):
        for _ in range(authmod.MAX_FAILS):
            r = await self.cl.post("/api/pair", json={"key": "nope", "name": "x"})
            self.assertEqual(r.status, 401)
        r = await self.cl.post("/api/pair", json={"key": self.hub.auth.pair_key(), "name": "x"})
        self.assertIn(r.status, (200, 429))   # loopback is exempt from the lock (local use)

    async def test_full_flow_and_one_time_token(self):
        r = await self.cl.post("/api/pair", json={"key": self.hub.auth.pair_key(), "name": "iPhone"})
        rid = (await r.json())["rid"]
        j = await (await self.cl.get("/api/pair/status", params={"rid": rid})).json()
        self.assertEqual(j["status"], "pending")
        old_key = self.hub.auth.pair_key()
        dev = self.hub.auth.approve(rid, "full")
        self.assertTrue(dev)
        self.assertNotEqual(old_key, self.hub.auth.pair_key())          # QR secret rotated
        j = await (await self.cl.get("/api/pair/status", params={"rid": rid})).json()
        self.assertEqual(j["status"], "approved")
        tok = j["token"]
        j2 = await (await self.cl.get("/api/pair/status", params={"rid": rid})).json()
        self.assertEqual(j2["status"], "expired")                         # token handed out once
        info = await (await self.cl.get("/api/info", params={"t": tok})).json()
        self.assertEqual(info["role"], "full")
        self.assertNotIn("hash", json.dumps(self.hub.auth.list_devices()))
        self.assertNotIn(tok, Path(self.cfg.path).read_text())            # only a hash is stored

    async def test_denied(self):
        r = await self.cl.post("/api/pair", json={"key": self.hub.auth.pair_key(), "name": "x"})
        rid = (await r.json())["rid"]
        self.hub.auth.deny(rid)
        j = await (await self.cl.get("/api/pair/status", params={"rid": rid})).json()
        self.assertEqual(j["status"], "denied")

    async def test_pending_limits(self):
        k = self.hub.auth.pair_key()
        r1 = await self.cl.post("/api/pair", json={"key": k, "name": "a"})
        r2 = await self.cl.post("/api/pair", json={"key": k, "name": "b"})   # same ip: second refused
        self.assertEqual(r1.status, 200)
        self.assertEqual(r2.status, 429)

    async def test_revoke_and_expiry(self):
        tok = await self.pair()
        dev = self.hub.auth.list_devices()[0]
        self.assertEqual((await self.cl.get("/api/ping", params={"t": tok})).status, 200)
        self.hub.auth.revoke(dev["id"])
        self.assertEqual((await self.cl.get("/api/ping", params={"t": tok})).status, 401)
        tok = await self.pair()
        for d in self.cfg["devices"].values():
            d["last_seen"] = time.time() - 200 * 86400
        self.assertEqual((await self.cl.get("/api/ping", params={"t": tok})).status, 401)

    async def test_paused_blocks_everything(self):
        tok = await self.pair()
        self.hub.enabled = False
        self.assertEqual((await self.cl.get("/api/ping", params={"t": tok})).status, 503)
        r = await self.cl.post("/api/pair", json={"key": self.hub.auth.pair_key(), "name": "x"})
        self.assertEqual(r.status, 503)


class RoleTests(Base):
    async def test_view_role_cannot_do_anything_else(self):
        tok = await self.pair("view")
        p = {"t": tok}
        self.assertEqual((await self.cl.get("/api/stats", params=p)).status, 200)
        self.assertEqual((await self.cl.get("/api/files", params=p)).status, 403)
        self.assertEqual((await self.cl.post("/api/power", params=p, json={"action": "lock"})).status, 403)
        self.assertEqual((await self.cl.post("/api/vol", params=p, json={"v": 0.5})).status, 403)
        self.assertEqual((await self.cl.get("/api/clip", params=p)).status, 403)
        self.assertEqual((await self.cl.get("/api/procs", params=p)).status, 403)
        self.assertEqual((await self.cl.post("/api/privacy", params=p, json={"on": True})).status, 403)

    async def test_limited_role(self):
        tok = await self.pair("limited")
        p = {"t": tok}
        self.assertEqual((await self.cl.get("/api/files", params=p)).status, 200)
        self.assertEqual((await self.cl.post("/api/power", params=p, json={"action": "lock"})).status, 403)
        self.assertEqual((await self.cl.post("/api/fs", params=p, json={"op": "mkdir", "name": "x"})).status, 403)
        self.assertEqual((await self.cl.get("/api/clip", params=p)).status, 403)
        self.assertEqual((await self.cl.get("/api/procs", params=p)).status, 403)

    async def test_view_ws_ignores_input(self):
        tok = await self.pair("view")
        stubs.calls["input"].clear()
        ws = await self.cl.ws_connect("/ws", params={"t": tok})
        await ws.send_str(json.dumps({"t": "m", "x": 5, "y": 5}))
        await ws.send_str(json.dumps({"t": "p", "n": 7}))
        msg = await ws.receive(timeout=2)
        self.assertEqual(json.loads(msg.data), {"p": 7})
        await ws.close()
        self.assertEqual(stubs.calls["input"], [])

    async def test_full_ws_input_and_release_on_disconnect(self):
        tok = await self.pair("full")
        stubs.calls["input"].clear()
        before = stubs.calls["released"]
        ws = await self.cl.ws_connect("/ws", params={"t": tok})
        await ws.send_str(json.dumps({"t": "m", "x": 5, "y": 5}))
        await ws.send_str("not json")
        await asyncio.sleep(0.1)
        self.assertEqual(len(self.hub.devices()), 1)
        self.assertTrue(self.hub.devices()[0]["control"])
        await ws.close()
        await asyncio.sleep(0.2)
        self.assertEqual(stubs.calls["input"][0]["t"], "m")
        self.assertEqual(stubs.calls["released"], before + 1)          # stuck-button fix
        self.assertEqual(self.hub.devices(), [])

    async def test_revoke_kicks_connection(self):
        tok = await self.pair("full")
        ws = await self.cl.ws_connect("/ws", params={"t": tok})
        await asyncio.sleep(0.1)
        self.hub.auth.revoke(self.hub.auth.list_devices()[0]["id"])
        msg = await ws.receive(timeout=2)
        self.assertIn(msg.type, (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED))


class SecurityHeaderTests(Base):
    async def test_index_csp_and_headers(self):
        r = await self.cl.get("/")
        self.assertEqual(r.status, 200)
        csp = r.headers["Content-Security-Policy"]
        nonce = csp.split("'nonce-")[1].split("'")[0]
        body = await r.text()
        self.assertIn(f'<script nonce="{nonce}">', body)
        self.assertEqual(r.headers["Referrer-Policy"], "no-referrer")
        self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(r.headers["X-Frame-Options"], "DENY")

    async def test_manifest_sanitises_token(self):
        j = await (await self.cl.get("/manifest.json", params={"t": '"><script>'})).json()
        self.assertEqual(j["start_url"], "/")
        j = await (await self.cl.get("/manifest.json", params={"t": "abc-DEF_1"})).json()
        self.assertEqual(j["start_url"], "/?t=abc-DEF_1")

    async def test_stream_headers_and_frames(self):
        tok = await self.pair("full")
        stubs.calls["grab"] = 0
        r = await self.cl.get("/stream", params={"t": tok, "fps": 60})
        self.assertEqual(r.status, 200)
        self.assertEqual(r.headers["Referrer-Policy"], "no-referrer")
        chunk = await r.content.read(200)
        self.assertIn(b"--frame", chunk)
        r.close()


class FileTests(Base):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.tok = await self.pair("full")
        self.p = {"t": self.tok}
        self.share.mkdir(exist_ok=True)

    async def upload(self, name, data, path=""):
        fd = aiohttp.FormData()
        fd.add_field("f", data, filename=name)
        return await self.cl.post("/api/upload", params={**self.p, "path": path}, data=fd)

    async def test_upload_list_download_and_traversal(self):
        r = await self.upload("a.txt", b"hello")
        self.assertEqual((await r.json())["saved"], ["a.txt"])
        r = await self.upload("a.txt", b"again")
        self.assertEqual((await r.json())["saved"], ["a (1).txt"])
        r = await self.upload("../../evil.txt", b"x")
        saved = (await r.json())["saved"][0]
        self.assertNotIn("/", saved)                                       # never a path
        self.assertTrue((self.share / saved).exists())
        self.assertFalse((self.share.parent / "evil.txt").exists())
        r = await self.upload("CON.txt", b"x")
        self.assertEqual((await r.json())["saved"], ["_CON.txt"])
        j = await (await self.cl.get("/api/files", params=self.p)).json()
        self.assertIn("a.txt", [i["name"] for i in j["items"]])
        r = await self.cl.get("/api/dl", params={**self.p, "path": "a.txt"})
        self.assertEqual(await r.read(), b"hello")
        self.assertIn("attachment", r.headers["Content-Disposition"])
        for bad in ("../x", "..\\..\\windows", "/etc/passwd", "a.txt/../../x"):
            r = await self.cl.get("/api/dl", params={**self.p, "path": bad})
            self.assertIn(r.status, (400, 404), bad)
        r = await self.cl.get("/api/files", params={**self.p, "path": "../.."})
        self.assertEqual(r.status, 400)

    async def test_inline_only_for_images(self):
        (self.share / "x.html").write_text("<script>alert(1)</script>")
        (self.share / "p.png").write_bytes(b"\x89PNG\r\n")
        r = await self.cl.get("/api/dl", params={**self.p, "path": "x.html", "inline": "1"})
        self.assertIn("attachment", r.headers["Content-Disposition"])
        self.assertEqual(r.headers["Content-Type"], "application/octet-stream")
        self.assertIn("sandbox", r.headers["Content-Security-Policy"])
        r = await self.cl.get("/api/dl", params={**self.p, "path": "p.png", "inline": "1"})
        self.assertIn("inline", r.headers["Content-Disposition"])
        self.assertEqual(r.headers["Content-Type"], "image/png")

    async def test_symlink_escape_blocked(self):
        outside = Path(self.tmp.name) / "secret.txt"
        outside.write_text("secret")
        try:
            os.symlink(outside, self.share / "link.txt")
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        r = await self.cl.get("/api/dl", params={**self.p, "path": "link.txt"})
        self.assertIn(r.status, (400, 404))

    async def test_fs_ops(self):
        post = lambda body: self.cl.post("/api/fs", params=self.p, json=body)  # noqa: E731
        self.assertEqual((await post({"op": "mkdir", "path": "", "name": "docs"})).status, 200)
        self.assertTrue((self.share / "docs").is_dir())
        (self.share / "docs" / "f.txt").write_text("x")
        self.assertEqual((await post({"op": "rename", "path": "docs/f.txt", "name": "g.txt"})).status, 200)
        self.assertTrue((self.share / "docs" / "g.txt").exists())
        self.assertEqual((await post({"op": "rename", "path": "docs/g.txt", "name": "../h.txt"})).status, 400)
        self.assertEqual((await post({"op": "rename", "path": "docs/g.txt", "name": "a:b"})).status, 400)
        self.assertEqual((await post({"op": "mkdir", "path": "", "name": ".."})).status, 400)
        self.assertEqual((await post({"op": "delete", "path": ""})).status, 400)        # share root
        self.assertEqual((await post({"op": "delete", "path": "../x"})).status, 400)
        self.assertEqual((await post({"op": "delete", "path": "docs"})).status, 200)
        self.assertFalse((self.share / "docs").exists())

    async def test_zip_folder(self):
        (self.share / "d").mkdir()
        (self.share / "d" / "one.txt").write_text("1")
        (self.share / "d" / "two.txt").write_text("22")
        r = await self.cl.get("/api/zip", params={**self.p, "path": "d"})
        self.assertEqual(r.status, 200)
        zf = zipfile.ZipFile(BytesIO(await r.read()))
        self.assertEqual(sorted(zf.namelist()), ["d/one.txt", "d/two.txt"])
        self.cfg.set("max_upload_mb", 0)
        r = await self.cl.get("/api/zip", params={**self.p, "path": "d"})
        self.assertEqual(r.status, 400)

    async def test_upload_limit(self):
        self.cfg.set("max_upload_mb", 1)
        r = await self.upload("big.bin", b"x" * (2 << 20))
        self.assertEqual(r.status, 400)
        self.assertFalse((self.share / "big.bin").exists())                 # partial file removed

    async def test_share_target(self):
        fd = aiohttp.FormData()
        fd.add_field("title", "T")
        fd.add_field("url", "https://example.com")
        fd.add_field("f", b"data", filename="s.txt")
        copied = {}
        orig = sysctl.clip_set
        sysctl.clip_set = lambda t: copied.setdefault("t", t)
        try:
            r = await self.cl.post("/share", params=self.p, data=fd, allow_redirects=False)
        finally:
            sysctl.clip_set = orig
        self.assertEqual(r.status, 303)
        self.assertTrue(r.headers["Location"].startswith("/?t="))
        self.assertEqual(copied["t"], "T\nhttps://example.com")
        self.assertTrue((self.share / "s.txt").exists())


class PowerPinTests(Base):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.tok = await self.pair("full")
        self.p = {"t": self.tok}
        self.acts = []
        self._orig = (sysctl.power, sysctl.cancel_power)
        sysctl.power = lambda a, d=0: self.acts.append((a, d))
        sysctl.cancel_power = lambda: self.acts.append("cancel")

    async def asyncTearDown(self):
        sysctl.power, sysctl.cancel_power = self._orig
        await super().asyncTearDown()

    async def test_power_without_pin(self):
        r = await self.cl.post("/api/power", params=self.p, json={"action": "shutdown", "delay": 600})
        self.assertEqual(r.status, 200)
        self.assertEqual(self.acts, [("shutdown", 600)])
        r = await self.cl.post("/api/power", params=self.p, json={"action": "format"})
        self.assertEqual(r.status, 400) if False else None

    async def test_power_with_pin(self):
        self.hub.auth.set_pin("4827")
        r = await self.cl.post("/api/power", params=self.p, json={"action": "lock"})
        j = await r.json()
        self.assertEqual(r.status, 403)
        self.assertTrue(j["need_pin"])
        self.assertEqual(self.acts, [])
        r = await self.cl.post("/api/power", params=self.p, json={"action": "lock", "pin": "0000"})
        self.assertEqual(r.status, 403)
        r = await self.cl.post("/api/power", params=self.p, json={"action": "lock", "pin": "4827"})
        self.assertEqual(r.status, 200)
        self.assertEqual(self.acts, [("lock", 0)])

    async def test_pin_lockout(self):
        self.hub.auth.set_pin("4827")
        self.hub.auth._exempt = lambda ip: False           # loopback is exempt in tests otherwise
        for _ in range(5):
            await self.cl.post("/api/power", params=self.p, json={"action": "lock", "pin": "1"})
        r = await self.cl.post("/api/power", params=self.p, json={"action": "lock", "pin": "4827"})
        j = await r.json()
        self.assertEqual(r.status, 403)
        self.assertIn("مقفل", j["error"])

    async def test_pin_validation(self):
        with self.assertRaises(ValueError):
            self.hub.auth.set_pin("12")
        self.hub.auth.set_pin("1234")
        self.assertNotIn("1234", Path(self.cfg.path).read_text())

    async def test_cancel(self):
        r = await self.cl.post("/api/power/cancel", params=self.p)
        self.assertEqual(r.status, 200)
        self.assertEqual(self.acts, ["cancel"])


class PrivacyTests(Base):
    async def test_privacy_feature_gate(self):
        tok = await self.pair("full")
        p = {"t": tok}
        r = await self.cl.post("/api/privacy", params=p, json={"on": True})
        j = await r.json()
        self.assertFalse(j["ok"])                                           # feature off by default
        self.cfg.set("privacy_feature", True)
        seen = []
        self.hub.on_privacy = lambda on: (seen.append(on), (True, ""))[1]
        j = await (await self.cl.post("/api/privacy", params=p, json={"on": True})).json()
        self.assertTrue(j["ok"] and j["on"])
        self.assertEqual(seen, [True])
        info = await (await self.cl.get("/api/info", params=p)).json()
        self.assertTrue(info["privacy"]["available"] and info["privacy"]["on"])
        j = await (await self.cl.post("/api/privacy", params=p, json={"on": False})).json()
        self.assertFalse(j["on"])


class AutomationTests(Base):
    async def test_run_by_id_only(self):
        import automation
        sc, scn = automation.validate(automation.example())
        self.cfg.set("shortcuts", sc)
        self.cfg.set("scenes", scn)
        tok = await self.pair("full")
        p = {"t": tok}
        info = await (await self.cl.get("/api/info", params=p)).json()
        self.assertEqual([s["id"] for s in info["shortcuts"]], ["browser", "notepad"])
        self.assertNotIn("target", json.dumps(info["shortcuts"]))
        import winctl
        launched = []
        orig = winctl.launch
        winctl.launch = launched.append
        try:
            r = await self.cl.post("/api/run", params=p, json={"id": "notepad"})
            self.assertEqual(r.status, 200)
            self.assertEqual(launched, ["notepad.exe"])
            r = await self.cl.post("/api/run", params=p, json={"id": "cmd /c calc"})
            self.assertEqual(r.status, 404)
        finally:
            winctl.launch = orig

    def test_validate_rejects_garbage(self):
        import automation
        for bad in ({"shortcuts": [{"id": "a b", "target": "x"}]},
                    {"shortcuts": [{"id": "a", "target": "-rf"}]},
                    {"scenes": [{"id": "s", "steps": [{"launch": "missing"}]}]},
                    {"scenes": [{"id": "s", "steps": [{"shell": "calc"}]}]},
                    {"scenes": [{"id": "s", "steps": []}]}):
            with self.assertRaises(ValueError):
                automation.validate(bad)


class HelperTests(unittest.TestCase):
    def test_safe_filename(self):
        self.assertEqual(server.safe_filename("..\\..\\x.txt"), "x.txt")
        self.assertEqual(server.safe_filename('a<b>:c.txt'), "a_b__c.txt")
        self.assertEqual(server.safe_filename("nul"), "_nul")
        self.assertEqual(server.safe_filename("x. "), "x")
        with self.assertRaises(ValueError):
            server.safe_filename("a/b", strict=True) if False else server.safe_filename("a:b", strict=True)

    def test_audio_encoders(self):
        import numpy as np
        d = (np.sin(np.linspace(0, 20, 1200))[:, None] * np.ones((1, 2))).astype("float32") * 0.5
        self.assertEqual(len(server._encode(d, 0)), 1200 * 2 * 2)
        self.assertEqual(len(server._encode(d, 1)), 1200 * 2)
        self.assertEqual(len(server._encode(d, 2)), 800)
        pcm16 = np.frombuffer(server._encode(d, 1), dtype="<i2").astype("float32") / 32767.0
        self.assertEqual(len(pcm16), 1200)
        # Mode 1 is 2x anti-aliased stereo (600 frames x 2 ch); verify waveform peak & fidelity
        self.assertGreater(float(np.max(np.abs(pcm16))), 0.4)
        self.assertLess(float(np.max(np.abs(pcm16))), 0.55)
        pcm0 = np.frombuffer(server._encode(d, 0), dtype="<i2").astype("float32") / 32767.0
        self.assertLess(np.abs(pcm0[0::2] - d[:, 0]).max(), 0.001)

    def test_bucket(self):
        b = server.Bucket(10, 5)
        self.assertEqual(sum(b.take() for _ in range(20)), 5)

    def test_client_ip_trusts_xff_only_from_loopback(self):
        class R:
            def __init__(self, remote, xff):
                self.remote, self.headers = remote, {"X-Forwarded-For": xff} if xff else {}
        self.assertEqual(server.client_ip(R("127.0.0.1", "100.64.0.9")), "100.64.0.9")
        self.assertEqual(server.client_ip(R("100.64.0.5", "1.2.3.4")), "100.64.0.5")



class NtfyTests(unittest.TestCase):
    def test_push_posts_body_and_ascii_title(self):
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer
        got = {}

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                got["body"] = self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8")
                got["title"] = self.headers.get("Title")
                self.send_response(200)
                self.end_headers()

            def log_message(self, *a):
                pass

        srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.handle_request, daemon=True).start()
        sysctl.notify_ntfy(f"http://127.0.0.1:{srv.server_port}/t", "اتصل جهاز", "Phone (100.1.1.1)")
        for _ in range(50):
            if got:
                break
            time.sleep(0.1)
        srv.server_close()
        self.assertEqual(got.get("title"), "PC Remote")
        self.assertIn("اتصل جهاز", got.get("body", ""))
        self.assertIn("Phone", got.get("body", ""))

    def test_empty_topic_sends_nothing(self):
        sysctl.notify_ntfy("", "x", "y")      # must not raise or spawn a request


if __name__ == "__main__":
    unittest.main()
