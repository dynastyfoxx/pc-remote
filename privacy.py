"""Privacy mode helpers.

* InputBlocker: low-level hooks that swallow the PC's *physical* mouse/keyboard. Input injected
  by this program (SendInput) is flagged "injected" by Windows, so remote control still works.
  Emergency exit on the PC itself: Ctrl+Alt+Shift+P (Ctrl+Alt+Del also always works).
* Window helpers: hide the black cover from screen capture (so the phone still sees the real
  screen) and make it click-through.
Hooks die with the process, so a crash can never leave the keyboard locked."""
import ctypes
import threading
from ctypes import wintypes

WH_KEYBOARD_LL, WH_MOUSE_LL = 13, 14
LLKHF_INJECTED, LLMHF_INJECTED = 0x10, 0x01
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP, WM_QUIT = 0x100, 0x101, 0x104, 0x105, 0x12
CTRL, ALT, SHIFT = {0x11, 0xA2, 0xA3}, {0x12, 0xA4, 0xA5}, {0x10, 0xA0, 0xA1}
PANIC_VK = 0x50           # P
HOTKEY_TEXT = "Ctrl+Alt+Shift+P"


class _KBD(ctypes.Structure):
    _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _MS(ctypes.Structure):
    _fields_ = [("pt", wintypes.POINT), ("mouseData", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class InputBlocker:
    def __init__(self, on_panic=None):
        self.on_panic = on_panic
        self.ok = False
        self._thread = None
        self._tid = 0
        self._ready = threading.Event()
        self._down = set()

    @property
    def active(self):
        return bool(self._thread and self._thread.is_alive() and self.ok)

    def start(self):
        if self.active:
            return True
        self._ready.clear()
        self.ok = False
        self._down.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready.wait(3.0)
        return self.ok

    def stop(self):
        t = self._thread
        if t and t.is_alive() and self._tid:
            ctypes.windll.user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            t.join(2.0)
        self._thread, self.ok = None, False

    def _run(self):
        user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
        lres = ctypes.c_ssize_t
        proc = ctypes.WINFUNCTYPE(lres, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, proc, wintypes.HINSTANCE, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = wintypes.HHOOK
        user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        user32.CallNextHookEx.restype = lres
        user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]

        def kb(n, w, l):
            if n == 0:
                st = ctypes.cast(l, ctypes.POINTER(_KBD)).contents
                if not st.flags & LLKHF_INJECTED:              # physical key
                    vk = st.vkCode
                    if w in (WM_KEYDOWN, WM_SYSKEYDOWN):
                        self._down.add(vk)
                        if vk == PANIC_VK and self._down & CTRL and self._down & ALT and self._down & SHIFT:
                            if self.on_panic:
                                threading.Thread(target=self.on_panic, daemon=True).start()
                    elif w in (WM_KEYUP, WM_SYSKEYUP):
                        self._down.discard(vk)
                    return 1                                   # swallow
            return user32.CallNextHookEx(None, n, w, l)

        def ms(n, w, l):
            if n == 0 and not ctypes.cast(l, ctypes.POINTER(_MS)).contents.flags & LLMHF_INJECTED:
                return 1
            return user32.CallNextHookEx(None, n, w, l)

        kbp, msp = proc(kb), proc(ms)                          # keep references alive
        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)  # create this thread's message queue
        self._tid = kernel32.GetCurrentThreadId()
        mod = kernel32.GetModuleHandleW(None)
        h1 = user32.SetWindowsHookExW(WH_KEYBOARD_LL, kbp, mod, 0)
        h2 = user32.SetWindowsHookExW(WH_MOUSE_LL, msp, mod, 0)
        self.ok = bool(h1 and h2)
        self._ready.set()
        try:
            if self.ok:
                while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            for h in (h1, h2):
                if h:
                    user32.UnhookWindowsHookEx(h)
            self.ok = False


def toplevel_hwnd(widget):
    u = ctypes.windll.user32
    u.GetParent.argtypes = [wintypes.HWND]
    u.GetParent.restype = wintypes.HWND
    wid = widget.winfo_id()
    return u.GetParent(wid) or wid


def exclude_from_capture(hwnd):
    """True if the window is now invisible to screen capture (Windows 10 2004+)."""
    try:
        return bool(ctypes.windll.user32.SetWindowDisplayAffinity(wintypes.HWND(hwnd), 0x11))
    except Exception:
        return False


def make_click_through(hwnd):
    u = ctypes.windll.user32
    u.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    u.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
    ex = u.GetWindowLongW(hwnd, -20)
    # layered | transparent (clicks pass through) | no-activate | tool window
    u.SetWindowLongW(hwnd, -20, ex | 0x80000 | 0x20 | 0x08000000 | 0x80)
    u.SetLayeredWindowAttributes.argtypes = [wintypes.HWND, wintypes.COLORREF, ctypes.c_ubyte, wintypes.DWORD]
    u.SetLayeredWindowAttributes(hwnd, 0, 255, 2)
