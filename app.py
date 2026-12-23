#!/usr/bin/env python3
"""BridgeOne - desktop program: window + tray icon + connection badge + pairing approval + privacy mode."""
import ctypes
import importlib.util
import os
import platform
from pathlib import Path
import queue
import shutil
import sys
import time
import tkinter as tk
import webbrowser
from concurrent.futures import Future
from tkinter import filedialog, messagebox, simpledialog

if sys.platform not in ("win32", "darwin"):
    sys.exit("This program runs on Windows or macOS only.")

import assets
import auth as authmod
import automation
import inputctl          # noqa: F401  (sets DPI awareness before any window exists)
import logs
import netinfo
import privacy
import server
import subprocess
import engine
import sysctl
import updater
import threading
from config import VERSION, Config, app_dir

IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform == "win32"
OS_NAME = "macOS" if IS_MAC else "Windows"
DEVICE_NOUN = "الماك" if IS_MAC else "الكمبيوتر"
# BridgeOne Midnight Fluent palette (PC & Web) / Deep Glass palette (macOS)
BG, PANEL, PANEL2 = ("#0a1020", "#121c33", "#1a2847")
EDGE = "#26395e"
HOVER_BG = "#22345a"
ACC, TXT, MUT, RED, GREEN, AMBER = "#38bdf8", "#f1f5f9", "#94a3b8", "#ef4444", "#22c55e", "#f59e0b"
FONT = ("Segoe UI", 10)


def _open_path(path):
    """Cross-platform file/folder opener (Windows Explorer / macOS Finder)."""
    if sys.platform == "win32":
        os.startfile(str(path))
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def single_instance():
    if sys.platform == "win32":
        h = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\PCRemoteSingleton")
        if ctypes.windll.kernel32.GetLastError() == 183:      # ERROR_ALREADY_EXISTS
            return None
        return h
    try:
        import fcntl
        fp = open(os.path.join(os.path.expanduser("~"), ".pcremote.lock"), "w")
        fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fp
    except Exception:
        return None


