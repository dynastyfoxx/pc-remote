"""Mouse / keyboard injection (Windows SendInput / macOS Quartz CGEvent)."""
import sys

if sys.platform == "darwin":
    from macctl import (resolve, cursor_pos, move_rel, move_abs, click, button,
                        scroll, combo, type_text, release_all, handle)
else:
    """Mouse / keyboard injection for Windows (SendInput)."""
    import ctypes
    import sys
    from ctypes import wintypes

    if sys.platform != "win32":
        sys.exit("This program runs on Windows only.")

    # Must happen before any window is created.
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

    user32 = ctypes.windll.user32
    ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong


    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                    ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("dwExtraInfo", ULONG_PTR)]


    class _U(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


    class INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", _U)]


    user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    user32.SendInput.restype = wintypes.UINT
    user32.VkKeyScanW.restype = ctypes.c_short
    user32.MapVirtualKeyW.restype = wintypes.UINT

    KEYUP, UNICODE, EXTENDED = 0x0002, 0x0004, 0x0001
    BTN = {"l": (0x0002, 0x0004), "r": (0x0008, 0x0010), "m": (0x0020, 0x0040)}
    MOVE, WHEEL, HWHEEL = 0x0001, 0x0800, 0x1000

    VK = {
        "ctrl": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B,
        "esc": 0x1B, "tab": 0x09, "enter": 0x0D, "backspace": 0x08,
        "delete": 0x2E, "space": 0x20, "home": 0x24, "end": 0x23,
        "pageup": 0x21, "pagedown": 0x22, "left": 0x25, "up": 0x26,
        "right": 0x27, "down": 0x28, "insert": 0x2D,
        "volup": 0xAF, "voldown": 0xAE, "mute": 0xAD,
        "next": 0xB0, "prev": 0xB1, "stop": 0xB2, "playpause": 0xB3,
    }
    VK.update({"capslock": 0x14, "printscreen": 0x2C, "numlock": 0x90, "scrolllock": 0x91, "pause": 0x13,
               "menu": 0x5D, "rwin": 0x5C, "lwin": 0x5B,
               "num*": 0x6A, "num+": 0x6B, "num-": 0x6D, "num.": 0x6E, "num/": 0x6F})
    for _i in range(10):
        VK[f"num{_i}"] = 0x60 + _i
    for _i in range(1, 25):
        VK[f"f{_i}"] = 0x6F + _i
    EXT_KEYS = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C, 0x5D, 0x2C, 0x6F}


    def _send(items):
        if not items:
            return
        arr = (INPUT * len(items))(*items)
        user32.SendInput(len(items), arr, ctypes.sizeof(INPUT))


    def _kb(vk=0, scan=0, flags=0):
        i = INPUT(type=1)
        i.ki.wVk, i.ki.wScan, i.ki.dwFlags = vk, scan, flags
        return i


    def _ms(flags, data=0, dx=0, dy=0):
        i = INPUT(type=0)
        i.mi.dwFlags = flags
        i.mi.mouseData = data & 0xFFFFFFFF
        i.mi.dx, i.mi.dy = dx, dy
        return i


    def resolve(name):
        """-> (virtual key, needs_shift)"""
        k = str(name).lower()
        if k in VK:
            return VK[k], False
        if len(k) == 1:
            if k.isascii() and k.isalnum():
                return ord(k.upper()), False
            r = user32.VkKeyScanW(ord(k))
            if r != -1:
                return r & 0xFF, bool((r >> 8) & 1)       # high byte bit 0 = Shift is needed (e.g. "?", ":")
        raise KeyError(name)


    def _vk_event(vk, up):
        flags = (KEYUP if up else 0) | (EXTENDED if vk in EXT_KEYS else 0)
        return _kb(vk, user32.MapVirtualKeyW(vk, 0), flags)


    def combo(keys):
        vks, need_shift = [], False
        for k in keys[:6]:
            vk, sh = resolve(k)
            vks.append(vk)
            need_shift = need_shift or sh
        if need_shift and VK["shift"] not in vks:
            vks.insert(0, VK["shift"])
        _send([_vk_event(v, False) for v in vks] + [_vk_event(v, True) for v in reversed(vks)])


    def type_text(s):
        items = []
        for ch in s[:2000]:
            if ch == "\n":
                items += [_vk_event(0x0D, False), _vk_event(0x0D, True)]
            elif ch == "\t":
                items += [_vk_event(0x09, False), _vk_event(0x09, True)]
            else:
                data = ch.encode("utf-16-le")
                for n in range(0, len(data), 2):
                    unit = int.from_bytes(data[n:n + 2], "little")
                    items.append(_kb(0, unit, UNICODE))
                    items.append(_kb(0, unit, UNICODE | KEYUP))
        _send(items)


    def cursor_pos():
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        return pt.x, pt.y


    import time as _time
    _vs_cache = (0.0, (0, 0, 1920, 1080))


    def _vscreen():
        global _vs_cache
        now = _time.monotonic()
        if now - _vs_cache[0] > 2.0:
            _vs_cache = (now, (user32.GetSystemMetrics(76), user32.GetSystemMetrics(77),
                               user32.GetSystemMetrics(78), user32.GetSystemMetrics(79)))
        return _vs_cache[1]


    def move_rel(dx, dy, game=False):
        if game:   # raw relative motion: works inside games that ignore SetCursorPos
            _send([_ms(MOVE, 0, int(dx), int(dy))])
            return
        vx, vy, vw, vh = _vscreen()
        x, y = cursor_pos()
        user32.SetCursorPos(min(max(x + int(dx), vx), vx + vw - 1), min(max(y + int(dy), vy), vy + vh - 1))


    def move_abs(nx, ny, mon=None):
        nx, ny = min(max(float(nx), 0.0), 1.0), min(max(float(ny), 0.0), 1.0)
        if not mon:
            mon = {"left": 0, "top": 0, "width": user32.GetSystemMetrics(0), "height": user32.GetSystemMetrics(1)}
        user32.SetCursorPos(int(mon["left"] + nx * (mon["width"] - 1)), int(mon["top"] + ny * (mon["height"] - 1)))


    def click(b, n):
        down, up = BTN.get(b, BTN["l"])
        _send([_ms(down), _ms(up)] * max(1, min(int(n), 3)))


    def button(b, is_down):
        down, up = BTN.get(b, BTN["l"])
        _send([_ms(down if is_down else up)])


    def scroll(y, x):
        items = []
        if int(y):
            items.append(_ms(WHEEL, int(y)))
        if int(x):
            items.append(_ms(HWHEEL, int(x)))
        _send(items)


    def release_all(state):
        """Called when a phone disconnects: never leave a mouse button stuck down."""
        held = state.get("held") or set()
        for b in list(held):
            try:
                button(b, False)
            except Exception:
                pass
        held.clear()


    def handle(m, state):
        """state: per-connection dict with 'mon' (monitor rect or None), 'gm' (game mode), 'held' (set)."""
        t = m.get("t")
        if t == "m":
            move_rel(float(m.get("x", 0)), float(m.get("y", 0)), state.get("gm", False))
        elif t == "a":
            move_abs(m.get("x", 0), m.get("y", 0), state.get("mon"))
        elif t == "c":
            click(m.get("b", "l"), m.get("n", 1))
        elif t == "d":
            b = m.get("b", "l")
            state.setdefault("held", set()).add(b)
            button(b, True)
        elif t == "u":
            b = m.get("b", "l")
            state.setdefault("held", set()).discard(b)
            button(b, False)
        elif t == "s":
            scroll(float(m.get("y", 0)), float(m.get("x", 0)))
        elif t == "k":
            combo([str(k) for k in m.get("keys", [])])
        elif t == "txt":
            type_text(str(m.get("s", "")))
