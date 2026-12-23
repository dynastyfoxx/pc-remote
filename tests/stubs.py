"""Fake Windows-only modules so the server logic can be tested on any OS (Linux CI too)."""
import sys
import types
from concurrent.futures import ThreadPoolExecutor

calls = {"input": [], "released": 0, "grab": 0}


def install():
    inputctl = types.ModuleType("inputctl")
    inputctl.handle = lambda m, state: calls["input"].append(m)
    inputctl.release_all = lambda state: calls.__setitem__("released", calls["released"] + 1)
    inputctl.combo = lambda keys: calls["input"].append({"t": "k", "keys": keys})
    inputctl.cursor_pos = lambda: (0, 0)
    sys.modules["inputctl"] = inputctl

    screen = types.ModuleType("screen")
    screen.EXEC = ThreadPoolExecutor(max_workers=1)
    screen.monitors = lambda: [{"i": 0, "left": 0, "top": 0, "width": 100, "height": 50, "label": "كل الشاشات"},
                               {"i": 1, "left": 0, "top": 0, "width": 100, "height": 50, "label": "شاشة 1"}]

    def grab(index, width, quality, prev):
        calls["grab"] += 1
        return (b"\xff\xd8fakejpeg\xff\xd9", calls["grab"]) if calls["grab"] < 1000 else (None, prev)

    screen.grab = grab
    screen.shot = lambda index, quality=92: b"\xff\xd8shot\xff\xd9"
    sys.modules["screen"] = screen
