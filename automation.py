"""Shortcuts and scenes. They are defined on the PC only; the phone can just trigger them by id."""
import re
import time

ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,32}$")
MAX_STEPS, MAX_WAIT, MAX_TOTAL = 30, 10.0, 60.0


def example():
    return {
        "shortcuts": [
            {"id": "browser", "name": "المتصفح", "target": "https://www.google.com"},
            {"id": "notepad", "name": "المفكرة", "target": "notepad.exe"},
        ],
        "scenes": [
            {"id": "movie", "name": "وضع الفيلم",
             "steps": [{"volume": 0.4}, {"launch": "browser"}, {"wait": 1}, {"keys": ["win", "d"]}]},
        ],
    }


def validate(data):
    """-> (shortcuts, scenes) cleaned, or ValueError with an Arabic message."""
    if not isinstance(data, dict):
        raise ValueError("الصيغة يجب أن تكون كائن JSON فيه shortcuts و scenes")
    shortcuts, scenes, ids = [], [], set()
    for s in data.get("shortcuts") or []:
        if not isinstance(s, dict) or not ID_RE.match(str(s.get("id", ""))):
            raise ValueError("كل اختصار يحتاج id (حروف إنجليزية/أرقام/_/-، حتى 32)")
        if s["id"] in ids:
            raise ValueError("id مكرر: " + s["id"])
        target = str(s.get("target", "")).strip()
        if not target or len(target) > 500 or target.startswith("-"):
            raise ValueError("target غير صالح في: " + s["id"])
        ids.add(s["id"])
        shortcuts.append({"id": s["id"], "name": str(s.get("name") or s["id"])[:30], "target": target})
    sids = set()
    for sc in data.get("scenes") or []:
        if not isinstance(sc, dict) or not ID_RE.match(str(sc.get("id", ""))):
            raise ValueError("كل مشهد يحتاج id صالح")
        if sc["id"] in sids:
            raise ValueError("id مشهد مكرر: " + sc["id"])
        steps = sc.get("steps")
        if not isinstance(steps, list) or not steps or len(steps) > MAX_STEPS:
            raise ValueError(f"مشهد {sc['id']}: الخطوات من 1 إلى {MAX_STEPS}")
        clean = []
        for st in steps:
            if not isinstance(st, dict) or len(st) != 1:
                raise ValueError(f"مشهد {sc['id']}: كل خطوة نوع واحد فقط")
            (k, v), = st.items()
            if k == "volume":
                clean.append({"volume": min(max(float(v), 0.0), 1.0)})
            elif k == "launch":
                if v not in ids:
                    raise ValueError(f"مشهد {sc['id']}: الاختصار {v} غير موجود")
                clean.append({"launch": v})
            elif k == "keys":
                if not isinstance(v, list) or not v or len(v) > 6 or not all(isinstance(x, str) for x in v):
                    raise ValueError(f"مشهد {sc['id']}: keys قائمة نصوص (حتى 6)")
                clean.append({"keys": v})
            elif k == "wait":
                clean.append({"wait": min(max(float(v), 0.0), MAX_WAIT)})
            else:
                raise ValueError(f"مشهد {sc['id']}: خطوة غير معروفة {k}")
        sids.add(sc["id"])
        scenes.append({"id": sc["id"], "name": str(sc.get("name") or sc["id"])[:30], "steps": clean})
    return shortcuts, scenes


def run_scene(scene, shortcuts, volume, launch, keys):
    """Blocking; call from a worker thread. volume/launch/keys are callables."""
    by_id = {s["id"]: s for s in shortcuts}
    t0 = time.monotonic()
    for st in scene["steps"]:
        if time.monotonic() - t0 > MAX_TOTAL:
            break
        if "volume" in st:
            volume(st["volume"])
        elif "launch" in st and st["launch"] in by_id:
            launch(by_id[st["launch"]]["target"])
        elif "keys" in st:
            keys(st["keys"])
        elif "wait" in st:
            time.sleep(st["wait"])