class App:
    TABS = (("conn", "الاتصال"), ("viewer", "تحكم بجهاز"), ("dev", "الأجهزة"), ("sec", "الأمان"), ("more", "المزيد")) if IS_MAC else (("conn", "الاتصال"), ("viewer", "تحكم بجهاز"), ("dev", "الأجهزة"), ("sec", "الأمان"), ("priv", "الخصوصية"), ("more", "المزيد"))

    def __init__(self, hidden):
        logs.setup()
        self.cfg = Config()
        self.hub = server.Hub(self.cfg)
        self.q = queue.Queue()
        self.hub.on_change = lambda: self.q.put(("conns", None))
        self.hub.on_pair = lambda rid: self.q.put(("pair", rid))
        self.hub.on_privacy = lambda on: self.call_ui(self.apply_privacy, on)
        self.server = server.Server(self.cfg, self.hub, on_error=lambda m: self.q.put(("error", m)))
        self.blocker = privacy.InputBlocker(on_panic=lambda: self.q.put(("privacy_off", None)))
        self.privacy_on = False
        self.black = None
        self.known, self.gone = {}, {}
        self.had_ctrl, self.no_ctrl_since = False, None
        self.dev_ids = []
        self.qr_img = None
        self.tray = None

        self.root = tk.Tk()
        self.root.title(f"BridgeOne {VERSION}")
        if IS_WIN and self.cfg.get("glass_ui", False):
            try:
                self.root.attributes("-alpha", 0.94)
            except Exception:
                pass
        self.root.configure(bg=BG)
        self.root.geometry("480x800")
        self.root.minsize(460, 680)
        try:
            if IS_WIN:
                for _cand in (resource("icon.ico"), Path(__file__).parent / "icon.ico"):
                    if _cand.exists():
                        self.root.iconbitmap(default=str(_cand))
                        break
        except Exception:
            pass
        try:
            from PIL import ImageTk
            self._ico = ImageTk.PhotoImage(assets.make_icon(64))
            self.root.iconphoto(True, self._ico)
        except Exception:
            pass
        self.root.protocol("WM_DELETE_WINDOW", self.hide)

        self.build_ui()
        self.build_overlay()
        self.build_tray()
        self.refresh_link()
        self.refresh_state()
        self.refresh_devices()
        self.server.start()
        logs.info("BridgeOne %s started on port %s", VERSION, self.cfg["port"])
        self.root.after(250, self.poll)
        self.root.after(3000, self.keep_overlay_on_top)
        self.root.after(2000, self.watchdog)
        self.root.after(1800, self._check_update_async)
        if hidden or self.cfg["start_hidden"]:
            self.root.withdraw()

    # ------------------------------------------------- thread bridge ----
    def call_ui(self, fn, *args, timeout=8):
        """Run fn on the GUI thread and wait for its result (used by the server thread)."""
        fut = Future()
        self.q.put(("call", (fn, args, fut)))
        return fut.result(timeout)

    # ------------------------------------------------------------ UI ----
    def card(self, parent, title):
        f = tk.Frame(parent, bg=PANEL, padx=14, pady=10, highlightthickness=1, highlightbackground=EDGE)
        f.pack(fill="x", padx=14, pady=(0, 10))
        if title:
            tk.Label(f, text=title, bg=PANEL, fg=MUT, font=("Segoe UI", 9), anchor="e").pack(fill="x")
        return f

    def button(self, parent, text, cmd, accent=False, danger=False):
        bg = ACC if accent else ("#4a2326" if danger else PANEL2)
        fg = "#07201d" if accent else (RED if danger else TXT)
        if IS_MAC:
            bd_col = "#7ae5d9" if accent else ("#7a3136" if danger else EDGE)
            hov_bg = "#70ded1" if accent else ("#5c2c30" if danger else HOVER_BG)
            lbl = tk.Label(parent, text=text, bg=bg, fg=fg,
                           font=("SF Pro Text", 11, "bold" if accent else "normal"),
                           padx=12, pady=7, cursor="pointinghand",
                           highlightthickness=1, highlightbackground=bd_col,
                           disabledforeground=MUT)
            lbl._enabled = True
            _orig_cfg = lbl.configure

            def _cfg(cnf=None, **kw):
                st = kw.get("state")
                if cnf and isinstance(cnf, dict) and "state" in cnf:
                    st = cnf["state"]
                if st is not None:
                    en = (str(st) != "disabled")
                    lbl._enabled = en
                    kw.setdefault("cursor", "pointinghand" if en else "arrow")
                    kw.setdefault("bg", bg)
                    kw.setdefault("highlightbackground", bd_col if en else EDGE)
                return _orig_cfg(cnf, **kw) if cnf is not None else _orig_cfg(**kw)

            lbl.config = _cfg
            lbl.configure = _cfg
            lbl.bind("<Button-1>", lambda _e: cmd() if lbl._enabled else None)
            lbl.bind("<Enter>", lambda _e: _orig_cfg(bg=hov_bg) if lbl._enabled else None)
            lbl.bind("<Leave>", lambda _e: _orig_cfg(bg=bg))
            return lbl
        return tk.Button(parent, text=text, command=cmd, bg=bg, fg=fg, activebackground=bg, activeforeground=fg,
                         relief="flat", bd=0, font=FONT, padx=10, pady=7, cursor="hand2")

    def check(self, parent, text, var, cmd):
        c = tk.Checkbutton(parent, text=text, variable=var, command=cmd, bg=PANEL, fg=TXT, selectcolor=PANEL2,
                           activebackground=PANEL, activeforeground=TXT, font=FONT, anchor="e", justify="right",
                           wraplength=400)
        c.pack(fill="x")
        return c

    def note(self, parent, text, fg=MUT):
        lbl = tk.Label(parent, text=text, bg=PANEL, fg=fg, font=("Segoe UI", 8), anchor="e", justify="right",
                       wraplength=410)
        lbl.pack(fill="x", pady=(4, 0))
        return lbl

    def spin(self, parent, label, key, lo, hi, step=1):
        row = tk.Frame(parent, bg=PANEL)
        row.pack(fill="x", pady=3)
        sb = tk.Spinbox(row, from_=lo, to=hi, increment=step, width=6, bg=PANEL2, fg=TXT, relief="flat",
                        buttonbackground=PANEL2, justify="center")
        sb.delete(0, "end")
        sb.insert(0, str(self.cfg[key]))
        sb.pack(side="left")

        def commit(_e=None):
            try:
                self.cfg.set(key, min(max(int(sb.get()), lo), hi))
            except ValueError:
                pass
        sb.config(command=commit)
        sb.bind("<FocusOut>", commit)
        sb.bind("<Return>", commit)
        tk.Label(row, text=label, bg=PANEL, fg=TXT, font=FONT, anchor="e").pack(side="right")
        return sb

    def build_ui(self):
        head = tk.Frame(self.root, bg=BG)
        head.pack(fill="x", padx=14, pady=(12, 6))
        self.lbl_state = tk.Label(head, text="", bg=BG, fg=GREEN, font=("Segoe UI", 10, "bold"))
        self.lbl_state.pack(side="left")
        tk.Label(head, text="BridgeOne", bg=BG, fg=TXT, font=("Segoe UI", 16, "bold")).pack(side="right")

        self.tabbar = tk.Frame(self.root, bg=BG)
        self.tabbar.pack(fill="x", padx=14, pady=(0, 8))
        self.tab_btns, self.pages = {}, {}
        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True)
        for key, title in reversed(self.TABS):
            if IS_MAC:
                b = tk.Label(self.tabbar, text=title, bg=PANEL2, fg=MUT,
                             font=("SF Pro Text", 11, "bold"), padx=11, pady=6,
                             cursor="pointinghand", highlightthickness=1, highlightbackground=EDGE)
                b.bind("<Button-1>", lambda _e, k=key: self.show_tab(k))
            else:
                b = tk.Button(self.tabbar, text=title, command=lambda k=key: self.show_tab(k), bg=PANEL2, fg=MUT,
                              relief="flat", bd=0, font=FONT, padx=10, pady=6, cursor="hand2")
            b.pack(side="right", padx=(5, 0))
            self.tab_btns[key] = b
            self.pages[key] = tk.Frame(body, bg=BG)
        self.build_conn(self.pages["conn"])
        self.build_viewer(self.pages["viewer"])
        self.build_dev(self.pages["dev"])
        self.build_sec(self.pages["sec"])
        if "priv" in self.pages:
            self.build_priv(self.pages["priv"])
        self.build_more(self.pages["more"])
        self.show_tab("conn")

    def show_tab(self, key):
        for k, p in self.pages.items():
            p.pack_forget()
            if IS_MAC:
                self.tab_btns[k].config(bg=PANEL2, fg=MUT, highlightbackground=EDGE)
            else:
                self.tab_btns[k].config(bg=PANEL2, fg=MUT)
        self.pages[key].pack(fill="both", expand=True)
        if IS_MAC:
            self.tab_btns[key].config(bg=ACC, fg="#07201d", highlightbackground="#7ae5d9")
        else:
            self.tab_btns[key].config(bg=ACC, fg="#07201d")
        if key == "dev":
            self.refresh_devices()

    # ---- tab: connection
    def build_conn(self, page):
        if not netinfo.is_installed():
            tc = self.card(page, "Tailscale غير مثبّت (مطلوب للاتصال الآمن)")
            self.lbl_ts = self.note(
                tc,
                "Tailscale هو البرنامج اللي يوصّل جوالك والماك بكمبيوترك بشكل خاص ومشفّر من أي مكان بدون فتح منافذ في الراوتر.",
                AMBER,
            )
            self.btn_ts = self.button(tc, "تثبيت Tailscale تلقائياً الآن", self.install_tailscale_ui, accent=True)
            self.btn_ts.pack(fill="x", pady=(6, 0))
            self.root.after(800, self._prompt_tailscale_once)

        c = self.card(page, "رابط الاقتران (افتحه من الجوال أو امسح الباركود)")
        self.lbl_net = tk.Label(c, text="", bg=PANEL, fg=MUT, font=("Segoe UI", 9), anchor="e", justify="right",
                                wraplength=410)
        self.lbl_net.pack(fill="x", pady=(2, 6))
        self.url_var = tk.StringVar()
        tk.Entry(c, textvariable=self.url_var, state="readonly", readonlybackground=PANEL2, fg=TXT,
                 relief="flat", justify="left", font=("Consolas", 9)).pack(fill="x", ipady=6)
        row = tk.Frame(c, bg=PANEL)
        row.pack(fill="x", pady=(8, 0))
        self.button(row, "نسخ الرابط", self.copy_url, accent=True).pack(side="right")
        self.button(row, "فتح في المتصفح", lambda: webbrowser.open(self.url_var.get())).pack(side="right", padx=8)
        self.qr_label = tk.Label(c, bg=PANEL)
        self.qr_label.pack(pady=(10, 0))
        pk_row = tk.Frame(c, bg=PANEL)
        pk_row.pack(fill="x", pady=(6, 2))
        tk.Label(pk_row, text="رمز الاقتران", bg=PANEL, fg=MUT, font=("Segoe UI", 9), anchor="e").pack(side="right", padx=(6, 0))
        self.lbl_pairkey = tk.Label(pk_row, text="", bg=PANEL, fg=ACC, font=("Menlo" if IS_MAC else "Consolas", 14, "bold"), anchor="e")
        self.lbl_pairkey.pack(side="right", padx=(4, 0))
        self.button(pk_row, "نسخ الرمز", self.copy_pair_key).pack(side="left", padx=(0, 6))
        self.note(c, f"الرابط لا يعطي تحكماً بحد ذاته: أي جهاز جديد يظهر لك طلب موافقة هنا على {DEVICE_NOUN}.")

        c = self.card(page, "المتصلون الآن")
        self.lbl_dev = tk.Label(c, text="لا أحد", bg=PANEL, fg=TXT, font=FONT, anchor="e", justify="right")
        self.lbl_dev.pack(fill="x", pady=4)
        self.btn_toggle = self.button(c, "", self.toggle_enabled)
        self.btn_toggle.pack(fill="x", pady=(4, 0))
        self.lbl_mac = tk.Label(page, text="", bg=BG, fg=MUT, font=("Segoe UI", 8), anchor="e")
        self.lbl_mac.pack(fill="x", padx=16)

    # ---- tab: viewer (control another PC from this app in a frameless window)
    def build_viewer(self, page):
        c = self.card(page, "الاتصال بجهاز آخر (Viewer)")
        self.note(c, "أدخل رابط الاقتران أو عنوان Tailscale لجهاز كمبيوتر آخر (مثال: 100.84.12.5)، وسيفتح في نافذة مستقلة بدون أشرطة متصفح.")
        row_n = tk.Frame(c, bg=PANEL)
        row_n.pack(fill="x", pady=(6, 4))
        self.peer_name_var = tk.StringVar()
        tk.Entry(row_n, textvariable=self.peer_name_var, bg=PANEL2, fg=TXT, relief="flat", justify="right",
                 insertbackground=TXT).pack(side="right", padx=(8, 0), fill="x", expand=True, ipady=5)
        tk.Label(row_n, text="اسم الجهاز (اختياري):", bg=PANEL, fg=MUT, font=FONT).pack(side="right")

        row_u = tk.Frame(c, bg=PANEL)
        row_u.pack(fill="x", pady=(4, 8))
        self.peer_url_var = tk.StringVar()
        tk.Entry(row_u, textvariable=self.peer_url_var, bg=PANEL2, fg=TXT, relief="flat", justify="left",
                 insertbackground=TXT, font=("Consolas", 9)).pack(side="right", padx=(8, 0), fill="x", expand=True, ipady=5)
        tk.Label(row_u, text="الرابط / IP:", bg=PANEL, fg=MUT, font=FONT).pack(side="right")

        row_b = tk.Frame(c, bg=PANEL)
        row_b.pack(fill="x")
        self.button(row_b, "اتصال الآن (نافذة مستقلة)", self.connect_peer, accent=True).pack(side="right")
        self.button(row_b, "حفظ في القائمة", self.save_peer).pack(side="right", padx=8)

        c2 = self.card(page, "الأجهزة المحفوظة")
        self.peer_list = tk.Listbox(c2, height=6, bg=PANEL2, fg=TXT, selectbackground=ACC, selectforeground=BG,
                                    relief="flat", font=FONT, activestyle="none", justify="right", exportselection=False)
        self.peer_list.pack(fill="x", pady=(0, 8))
        self.peer_list.bind("<Double-Button-1>", lambda e: self.open_selected_peer())
        row_p = tk.Frame(c2, bg=PANEL)
        row_p.pack(fill="x")
        self.button(row_p, "دخول", self.open_selected_peer, accent=True).pack(side="right")
        self.button(row_p, "حذف", self.delete_selected_peer, danger=True).pack(side="right", padx=8)
        self.refresh_peers()

    # ---- tab: paired devices
    def build_dev(self, page):
        c = self.card(page, "الأجهزة المقترنة (كل جهاز له مفتاح خاص يمكن إلغاؤه)")
        self.dev_list = tk.Listbox(c, height=9, bg=PANEL2, fg=TXT, selectbackground=ACC, selectforeground="#07201d",
                                   relief="flat", font=FONT, activestyle="none", justify="right", exportselection=False)
        self.dev_list.pack(fill="x", pady=(6, 8))
        row = tk.Frame(c, bg=PANEL)
        row.pack(fill="x")
        self.button(row, "إلغاء الجهاز", self.revoke_selected, danger=True).pack(side="right")
        self.button(row, "تغيير الاسم", self.rename_selected).pack(side="right", padx=8)
        row = tk.Frame(c, bg=PANEL)
        row.pack(fill="x", pady=(8, 0))
        tk.Label(row, text="الصلاحية:", bg=PANEL, fg=MUT, font=FONT).pack(side="right")
        for role in authmod.ROLES:
            self.button(row, authmod.ROLE_NAMES[role], lambda r=role: self.set_role(r)).pack(side="right", padx=4)
        self.note(c, "كامل: كل شيء.  محدود: تحكم وصوت وتصفّح الملفات بدون إطفاء ولا حافظة ولا حذف.  "
                     "مشاهدة فقط: عرض الشاشة والصوت.")

    # ---- tab: security
    def build_sec(self, page):
        c = self.card(page, "الشبكة")
        self.v_lan = tk.BooleanVar(value=self.cfg["allow_lan"])
        self.check(c, "السماح بشبكة الواي فاي المنزلية (غير مشفّرة؛ الأفضل Tailscale + HTTPS)", self.v_lan, self.on_lan)
        row = tk.Frame(c, bg=PANEL)
        row.pack(fill="x", pady=(6, 0))
        self.btn_https = self.button(row, "", self.toggle_https)
        self.btn_https.pack(side="right")
        self.lbl_https = tk.Label(row, text="", bg=PANEL, fg=MUT, font=("Segoe UI", 8), anchor="e", wraplength=290,
                                  justify="right")
        self.lbl_https.pack(side="right", padx=8, fill="x", expand=True)
        if IS_WIN:
            row = tk.Frame(c, bg=PANEL)
            row.pack(fill="x", pady=(8, 0))
            self.button(row, "إضافة قاعدة جدار الحماية", self.fw_add).pack(side="right")
            self.button(row, "حذفها", self.fw_remove).pack(side="right", padx=8)
        _hosts = ", ".join(netinfo.bind_hosts(self.cfg.get("allow_lan", False)))
        _mode = "كل الشبكات (LAN)" if self.cfg.get("allow_lan", False) else "Tailscale / محلي فقط"
        self.lbl_bind = self.note(c, f"عنوان الربط الحالي: {_mode} ({_hosts})", GREEN if not self.cfg.get("allow_lan", False) else AMBER)
        if IS_WIN:
            self.note(c, "القاعدة تقصر المنفذ على شبكة Tailscale. احذف قواعد python/PCRemote التي أنشأها ويندوز تلقائياً "
                         "حتى تصبح القاعدة هي الفعّالة.")

        c = self.card(page, "الجلسات")
        self.v_rot = tk.BooleanVar(value=self.cfg["rotate_pair_key"])
        self.check(c, "رمز اقتران جديد بعد كل اقتران ناجح (موصى به)", self.v_rot,
                   lambda: self.cfg.set("rotate_pair_key", self.v_rot.get()))
        self.spin(c, "ينتهي الجهاز غير المستخدم بعد (أيام، 0 = أبداً)", "expire_days", 0, 3650)
        self.spin(c, "مهلة خمول الجلسة قبل طلب PIN (دقائق، 0 = أبداً)", "idle_minutes", 0, 1440, 5)
        self.v_lock = tk.BooleanVar(value=self.cfg["autolock"])
        self.check(c, f"قفل {DEVICE_NOUN} تلقائياً عند انقطاع آخر جهاز يتحكم", self.v_lock,
                   lambda: self.cfg.set("autolock", self.v_lock.get()))
        self.spin(c, "مهلة القفل (ثواني)", "autolock_secs", 10, 3600, 10)
        row = tk.Frame(c, bg=PANEL)
        row.pack(fill="x", pady=(8, 0))
        self.button(row, "رمز اقتران جديد الآن", self.new_pair_key).pack(side="right")
        self.button(row, "إلغاء كل الأجهزة", self.revoke_all, danger=True).pack(side="right", padx=8)

        c = self.card(page, "PIN للعمليات الخطرة (إطفاء، إنهاء برامج، حذف ملفات)")
        row = tk.Frame(c, bg=PANEL)
        row.pack(fill="x")
        self.button(row, "تعيين / تغيير PIN", self.set_pin, accent=True).pack(side="right")
        self.button(row, "إزالة", self.clear_pin).pack(side="right", padx=8)
        self.lbl_pin = tk.Label(row, text="", bg=PANEL, fg=MUT, font=FONT)
        self.lbl_pin.pack(side="left")

        c = self.card(page, "السجل")
        row = tk.Frame(c, bg=PANEL)
        row.pack(fill="x")
        self.button(row, "سجل الأحداث الأمنية", lambda: self.open_log("audit.log")).pack(side="right")
        self.button(row, "سجل الأخطاء", lambda: self.open_log("pcremote.log")).pack(side="right", padx=8)
        self.refresh_security()

    # ---- tab: privacy
    def build_priv(self, page):
        c = self.card(page, "وضع الخصوصية")
        self.v_pf = tk.BooleanVar(value=self.cfg["privacy_feature"])
        self.check(c, "تفعيل ميزة وضع الخصوصية (يظهر زر لها في الجوال)", self.v_pf, self.on_priv_feature)
        self.note(c, "عند تشغيله من الجوال: شاشة الكمبيوتر تصير سوداء وماوس/كيبورد الكمبيوتر لا يستجيبان، "
                     "وأنت من الجوال ترى الشاشة وتتحكم عادي.")
        self.v_pb = tk.BooleanVar(value=self.cfg["privacy_black"])
        self.v_pi = tk.BooleanVar(value=self.cfg["privacy_block_input"])
        self.v_po = tk.BooleanVar(value=self.cfg["privacy_off_on_disconnect"])
        self.check(c, "شاشة سوداء على الكمبيوتر", self.v_pb, lambda: self.cfg.set("privacy_black", self.v_pb.get()))
        self.check(c, "تعطيل ماوس وكيبورد الكمبيوتر مؤقتاً", self.v_pi,
                   lambda: self.cfg.set("privacy_block_input", self.v_pi.get()))
        self.check(c, "إيقاف الوضع تلقائياً بعد 10 ثواني من انقطاع الجوال (موصى به)", self.v_po,
                   lambda: self.cfg.set("privacy_off_on_disconnect", self.v_po.get()))
        row = tk.Frame(c, bg=PANEL)
        row.pack(fill="x", pady=(8, 0))
        self.button(row, "تجربة 6 ثواني", self.test_privacy).pack(side="right")
        self.button(row, "إيقاف الوضع الآن", lambda: self.apply_privacy(False), danger=True).pack(side="right", padx=8)
        self.lbl_priv = tk.Label(row, text="", bg=PANEL, fg=MUT, font=FONT)
        self.lbl_priv.pack(side="left")
        self.note(c, f"خروج طارئ من الكمبيوتر نفسه: {privacy.HOTKEY_TEXT} (و Ctrl+Alt+Del يعمل دائماً).\n"
                     "الشاشة السوداء تتطلب Windows 10 (2004) أو أحدث حتى تبقى مخفية عن بث الجوال. "
                     "الألعاب بوضع ملء الشاشة الحصري قد تظهر فوق الشاشة السوداء.", AMBER)

    # ---- tab: more
    def build_more(self, page):
        c = self.card(page, "التشغيل")
        self.v_auto = tk.BooleanVar(value=self.cfg["autostart"])
        self.v_hid = tk.BooleanVar(value=self.cfg["start_hidden"])
        self.check(c, f"تشغيل البرنامج مع بدء {OS_NAME}", self.v_auto, self.on_auto)
        self.check(c, "البدء مصغّراً في شريط القوائم" if IS_MAC else "البدء مصغّراً بجانب الساعة", self.v_hid, lambda: self.cfg.set("start_hidden", self.v_hid.get()))
        self.v_autoupd = tk.BooleanVar(value=self.cfg.get("auto_update", False))
        self.check(c, "فحص وتنبيه التحديثات تلقائياً عند التشغيل", self.v_autoupd, lambda: self.cfg.set("auto_update", self.v_autoupd.get()))
        if IS_WIN:
            self.v_glass = tk.BooleanVar(value=self.cfg.get("glass_ui", False))
            def _toggle_glass():
                on = self.v_glass.get()
                self.cfg.set("glass_ui", on)
                try:
                    self.root.attributes("-alpha", 0.94 if on else 1.0)
                except Exception:
                    pass
            self.check(c, "تفعيل الشفافية الزجاجية للنافذة (PC فقط)", self.v_glass, _toggle_glass)
        if IS_WIN:
            row = tk.Frame(c, bg=PANEL)
            row.pack(fill="x", pady=(6, 0))
            self.button(row, "تشغيل كمسؤول مع ويندوز", lambda: self.elevated(True)).pack(side="right")
            self.button(row, "إلغاؤه", lambda: self.elevated(False)).pack(side="right", padx=8)
            self.note(c, "يسمح بالتحكم بنوافذ المسؤول (مثل مدير المهام). يطلب موافقة UAC مرة واحدة.")

        c = self.card(page, "الملفات والاختصارات")
        row = tk.Frame(c, bg=PANEL)
        row.pack(fill="x")
        self.button(row, "فتح مجلد المشاركة", lambda: _open_path(self.cfg["share_dir"])).pack(side="right")
        self.button(row, "تغيير المجلد", self.pick_share).pack(side="right", padx=8)
        self.lbl_share = tk.Label(c, text="", bg=PANEL, fg=MUT, font=("Segoe UI", 8), anchor="e", wraplength=410)
        self.lbl_share.pack(fill="x", pady=(6, 6))
        self.spin(c, "أقصى حجم رفع/ضغط (MB)", "max_upload_mb", 10, 102400, 100)
        self.button(c, "تعديل الاختصارات والمشاهد", self.edit_automation).pack(fill="x", pady=(6, 0))
        self.note(c, "الاختصارات (برنامج/رابط) والمشاهد (سلسلة خطوات) تُعرَّف هنا فقط؛ الجوال يشغّلها بالاسم ولا يستطيع تعديلها.")

        c = self.card(page, "متقدم")
        row = tk.Frame(c, bg=PANEL)
        row.pack(fill="x")
        self.port_var = tk.StringVar(value=str(self.cfg["port"]))
        self.button(row, "حفظ المنفذ", self.save_port).pack(side="right")
        tk.Entry(row, textvariable=self.port_var, width=7, bg=PANEL2, fg=TXT, relief="flat", justify="center",
                 insertbackground=TXT).pack(side="right", padx=8, ipady=5)
        tk.Label(row, text="المنفذ:", bg=PANEL, fg=TXT, font=FONT).pack(side="right")
        self.button(c, "نسخ معلومات التشخيص", self.copy_diag).pack(fill="x", pady=(8, 0))
        self.note(c, f"BridgeOne {VERSION}")

        c = self.card(page, "محرك البث (FFmpeg / Apple VideoToolbox)" if IS_MAC else "محرك البث وكرت الشاشة (FFmpeg / GPU)")
        self.lbl_engine = self.note(c, "جاري فحص محرك الفيديو وكرت الشاشة...", MUT)
        row_e = tk.Frame(c, bg=PANEL)
        row_e.pack(fill="x", pady=(6, 0))
        self.btn_ff = self.button(row_e, "فحص المحرك", self.refresh_engine_ui)
        self.btn_ff.pack(side="right")
        self.btn_ff_inst = self.button(row_e, "تثبيت FFmpeg تلقائياً", self.install_ffmpeg_ui, accent=True)
        self.btn_ff_inst.pack(side="right", padx=8)
        if IS_MAC:
            self.lbl_bh = self.note(c, "جاري فحص تعريف صوت الماك (BlackHole)...", MUT)
            row_bh = tk.Frame(c, bg=PANEL)
            row_bh.pack(fill="x", pady=(6, 0))
            self.btn_bh = self.button(row_bh, "تثبيت BlackHole للصوت تلقائياً", self.install_blackhole_ui)
            self.btn_bh.pack(side="right")
            self.button(row_bh, "فتح Audio MIDI Setup", self.open_audio_midi).pack(side="right", padx=(0, 8))
            self.root.after(900, self.refresh_blackhole_ui)
        self.root.after(600, self.refresh_engine_ui)

        c = self.card(page, "التحديثات التلقائية (GitHub)")
        row = tk.Frame(c, bg=PANEL)
        row.pack(fill="x")
        self.gh_var = tk.StringVar(value=self.cfg.get("github_repo", ""))
        self.button(row, "حفظ", self.save_github).pack(side="right")
        tk.Entry(row, textvariable=self.gh_var, bg=PANEL2, fg=TXT, relief="flat", justify="left",
                 insertbackground=TXT).pack(side="right", padx=8, fill="x", expand=True, ipady=5)
        tk.Label(row, text="مستودع GitHub:", bg=PANEL, fg=TXT, font=FONT).pack(side="right")
        row2 = tk.Frame(c, bg=PANEL)
        row2.pack(fill="x", pady=(8, 0))
        self.button(row2, "فحص التحديث الآن", self.check_update_ui, accent=True).pack(side="right")
        self.button(row2, "ما الجديد (سجل التغييرات)", self.show_changelog_ui).pack(side="right", padx=(0, 8))
        self.lbl_upd = tk.Label(row2, text="مثال: yungtozo/pc-remote", bg=PANEL, fg=MUT, font=("Segoe UI", 8), anchor="e")
        self.lbl_upd.pack(side="right", padx=8, fill="x", expand=True)

        c = self.card(page, "الخصوصية والتواصل")
        row3 = tk.Frame(c, bg=PANEL)
        row3.pack(fill="x")
        self.button(row3, "سياسة الخصوصية", lambda: webbrowser.open(f"http://127.0.0.1:{self.cfg['port']}/privacy")).pack(side="right")
        self.button(row3, "الإبلاغ عن ثغرة", lambda: webbrowser.open("mailto:yungtozo2@gmail.com")).pack(side="right", padx=8)
        row4 = tk.Frame(c, bg=PANEL)
        row4.pack(fill="x", pady=(6, 0))
        self.button(row4, "Instagram: @yungtozo", lambda: webbrowser.open("https://instagram.com/yungtozo")).pack(side="right")
        self.button(row4, "X: @povoflive", lambda: webbrowser.open("https://x.com/povoflive")).pack(side="right", padx=8)
        self.note(c, "البريد: yungtozo2@gmail.com — البرنامج محلي ومباشر عبر Tailscale ولا يرسل بيانات لأي خادم خارجي.")
        self.lbl_mac_more = None
        self.button(page, "خروج من البرنامج", self.quit).pack(pady=8)

    def _prompt_tailscale_once(self):
        if getattr(self, "_ts_prompted", False) or netinfo.is_installed():
            return
        self._ts_prompted = True
        ok = messagebox.askyesno(
            "Tailscale غير مثبّت",
            "برنامج Tailscale غير موجود على جهازك.\n\n"
            "ليش تحتاجه؟ هو اللي يوصّل جوالك والماك بكمبيوترك بشكل خاص ومشفّر من أي مكان.\n\n"
            "تبغى أحمّله وأثبّته لك تلقائياً الآن؟",
        )
        if ok:
            self.install_tailscale_ui()

    def install_tailscale_ui(self):
        if hasattr(self, "btn_ts"):
            self.btn_ts.config(state="disabled", text="جاري التحميل والتثبيت...")
        if hasattr(self, "lbl_ts"):
            self.lbl_ts.config(text="جاري تثبيت Tailscale عبر Homebrew..." if IS_MAC else "جاري تثبيت Tailscale عبر winget (قد يظهر لك طلب موافقة ويندوز UAC)...", fg=MUT)
        def worker():
            ok, msg = netinfo.install_tailscale()
            def done():
                if ok:
                    if hasattr(self, "lbl_ts"):
                        self.lbl_ts.config(text="تم تثبيت Tailscale! افتحه وسجّل دخولك بنفس الحساب على الجوال.", fg=GREEN)
                    if hasattr(self, "btn_ts"):
                        self.btn_ts.config(text="تم التثبيت ✓", state="disabled")
                    messagebox.showinfo("BridgeOne", "تم تثبيت Tailscale بنجاح!\nالآن افتحه وسجّل الدخول بنفس الحساب على الكمبيوتر والجوال.")
                    self.refresh_link()
                else:
                    if hasattr(self, "btn_ts"):
                        self.btn_ts.config(state="normal", text="إعادة المحاولة")
                    if msg == "winget_missing":
                        if hasattr(self, "lbl_ts"):
                            self.lbl_ts.config(text="تعذر التثبيت التلقائي؛ تم فتح صفحة التحميل الرسمية.", fg=AMBER)
                        webbrowser.open("https://tailscale.com/download/windows")
                    else:
                        if hasattr(self, "lbl_ts"):
                            self.lbl_ts.config(text=f"تعذر التثبيت: {msg[:80]}", fg=AMBER)
            self.root.after(0, done)
        threading.Thread(target=worker, daemon=True).start()

    @staticmethod
    def _normalize_peer_url(raw):
        u = (raw or "").strip()
        if not u:
            return ""
        if not u.lower().startswith(("http://", "https://")):
            if ":" not in u.split("/")[0]:
                u = f"http://{u}:8765"
            else:
                u = f"http://{u}"
        return u

    def _launch_viewer_window(self, url):
        browser = engine.find_app_browser()
        if browser:
            try:
                subprocess.Popen([browser, f"--app={url}", "--new-window"])
                return
            except Exception as e:
                logs.error("app-mode browser launch failed: %s", e)
        webbrowser.open(url)

    def refresh_peers(self):
        peers = self.cfg.get("saved_peers") or []
        self.peer_list.delete(0, "end")
        for p in peers:
            name = p.get("name") or p.get("url")
            self.peer_list.insert("end", f"{name}  —  {p.get('url', '')}")

    def save_peer(self):
        url = self._normalize_peer_url(self.peer_url_var.get())
        if not url:
            messagebox.showinfo("BridgeOne", "أدخل رابط أو IP الجهاز أولاً.")
            return
        name = self.peer_name_var.get().strip() or url.replace("http://", "").replace("https://", "").split("/")[0]
        peers = list(self.cfg.get("saved_peers") or [])
        peers = [p for p in peers if p.get("url") != url]
        peers.insert(0, {"name": name, "url": url})
        self.cfg.set("saved_peers", peers)
        self.refresh_peers()
        messagebox.showinfo("BridgeOne", f"تم حفظ الجهاز «{name}» في القائمة.")

    def connect_peer(self):
        url = self._normalize_peer_url(self.peer_url_var.get())
        if not url:
            messagebox.showinfo("BridgeOne", "أدخل رابط أو IP الجهاز أولاً.")
            return
        self._launch_viewer_window(url)

    def open_selected_peer(self):
        sel = self.peer_list.curselection()
        peers = self.cfg.get("saved_peers") or []
        if not sel or sel[0] >= len(peers):
            messagebox.showinfo("BridgeOne", "اختر جهازاً من القائمة أولاً.")
            return
        self._launch_viewer_window(peers[sel[0]]["url"])

    def delete_selected_peer(self):
        sel = self.peer_list.curselection()
        peers = list(self.cfg.get("saved_peers") or [])
        if not sel or sel[0] >= len(peers):
            return
        peers.pop(sel[0])
        self.cfg.set("saved_peers", peers)
        self.refresh_peers()

    def open_audio_midi(self):
        try:
            subprocess.Popen(["open", "-a", "Audio MIDI Setup"])
        except Exception as e:
            messagebox.showerror("BridgeOne", f"تعذر فتح Audio MIDI Setup:\n{e}")

    def refresh_blackhole_ui(self):
        if not IS_MAC or not hasattr(self, "lbl_bh"):
            return
        def worker():
            ok = engine.is_blackhole_installed()
            def done():
                if not hasattr(self, "lbl_bh"):
                    return
                if ok:
                    self.lbl_bh.config(text="صوت الماك (BlackHole): جاهز ✓ — اختره في Multi-Output Device", fg=GREEN)
                    if hasattr(self, "btn_bh"):
                        self.btn_bh.config(state="disabled", text="BlackHole مثبّت ✓")
                else:
                    self.lbl_bh.config(text="صوت الماك (BlackHole): غير مثبّت (مطلوب لبث صوت الماك للجوال والبي سي)", fg=AMBER)
                    if hasattr(self, "btn_bh"):
                        self.btn_bh.config(state="normal", text="تثبيت BlackHole للصوت تلقائياً")
            self.root.after(0, done)
        threading.Thread(target=worker, daemon=True).start()

    def install_blackhole_ui(self):
        if not IS_MAC:
            return
        ok_ask = messagebox.askyesno(
            "BridgeOne — تفعيل صوت الماك تلقائياً",
            "عشان يشتغل بث صوت الماك إلى جوالك والبي سي، يحتاج البرنامج يثبّت تعريف الصوت المجاني BlackHole 2ch تلقائياً.\n\n"
            "قد يطلب منك الماك إدخال كلمة المرور مرة واحدة فقط للسماح بإضافة تعريف الصوت للنظام.\n\n"
            "هل تريد بدء التثبيت الآن؟"
        )
        if not ok_ask:
            return
        if hasattr(self, "btn_bh"):
            self.btn_bh.config(state="disabled", text="جاري تثبيت BlackHole...")
        def worker():
            ok, msg = engine.install_blackhole()
            def done():
                if ok:
                    messagebox.showinfo(
                        "BridgeOne",
                        "تم تثبيت BlackHole 2ch بنجاح!\n"
                        "خطوة واحدة أخيرة: افتح تطبيق Audio MIDI Setup وأنشئ Multi-Output Device يجمع سماعتك + BlackHole 2ch."
                    )
                    self.refresh_blackhole_ui()
                else:
                    if hasattr(self, "btn_bh"):
                        self.btn_bh.config(state="normal", text="إعادة المحاولة")
                    if msg == "brew_missing":
                        messagebox.showwarning("BridgeOne", "ثبّت Homebrew أولاً (اضغط «تثبيت FFmpeg تلقائياً» لنسخ أمره).")
                    else:
                        messagebox.showwarning("BridgeOne", f"تعذر التثبيت: {msg[:200]}")
            self.root.after(0, done)
        threading.Thread(target=worker, daemon=True).start()

    def refresh_engine_ui(self):
        def worker():
            info = engine.probe()
            def done():
                if not hasattr(self, "lbl_engine"):
                    return
                if info["ffmpeg"]:
                    col = GREEN if info["gpu"] else AMBER
                    txt = f"جاهز للبث GPU: {info['label']}\nالمحرك الاحتياطي: MJPEG 4:4:4 + 48kHz"
                    self.lbl_engine.config(text=txt, fg=col)
                    if hasattr(self, "btn_ff_inst"):
                        self.btn_ff_inst.config(state="disabled", text="FFmpeg مثبّت ✓")
                else:
                    self.lbl_engine.config(
                        text="FFmpeg غير مثبّت (مطلوب لبث H.264 GPU)\nالمحرك النشط: MJPEG 4:4:4 + 48kHz",
                        fg=AMBER,
                    )
                    if hasattr(self, "btn_ff_inst"):
                        self.btn_ff_inst.config(state="normal", text="تثبيت FFmpeg تلقائياً")
            self.root.after(0, done)
        threading.Thread(target=worker, daemon=True).start()

    def install_ffmpeg_ui(self):
        if hasattr(self, "btn_ff_inst"):
            self.btn_ff_inst.config(state="disabled", text="جاري تثبيت FFmpeg...")
        def worker():
            ok, msg = engine.install_ffmpeg()
            def done():
                if ok:
                    messagebox.showinfo("BridgeOne", "تم تثبيت FFmpeg بنجاح! جاهز لمرحلة محرك H.264 / WebRTC.")
                    self.refresh_engine_ui()
                else:
                    if hasattr(self, "btn_ff_inst"):
                        self.btn_ff_inst.config(state="normal", text="إعادة المحاولة")
                    if msg == "winget_missing":
                        webbrowser.open("https://www.gyan.dev/ffmpeg/builds/")
                    elif msg == "brew_missing":
                        brew_cmd = '/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"'
                        if messagebox.askyesno(
                            "BridgeOne — Homebrew غير مثبّت",
                            "تثبيت FFmpeg تلقائياً على الماك يحتاج أداة Homebrew.\n\n"
                            "هل تريد نسخ أمر تثبيت Homebrew لتشغّله في Terminal؟\n"
                            "بعدها اضغط «تثبيت FFmpeg تلقائياً» مرة أخرى."
                        ):
                            self.root.clipboard_clear()
                            self.root.clipboard_append(brew_cmd)
                            messagebox.showinfo("BridgeOne", "تم نسخ الأمر! الصقه في تطبيق Terminal واضغط Enter.")
                    else:
                        messagebox.showwarning("BridgeOne", f"تعذر التثبيت: {msg[:180]}")
            self.root.after(0, done)
        threading.Thread(target=worker, daemon=True).start()

    def save_github(self):
        repo = self.gh_var.get().strip().strip("/")
        self.cfg.set("github_repo", repo)
        self.lbl_upd.config(text=f"تم الحفظ: {repo}" if repo else "تم تعطيل الفحص التلقائي", fg=GREEN if repo else MUT)


    def show_update_dialog(self, latest, notes, url):
        d = tk.Toplevel(self.root)
        d.title(f"تحديث جديد متوفر — v{latest}")
        d.configure(bg=BG)
        d.geometry("480x420")
        d.minsize(380, 300)
        d.grab_set()
        tk.Label(d, text=f"إصدار جديد متوفر: BridgeOne v{latest}", bg=BG, fg=GREEN,
                 font=("Segoe UI", 13, "bold"), anchor="e").pack(fill="x", padx=16, pady=(16, 4))
        tk.Label(d, text=f"نسختك الحالية: v{VERSION}", bg=BG, fg=MUT,
                 font=("Segoe UI", 9), anchor="e").pack(fill="x", padx=16, pady=(0, 10))
        txt = tk.Text(d, bg=PANEL, fg=TXT, relief="flat", wrap="word", font=("Segoe UI", 10),
                        padx=12, pady=10, highlightthickness=1, highlightbackground="#232a37")
        txt.pack(fill="both", expand=True, padx=16, pady=(0, 12))
        body = (notes or "").strip() or "تحسينات عامة وإصلاحات في الأداء والاستقرار."
        txt.insert("1.0", body)
        txt.config(state="disabled")
        btns = tk.Frame(d, bg=BG)
        btns.pack(fill="x", padx=16, pady=(0, 14))
        if url:
            self.button(btns, "تحميل التحديث الآن", lambda: (webbrowser.open(url), d.destroy()), accent=True).pack(side="right")
        self.button(btns, "لاحقاً", d.destroy).pack(side="right", padx=(0, 8))

    def show_changelog_ui(self):
        import json as _json
        base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
        p_cl = base / "CHANGELOG.json"
        if not p_cl.exists():
            p_cl = Path(__file__).resolve().parent / "CHANGELOG.json"
        if not p_cl.exists():
            messagebox.showinfo("سجل التغييرات", f"BridgeOne v{VERSION}\nملف سجل التغييرات غير متوفر.")
            return
        try:
            data = _json.loads(p_cl.read_text(encoding="utf-8"))
        except Exception as e:
            messagebox.showerror("سجل التغييرات", f"تعذر قراءة سجل التغييرات: {e}")
            return
        d = tk.Toplevel(self.root)
        d.title(f"ما الجديد — BridgeOne v{VERSION}")
        d.configure(bg=BG)
        d.geometry("540x520")
        d.minsize(420, 360)
        tk.Label(d, text=f"سجل التغييرات — BridgeOne v{VERSION}", bg=BG, fg=ACC,
                 font=("Segoe UI", 13, "bold"), anchor="e").pack(fill="x", padx=16, pady=(14, 8))
        txt = tk.Text(d, bg=PANEL, fg=TXT, relief="flat", wrap="word", font=("Segoe UI", 10),
                        padx=12, pady=10, highlightthickness=1, highlightbackground="#232a37")
        txt.pack(fill="both", expand=True, padx=16, pady=(0, 12))
        sections = [("added", "جديد (انضاف)"), ("improved", "تحسينات (تحسّن)"),
                    ("fixed", "إصلاحات (تعدّل)"), ("removed", "إزالة (انشال)")]
        for rel in data.get("releases", []):
            txt.insert("end", f"══ الإصدار {rel.get('version', '')} — {rel.get('title', '')} ({rel.get('date', '')}) ══\n")
            for key, label in sections:
                items = rel.get(key) or []
                if items:
                    txt.insert("end", f"\n• {label}:\n")
                    for it in items:
                        txt.insert("end", f"   - {it}\n")
            txt.insert("end", "\n")
        txt.config(state="disabled")
        self.button(d, "إغلاق", d.destroy, accent=True).pack(pady=(0, 14))

    def check_update_ui(self):
        repo = self.gh_var.get().strip().strip("/")
        self.cfg.set("github_repo", repo)
        if not repo and not self.cfg.get("update_url", ""):
            self.lbl_upd.config(text="اكتب مستودع GitHub أولاً (مثال: yungtozo/pc-remote)", fg=AMBER)
            return
        self.lbl_upd.config(text="جاري فحص التحديث...", fg=MUT)
        def worker():
            res = updater.check_for_update(VERSION, self.cfg.get("update_url", ""), repo)
            def done():
                if not res.get("ok"):
                    self.lbl_upd.config(text=f"تعذر الفحص: {res.get('error', '')[:60]}", fg=AMBER)
                elif res.get("has_update"):
                    latest = res.get("latest", "")
                    self.lbl_upd.config(text=f"تحديث جديد متوفر: v{latest}!", fg=GREEN)
                    self.show_update_dialog(latest, res.get("notes", ""), res.get("url", ""))
                else:
                    self.lbl_upd.config(text=f"أنت على أحدث إصدار (v{VERSION})", fg=GREEN)
            self.root.after(0, done)
        threading.Thread(target=worker, daemon=True).start()

    # ------------------------------------------------------ overlay ----
    def build_overlay(self):
        """Red badge on the PC screen while somebody is connected."""
        o = tk.Toplevel(self.root)
        o.overrideredirect(True)
        o.attributes("-topmost", True)
        try:
            o.attributes("-alpha", 0.93)
        except Exception:
            pass
        o.configure(bg=RED)
        self.ov_lbl = tk.Label(o, text="", bg=RED, fg="white", font=("Segoe UI", 10, "bold"), padx=12, pady=5)
        self.ov_lbl.pack(side="left")
        tk.Button(o, text="إيقاف", command=self.toggle_enabled, bg="#a8282d", fg="white", relief="flat", bd=0,
                  font=("Segoe UI", 9), cursor="hand2", padx=8).pack(side="left", padx=(0, 6), pady=4)
        o.withdraw()
        self.overlay = o

    def place_overlay(self):
        o = self.overlay
        o.update_idletasks()
        w = o.winfo_reqwidth()
        o.geometry(f"+{(o.winfo_screenwidth() - w) // 2}+6")

    def keep_overlay_on_top(self):
        if self.overlay.state() == "normal":
            self.overlay.attributes("-topmost", True)
            self.overlay.lift()
        self.root.after(3000, self.keep_overlay_on_top)

    # ---------------------------------------------------------- tray ----
    def build_tray(self):
        try:
            import pystray
        except Exception as e:
            logs.info("tray unavailable: %s", e)
            return
        self.icon_idle = assets.make_icon(64)
        self.icon_live = assets.make_icon(64, dot=True)
        menu = pystray.Menu(
            pystray.MenuItem("فتح النافذة", lambda i, m: self.q.put(("show", None)), default=True),
            pystray.MenuItem("مشاركة ملف سريع...", lambda i, m: self.q.put(("quick_share", None))),
            pystray.MenuItem("فتح مجلد المشاركة", lambda i, m: self.q.put(("open_share", None))),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("نسخ الرابط", lambda i, m: self.q.put(("copy", None))),
            pystray.MenuItem("إشعارات الجوال (ntfy)", lambda i, m: self.q.put(("ntfy", None))),
            pystray.MenuItem("إيقاف وضع الخصوصية", lambda i, m: self.q.put(("privacy_off", None)),
                             visible=lambda item: self.privacy_on),
            pystray.MenuItem(lambda m: "إيقاف التحكم" if self.hub.enabled else "تفعيل التحكم",
                             lambda i, m: self.q.put(("toggle", None))),
            pystray.MenuItem("خروج", lambda i, m: self.q.put(("quit", None))),
        )
        self.tray = pystray.Icon("PCRemote", self.icon_idle, "BridgeOne", menu)
        self.tray.run_detached()

    # ------------------------------------------------------- actions ----
    def hide(self):
        self.root.withdraw()

    def show(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def copy_pair_key(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.cfg["pair_key"])
        messagebox.showinfo("BridgeOne", "تم نسخ رمز الاقتران.")

    def copy_url(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.url_var.get())

    def open_share_dir(self):
        try:
            d = os.path.abspath(self.cfg["share_dir"])
            os.makedirs(d, exist_ok=True)
            _open_path(d)
        except Exception as e:
            messagebox.showerror("BridgeOne", f"تعذر فتح مجلد المشاركة: {e}")

    def quick_share(self):
        paths = filedialog.askopenfilenames(title="اختر ملف أو ملفات للمشاركة السريعة")
        if not paths:
            return
        dest_dir = self.cfg["share_dir"]
        os.makedirs(dest_dir, exist_ok=True)
        copied = 0
        errors = []
        for src in paths:
            try:
                base = os.path.basename(src)
                stem, ext = os.path.splitext(base)
                dst = os.path.join(dest_dir, base)
                n = 1
                while os.path.exists(dst):
                    dst = os.path.join(dest_dir, f"{stem} ({n}){ext}")
                    n += 1
                shutil.copy2(src, dst)
                copied += 1
            except Exception as e:
                errors.append(f"{os.path.basename(src)}: {e}")
        if copied and getattr(self, "tray", None):
            try:
                msg = f"تمت مشاركة {copied} ملف — متاح الآن على الجوال والأجهزة."
                self.tray.notify(msg, "BridgeOne")
            except Exception:
                pass
        if errors:
            messagebox.showwarning("BridgeOne", f"تمت مشاركة {copied} ملف، وفشل:\n" + "\n".join(errors[:5]))
        elif copied and not getattr(self, "tray", None):
            messagebox.showinfo("BridgeOne", f"تمت مشاركة {copied} ملف في مجلد المشاركة.")

    def toggle_enabled(self):
        self.server.set_enabled(not self.hub.enabled)
        if not self.hub.enabled and self.privacy_on:
            self.apply_privacy(False)
        self.refresh_state()
        self.update_connections()

    def on_lan(self):
        self.cfg.set("allow_lan", self.v_lan.get())
        logs.audit("allow_lan", on=self.v_lan.get())
        self.refresh_link()

    def on_auto(self):
        try:
            sysctl.set_autostart(self.v_auto.get())
            self.cfg.set("autostart", self.v_auto.get())
        except Exception as e:
            messagebox.showerror("BridgeOne", str(e))
            self.v_auto.set(not self.v_auto.get())

    def elevated(self, on):
        if on:
            try:
                sysctl.set_autostart(False)            # the scheduled task replaces the Run-key entry
                self.cfg.set("autostart", False)
                self.v_auto.set(False)
            except Exception:
                pass
        ok = sysctl.set_elevated_autostart(on)
        messagebox.showinfo("BridgeOne", "تم طلب الإعداد (وافق على نافذة UAC)." if ok else "لم تتم الموافقة على UAC.")

    def pick_share(self):
        d = filedialog.askdirectory(initialdir=self.cfg["share_dir"], title="مجلد المشاركة")
        if d:
            self.cfg.set("share_dir", d)
            self.refresh_link()

    def save_port(self):
        try:
            p = int(self.port_var.get())
            if not 1024 <= p <= 65535:
                raise ValueError
        except ValueError:
            messagebox.showerror("BridgeOne", "المنفذ رقم بين 1024 و 65535")
            return
        self.cfg.set("port", p)
        messagebox.showinfo("BridgeOne", "تم الحفظ. أعد تشغيل البرنامج، وحدّث قاعدة الجدار الناري وHTTPS إن كانا مفعّلين.")

    def new_pair_key(self):
        self.hub.auth.rotate_pair_key()
        self.refresh_link()

    def revoke_all(self):
        if messagebox.askyesno("BridgeOne", "إلغاء كل الأجهزة المقترنة؟ سيحتاج كل جهاز إلى اقتران جديد."):
            self.hub.auth.revoke_all()
            self.hub.auth.rotate_pair_key()
            self.refresh_devices()
            self.refresh_link()

    def selected_dev(self):
        sel = self.dev_list.curselection()
        return self.dev_ids[sel[0]] if sel else None

    def revoke_selected(self):
        i = self.selected_dev()
        if i and messagebox.askyesno("BridgeOne", "إلغاء هذا الجهاز؟"):
            self.hub.auth.revoke(i)
            self.refresh_devices()

    def set_role(self, role):
        i = self.selected_dev()
        if not i and len(self.dev_ids) == 1:
            i = self.dev_ids[0]
        if not i:
            messagebox.showinfo("BridgeOne", "اختر الجهاز من القائمة أولاً ثم اضغط على الصلاحية.")
            return
        self.hub.auth.set_role(i, role)
        self.refresh_devices()
        messagebox.showinfo("BridgeOne", f"تم تغيير الصلاحية إلى «{authmod.ROLE_NAMES[role]}» وتحديث الاتصال فوراً.")

    def rename_selected(self):
        i = self.selected_dev()
        if not i:
            return
        name = simpledialog.askstring("BridgeOne", "الاسم الجديد:", parent=self.root)
        if name and name.strip():
            self.cfg["devices"][i]["name"] = name.strip()[:40]
            self.cfg.save()
            self.refresh_devices()

    def set_pin(self):
        pin = simpledialog.askstring("BridgeOne", "PIN جديد (4 إلى 12 خانة):", show="*", parent=self.root)
        if pin:
            try:
                self.hub.auth.set_pin(pin)
            except ValueError as e:
                messagebox.showerror("BridgeOne", str(e))
            self.refresh_security()

    def clear_pin(self):
        self.hub.auth.set_pin("")
        self.refresh_security()

    def open_log(self, name):
        p = logs.log_dir() / name
        if p.exists():
            _open_path(str(p))
        else:
            messagebox.showinfo("BridgeOne", "لا يوجد سجل بعد.")

    def fw_add(self):
        if not IS_WIN:
            return
        ok = sysctl.firewall_add(self.cfg["port"], self.cfg["allow_lan"])
        messagebox.showinfo("BridgeOne", "تم طلب إضافة القاعدة (وافق على UAC)." if ok else "لم تتم الموافقة على UAC.")

    def fw_remove(self):
        if not IS_WIN:
            return
        ok = sysctl.firewall_remove()
        messagebox.showinfo("BridgeOne", "تم طلب الحذف (وافق على UAC)." if ok else "لم تتم الموافقة على UAC.")

    def toggle_https(self):
        on = not self.cfg["https_serve"]
        self.btn_https.config(state="disabled")
        self.lbl_https.config(text="جارٍ التنفيذ…", fg=MUT)

        def work():
            ok, msg = netinfo.serve_enable(self.cfg["port"]) if on else netinfo.serve_disable()
            self.q.put(("https_done", (on, ok, msg)))
        threading.Thread(target=work, daemon=True).start()

    def on_priv_feature(self):
        self.cfg.set("privacy_feature", self.v_pf.get())
        logs.audit("privacy_feature", on=self.v_pf.get())
        if not self.v_pf.get() and self.privacy_on:
            self.apply_privacy(False)

    def edit_automation(self):
        win = tk.Toplevel(self.root)
        win.title("الاختصارات والمشاهد")
        win.configure(bg=BG)
        win.geometry("620x520")
        tk.Label(win, text="JSON: shortcuts = برامج/روابط، scenes = خطوات (volume, launch, keys, wait)", bg=BG, fg=MUT,
                 font=("Segoe UI", 9), anchor="e").pack(fill="x", padx=10, pady=(10, 4))
        txt = tk.Text(win, bg=PANEL2, fg=TXT, insertbackground=TXT, relief="flat", font=("Consolas", 10), undo=True)
        txt.pack(fill="both", expand=True, padx=10)
        data = {"shortcuts": self.cfg["shortcuts"], "scenes": self.cfg["scenes"]}
        if not data["shortcuts"] and not data["scenes"]:
            data = automation.example()
        import json
        txt.insert("1.0", json.dumps(data, ensure_ascii=False, indent=2))

        def save():
            try:
                sc, scn = automation.validate(json.loads(txt.get("1.0", "end")))
            except (ValueError, TypeError) as e:
                messagebox.showerror("BridgeOne", f"خطأ: {e}", parent=win)
                return
            self.cfg.set("shortcuts", sc)
            self.cfg.set("scenes", scn)
            logs.audit("automation_saved", shortcuts=len(sc), scenes=len(scn))
            win.destroy()
        self.button(win, "حفظ", save, accent=True).pack(pady=10)

    def copy_diag(self):
        mods = {m: bool(importlib.util.find_spec(m)) for m in ("pycaw", "soundcard", "pyperclip", "qrcode", "pystray", "psutil")}
        lines = [f"BridgeOne {VERSION}", platform.platform(), "Python " + sys.version.split()[0],
                 f"port={self.cfg['port']} lan={self.cfg['allow_lan']} https={self.cfg['https_serve']}",
                 f"tailscale={netinfo.tailscale_ip()} dns={netinfo.tailscale_dns()} lan_ips={netinfo.lan_ips()}",
                 f"devices={len(self.cfg['devices'])} pin={self.hub.auth.has_pin()} privacy={self.cfg['privacy_feature']}",
                 f"modules={mods}", "--- last log lines ---"] + logs.tail("pcremote.log", 25)
        self.root.clipboard_clear()
        self.root.clipboard_append("\n".join(lines))
        messagebox.showinfo("BridgeOne", "تم نسخ معلومات التشخيص إلى الحافظة.")

    def quit(self):
        try:
            self.blocker.stop()
            if self.tray:
                self.tray.stop()
        except Exception:
            pass
        self.root.destroy()
        os._exit(0)

    # ------------------------------------------------------ pairing ----
    def show_pair(self, rid):
        info = self.hub.auth.pending_info(rid)
        if not info:
            return
        d = tk.Toplevel(self.root)
        d.title("طلب اقتران جديد")
        d.configure(bg=BG)
        d.attributes("-topmost", True)
        d.resizable(False, False)
        tk.Label(d, text=f"جهاز جديد يطلب التحكم بهذا {DEVICE_NOUN}", bg=BG, fg=TXT, font=("Segoe UI", 12, "bold"),
                 padx=20, pady=(12)).pack()
        pk = self.cfg["pair_key"]
        tk.Label(d, text=f"الاسم: {info['name']}\nالعنوان: {info['ip']}\nرمز الاقتران: {pk}\nالمتصفح: {info['ua'][:70]}", bg=BG, fg=MUT,
                 font=FONT, justify="right", padx=20).pack()
        tk.Label(d, text="وافق فقط إذا كنت أنت من يفتح الرابط الآن.", bg=BG, fg=AMBER, font=("Segoe UI", 9),
                 pady=6).pack()
        left = tk.Label(d, text="", bg=BG, fg=MUT, font=("Segoe UI", 9))
        left.pack()
        done = []

        def decide(role):
            if done:
                return
            done.append(1)
            if role:
                self.hub.auth.approve(rid, role)
            else:
                ip = self.hub.auth.deny(rid)
                if ip:
                    self.hub.auth.fail(ip)
            d.destroy()
            self.refresh_link()
            self.refresh_devices()

        row = tk.Frame(d, bg=BG)
        row.pack(padx=16, pady=12)
        self.button(row, "رفض", lambda: decide(None), danger=True).pack(side="right", padx=4)
        self.button(row, "مشاهدة فقط", lambda: decide("view")).pack(side="right", padx=4)
        self.button(row, "محدود", lambda: decide("limited")).pack(side="right", padx=4)
        self.button(row, "السماح (كامل)", lambda: decide("full"), accent=True).pack(side="right", padx=4)
        d.protocol("WM_DELETE_WINDOW", lambda: decide(None))

        def tick():
            if done:
                return
            remain = int(authmod.PENDING_TTL - (time.time() - info["ts"]))
            if remain <= 0 or not self.hub.auth.pending_info(rid):
                done.append(1)
                d.destroy()
                return
            left.config(text=f"ينتهي الطلب بعد {remain} ثانية")
            d.after(1000, tick)
        tick()
        d.update_idletasks()
        d.geometry(f"+{(d.winfo_screenwidth() - d.winfo_reqwidth()) // 2}+{(d.winfo_screenheight() - d.winfo_reqheight()) // 3}")
        d.bell()
        d.lift()
        d.focus_force()
        self.notify("طلب اقتران جديد", info["name"])

    # ------------------------------------------------------ privacy ----
    def apply_privacy(self, on):
        """GUI thread. -> (ok, message)"""
        if on == self.privacy_on:
            return True, ""
        msgs = []
        if on:
            if not self.cfg["privacy_feature"]:
                return False, "ميزة الخصوصية معطّلة"
            if not (self.cfg["privacy_black"] or self.cfg["privacy_block_input"]):
                return False, "فعّل خياراً واحداً على الأقل في تبويب الخصوصية"
            if self.cfg["privacy_block_input"] and not self.blocker.start():
                return False, "تعذر قفل ماوس وكيبورد الكمبيوتر"
            if self.cfg["privacy_black"] and not self.show_black():
                msgs.append("الشاشة السوداء غير مدعومة في هذا الويندوز (تحتاج Windows 10 2004+).")
            self.privacy_on = True
        else:
            self.blocker.stop()
            self.hide_black()
            self.privacy_on = False
        self.hub.privacy = self.privacy_on
        logs.audit("privacy", on=on)
        if hasattr(self, "lbl_priv"):
            self.lbl_priv.config(text="● مفعّل" if self.privacy_on else "", fg=AMBER)
        if self.tray:
            self.tray.update_menu()
        return True, " ".join(msgs)

    def show_black(self):
        if self.black:
            return True
        if sys.platform != "win32":
            return False
        u = ctypes.windll.user32
        x, y, w, h = (u.GetSystemMetrics(76), u.GetSystemMetrics(77), u.GetSystemMetrics(78), u.GetSystemMetrics(79))
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.configure(bg="black", cursor="none")
        win.attributes("-topmost", True)
        win.geometry(f"{w}x{h}{x:+d}{y:+d}")
        tk.Label(win, text="الكمبيوتر قيد الاستخدام عن بعد\n" + privacy.HOTKEY_TEXT + " لإيقاف وضع الخصوصية",
                 bg="black", fg="#3a3f4b", font=("Segoe UI", 16)).place(relx=0.5, rely=0.5, anchor="center")
        win.update_idletasks()
        hwnd = privacy.toplevel_hwnd(win)
        if not privacy.exclude_from_capture(hwnd):     # otherwise the phone would see black too
            win.destroy()
            return False
        privacy.make_click_through(hwnd)
        self.black = win
        if self.overlay.state() == "normal":
            self.overlay.lift()
        return True

    def hide_black(self):
        if self.black:
            self.black.destroy()
            self.black = None

    def test_privacy(self):
        if not self.cfg["privacy_feature"]:
            messagebox.showinfo("BridgeOne", "فعّل ميزة وضع الخصوصية أولاً.")
            return
        if not messagebox.askyesno("BridgeOne", f"سيتم تفعيل الوضع 6 ثواني. للخروج مبكراً: {privacy.HOTKEY_TEXT}. متابعة؟"):
            return
        ok, msg = self.apply_privacy(True)
        if not ok:
            messagebox.showerror("BridgeOne", msg)
            return
        if msg:
            messagebox.showwarning("BridgeOne", msg)
        self.root.after(6000, lambda: self.apply_privacy(False))

    def watchdog(self):
        """Every 2 s: end privacy mode / lock the PC after the last controlling phone has gone."""
        try:
            ctrl = any(d["control"] for d in self.hub.devices())
            now = time.time()
            if ctrl:
                self.had_ctrl, self.no_ctrl_since = True, None
            else:
                self.no_ctrl_since = self.no_ctrl_since or now
                idle = now - self.no_ctrl_since
                if self.privacy_on and self.cfg["privacy_off_on_disconnect"] and idle > 10:
                    self.apply_privacy(False)
                if self.had_ctrl and self.cfg["autolock"] and idle > self.cfg["autolock_secs"]:
                    self.had_ctrl = False
                    logs.audit("autolock")
                    if sys.platform == "win32":
                        ctypes.windll.user32.LockWorkStation()
                    else:
                        sysctl.power("lock")
        except Exception:
            logs.error("watchdog", exc=True)
        self.root.after(2000, self.watchdog)

    # ------------------------------------------------------ refreshers ----
    def refresh_link(self):
        ts = netinfo.tailscale_ip()
        lan = netinfo.lan_ips()
        dns = netinfo.tailscale_dns() if self.cfg["https_serve"] else None
        if ts:
            host = ts
            net = f"Tailscale شغّال ✓  ({ts})"
            if self.cfg["allow_lan"] and lan:
                net += f"\nوالشبكة المنزلية مسموحة: {lan[0]} (غير مشفّرة)"
            self.lbl_net.config(text=net, fg=GREEN)
        else:
            host = lan[0] if lan else "127.0.0.1"
            self.lbl_net.config(text="ما لقيت Tailscale على هذا الكمبيوتر. ثبّته وسجّل دخول، وبالأثناء الواي فاي المنزلي يشتغل.",
                                fg=AMBER)
        base = f"https://{dns}" if dns else f"http://{host}:{self.cfg['port']}"
        url = f"{base}/?p={self.cfg['pair_key']}"
        if hasattr(self, "lbl_pairkey"):
            self.lbl_pairkey.config(text=str(self.cfg["pair_key"]))
        self.url_var.set(url)
        try:
            import qrcode
            from PIL import ImageTk
            img = qrcode.make(url).convert("RGB").resize((190, 190))
            self.qr_img = ImageTk.PhotoImage(img)
            self.qr_label.config(image=self.qr_img)
        except Exception as e:
            logs.info("qr failed: %s", e)
        self.lbl_share.config(text="مجلد المشاركة: " + self.cfg["share_dir"])
        mac = netinfo.mac_of(lan[0]) if lan else None
        self.lbl_mac.config(text=f"عنوان MAC لهذا الكمبيوتر (للإيقاظ من جهاز آخر): {mac}" if mac else "")
        self.refresh_security()

    def refresh_security(self):
        if not hasattr(self, "lbl_pin"):
            return
        self.lbl_pin.config(text="PIN مفعّل ✓" if self.hub.auth.has_pin() else "بدون PIN",
                            fg=GREEN if self.hub.auth.has_pin() else MUT)
        on = self.cfg["https_serve"]
        self.btn_https.config(text="إيقاف HTTPS" if on else "تفعيل HTTPS (Tailscale)", state="normal")
        dns = netinfo.tailscale_dns() if on else None
        self.lbl_https.config(text=f"مفعّل: https://{dns}" if dns else
                              "HTTPS يشفّر الاتصال ويلزم للإملاء الصوتي ولقفل الشاشة في الجوال. يحتاج تفعيل HTTPS Certificates في لوحة Tailscale.",
                              fg=GREEN if dns else MUT)

    def refresh_state(self):
        on = self.hub.enabled
        self.lbl_state.config(text="● يعمل" if on else "● متوقف", fg=GREEN if on else RED)
        self.btn_toggle.config(text="إيقاف التحكم عن بعد" if on else "تفعيل التحكم عن بعد")

    def refresh_devices(self):
        self.dev_list.delete(0, "end")
        self.dev_ids = []
        for d in sorted(self.hub.auth.list_devices(), key=lambda x: -x["last_seen"]):
            seen = time.strftime("%Y-%m-%d %H:%M", time.localtime(d["last_seen"])) if d["last_seen"] else "-"
            self.dev_list.insert("end", f"{d['name']}  ·  {authmod.ROLE_NAMES[d['role']]}  ·  {seen}  ·  {d['ip']}")
            self.dev_ids.append(d["id"])

    def update_connections(self):
        devs = self.hub.devices()
        cur = {(d["dev"] or d["ip"]): d for d in devs}
        ctrl = [d for d in devs if d["control"]]
        watch = [d for d in devs if not d["control"]]
        if devs:
            self.lbl_dev.config(text="\n".join(
                f"● {d['name']}  ({d['ip']})  {'يتحكم' if d['control'] else 'يشاهد'}" for d in devs), fg=GREEN)
            parts = []
            if ctrl:
                parts.append("● يتحكم بهذا الكمبيوتر: " + "، ".join(d["name"] for d in ctrl))
            if watch:
                parts.append("◉ يشاهد الشاشة: " + "، ".join(d["name"] for d in watch))
            self.ov_lbl.config(text="   ".join(parts))
            self.place_overlay()
            self.overlay.deiconify()
            self.overlay.attributes("-topmost", True)
        else:
            self.lbl_dev.config(text="لا أحد", fg=TXT)
            self.overlay.withdraw()
        for k, d in cur.items():                       # connect notices; quick reconnects stay silent
            if k in self.gone:
                self.root.after_cancel(self.gone.pop(k))
            elif k not in self.known:
                self.notify("اتصل جهاز بالكمبيوتر", f"{d['name']} ({d['ip']})")
            self.known[k] = d["name"]
        for k in list(self.known):
            if k not in cur and k not in self.gone:
                self.gone[k] = self.root.after(8000, lambda k=k: self._left(k))
        if self.tray:
            self.tray.icon = self.icon_live if devs else self.icon_idle
            self.tray.title = ("BridgeOne - متصل: " + "، ".join(d["name"] for d in devs)) if devs else "BridgeOne"

    def _left(self, k):
        self.gone.pop(k, None)
        if any((d["dev"] or d["ip"]) == k for d in self.hub.devices()):
            return
        self.notify("انقطع الاتصال", self.known.pop(k, ""))

    def notify(self, title, msg):
        try:
            if self.tray:
                self.tray.notify(msg, title)
        except Exception:
            pass
        try:
            sysctl.notify_ntfy(self.cfg.get("ntfy_topic", ""), title, msg)
        except Exception:
            pass

    def set_ntfy(self):
        cur = self.cfg.get("ntfy_topic", "")
        v = simpledialog.askstring(
            "BridgeOne",
            "اسم قناة ntfy لإشعارات الجوال (اتركه فاضي للإيقاف).\nاستخدم اسم طويل وعشوائي لأن القناة عامة لمن يعرف اسمها:",
            initialvalue=cur, parent=self.root)
        if v is None:
            return
        self.cfg.set("ntfy_topic", v.strip())
        logs.audit("ntfy_topic", on=bool(v.strip()))
        if v.strip():
            self.notify("BridgeOne", "تم تفعيل إشعارات الجوال")


    def _check_update_async(self):
        def _run():
            try:
                res = updater.check_for_update(
                    VERSION,
                    update_url=self.cfg.get("update_url", ""),
                    github_repo=self.cfg.get("github_repo", ""),
                    timeout=5,
                )
                if res.get("ok") and res.get("has_update"):
                    self.q.put(("update_avail", res))
            except Exception:
                pass
        threading.Thread(target=_run, daemon=True).start()

    def poll(self):
        try:
            while True:
                kind, val = self.q.get_nowait()
                if kind == "conns":
                    self.update_connections()
                elif kind == "call":
                    fn, args, fut = val
                    try:
                        fut.set_result(fn(*args))
                    except Exception as e:
                        fut.set_exception(e)
                elif kind == "pair":
                    self.show_pair(val)
                elif kind == "privacy_off":
                    self.apply_privacy(False)
                elif kind == "https_done":
                    on, ok, msg = val
                    if ok:
                        self.cfg.set("https_serve", on)
                        netinfo.invalidate()
                        logs.audit("https_serve", on=on)
                    else:
                        messagebox.showerror("BridgeOne", f"تعذر تنفيذ أمر Tailscale:\n{msg}")
                    self.refresh_link()
                elif kind == "show":
                    self.show()
                elif kind == "copy":
                    self.copy_url()
                elif kind == "quick_share":
                    self.quick_share()
                elif kind == "open_share":
                    self.open_share_dir()
                elif kind == "ntfy":
                    self.set_ntfy()
                elif kind == "toggle":
                    self.toggle_enabled()
                elif kind == "quit":
                    self.quit()
                elif kind == "update_avail":
                    latest = val.get("latest", "")
                    dl_url = val.get("page_url") or val.get("url") or ""
                    if dl_url and messagebox.askyesno("تحديث متاح", f"يتوفر إصدار جديد: BridgeOne {latest}\n\nهل تريد فتح صفحة التحميل الآن؟"):
                        webbrowser.open(dl_url)
                elif kind == "error":
                    self.lbl_state.config(text="● خطأ", fg=RED)
                    messagebox.showerror("BridgeOne", f"تعذر تشغيل السيرفر (المنفذ {self.cfg['port']} مستخدم؟)\n{val}")
        except queue.Empty:
            pass
        self.root.after(250, self.poll)


def run_headless():
    """Run the BridgeOne backend server without creating a tkinter GUI window."""
    import signal
    logs.setup()
    cfg = Config()
    hub = server.Hub(cfg)
    srv = server.Server(cfg, hub, on_error=lambda m: logs.error("headless server error: %s", m))
    srv.start()
    logs.info("BridgeOne %s headless backend started on port %s", VERSION, cfg["port"])
    stop_evt = threading.Event()
    def _stop(_sig=None, _frm=None):
        stop_evt.set()
    for _sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(_sig, _stop)
        except Exception:
            pass
    try:
        while not stop_evt.is_set():
            stop_evt.wait(0.5)
    finally:
        logs.info("BridgeOne headless backend stopped.")


def main():
    if "--headless" in sys.argv or os.environ.get("BRIDGEONE_HEADLESS") == "1":
        run_headless()
        return
    try:
        mutex = single_instance()
        if mutex is None:
            r = tk.Tk()
            r.withdraw()
            messagebox.showinfo("BridgeOne", "البرنامج شغّال أصلاً. دوّر على أيقونته بجانب الساعة.")
            return
        app = App(hidden="--hidden" in sys.argv)
        app.root.mainloop()
    except Exception:
        import traceback
        tb = traceback.format_exc()
        try:
            (app_dir() / "crash.txt").write_text(tb, "utf-8")
        except Exception:
            pass
        try:
            r = tk.Tk()
            r.withdraw()
            messagebox.showerror("BridgeOne", "البرنامج تعطل عند التشغيل. أرسل لي هذا النص:\n\n" + tb[-1500:])
        except Exception:
            pass


if __name__ == "__main__":
    main()
