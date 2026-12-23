"""Smoke test of the desktop window (needs a display: run with xvfb-run on Linux)."""
import ctypes
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ["APPDATA"] = tempfile.mkdtemp()
import stubs  # noqa: E402

stubs.install()
import tkinter  # noqa: E402,F401
import assets, auth, automation, logs, netinfo, privacy, psutil, server, sysctl  # noqa: E402,F401

ctypes.windll = types.SimpleNamespace(
    user32=types.SimpleNamespace(GetSystemMetrics=lambda n: {76: 0, 77: 0, 78: 800, 79: 600}.get(n, 0),
                                 LockWorkStation=lambda: stubs.calls.__setitem__("locked", True)),
    kernel32=types.SimpleNamespace())
sys.platform = "win32"
import app as appmod  # noqa: E402
sys.platform = "linux"


class UITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        privacy.exclude_from_capture = lambda h: cls.affinity_ok
        privacy.make_click_through = lambda h: None
        privacy.toplevel_hwnd = lambda w: 1
        cls.affinity_ok = True
        cls.app = appmod.App(hidden=False)
        cls.app.blocker.start = lambda: True
        cls.app.blocker.stop = lambda: None

    def pump(self, n=5):
        for _ in range(n):
            self.app.root.update()
            time.sleep(0.02)

    def test_builds_and_shows_link(self):
        self.pump()
        url = self.app.url_var.get()
        self.assertIn("/?p=", url)
        self.assertNotIn("key=", url)
        self.assertEqual(len(self.app.pages), 6 if sys.platform == 'win32' else 5)
        for k in self.app.pages:
            self.app.show_tab(k)
            self.pump(2)

    def test_pairing_dialog_and_approval(self):
        a = self.app
        rid = a.hub.auth.new_request("100.64.0.9", "Pixel", "UA/1.0")
        a.show_pair(rid)
        self.pump()
        dialogs = [w for w in a.root.winfo_children() if isinstance(w, tkinter.Toplevel) and w.title() == "طلب اقتران جديد"]
        self.assertEqual(len(dialogs), 1)
        old = a.cfg["pair_key"]
        dev = a.hub.auth.approve(rid, "limited")
        a.refresh_link()
        a.refresh_devices()
        self.assertNotEqual(old, a.cfg["pair_key"])
        self.assertIn("Pixel", a.dev_list.get(0))
        a.dev_list.selection_set(0)
        a.set_role("view")
        self.assertEqual(a.cfg["devices"][dev]["role"], "view")
        self.pump(3)                              # the countdown notices the request is gone and closes the dialog
        time.sleep(1.2)
        self.pump(3)
        a.revoke_selected = lambda: a.hub.auth.revoke(dev)
        a.revoke_selected()
        a.refresh_devices()
        self.assertEqual(a.dev_list.size(), 0)

    def test_server_thread_bridge(self):
        import threading
        out = {}
        t = threading.Thread(target=lambda: out.setdefault("v", self.app.call_ui(lambda x: x * 2, 21)))
        t.start()
        for _ in range(40):
            self.pump(1)
            if not t.is_alive():
                break
        t.join(2)
        self.assertEqual(out["v"], 42)

    def test_privacy_mode(self):
        a = self.app
        self.assertEqual(a.apply_privacy(True)[0], False)               # feature is off by default
        a.cfg.set("privacy_feature", True)
        ok, msg = a.apply_privacy(True)
        self.assertTrue(ok, msg)
        self.assertTrue(a.privacy_on and a.hub.privacy and a.black is not None)
        a.apply_privacy(False)
        self.assertFalse(a.privacy_on or a.hub.privacy or a.black)
        type(self).affinity_ok = False                                  # old Windows: no black cover, still blocks input
        ok, msg = a.apply_privacy(True)
        self.assertTrue(ok)
        self.assertIn("2004", msg)
        self.assertIsNone(a.black)
        a.apply_privacy(False)
        type(self).affinity_ok = True
        a.cfg.set("privacy_black", False)
        a.cfg.set("privacy_block_input", False)
        self.assertFalse(a.apply_privacy(True)[0])                      # nothing selected
        a.cfg.set("privacy_black", True)
        a.cfg.set("privacy_block_input", True)

    def test_connection_labels_and_watchdog(self):
        a = self.app
        a.cfg.set("autolock", True)
        a.cfg.set("autolock_secs", 10)
        stubs.calls.pop("locked", None)
        c = a.hub.add("ws", "100.64.0.5", "Phone", None, "d1")
        a.update_connections()
        self.assertIn("يتحكم", a.lbl_dev.cget("text"))
        v = a.hub.add("stream", "100.64.0.6", "Watcher", None, "d2")
        a.update_connections()
        self.assertIn("يشاهد", a.lbl_dev.cget("text"))                  # a viewer without control is no longer invisible
        self.assertIn("يشاهد الشاشة", a.ov_lbl.cget("text"))
        a.watchdog()
        self.assertTrue(a.had_ctrl)
        a.hub.remove(c["id"])
        a.hub.remove(v["id"])
        a.update_connections()
        a.no_ctrl_since = time.time() - 30
        a.watchdog()
        self.assertTrue(stubs.calls.get("locked"))
        a.cfg.set("autolock", False)


if __name__ == "__main__":
    unittest.main()
