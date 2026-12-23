"""Rotating log files: pcremote.log (diagnostics) and audit.log (who did what)."""
import logging
import logging.handlers
import sys
import threading
from pathlib import Path

_log = logging.getLogger("pcr")
_aud = logging.getLogger("pcr.audit")
_ready = False
_dir = None


def log_dir():
    global _dir
    if _dir is None:
        from config import app_dir
        _dir = app_dir()
    return _dir


def setup(directory=None):
    global _ready, _dir
    if _ready:
        return
    _dir = Path(directory) if directory else log_dir()
    for lg, name in ((_log, "pcremote.log"), (_aud, "audit.log")):
        lg.setLevel(logging.INFO)
        lg.propagate = False
        h = logging.handlers.RotatingFileHandler(_dir / name, maxBytes=400_000, backupCount=3, encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%d %H:%M:%S"))
        lg.addHandler(h)

    def _hook(et, ev, tb):
        _log.error("uncaught", exc_info=(et, ev, tb))

    def _thook(args):
        _log.error("thread error", exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    sys.excepthook = _hook
    threading.excepthook = _thook
    _ready = True


def info(msg, *a):
    _log.info(msg, *a)


def error(msg, *a, exc=False):
    _log.error(msg, *a, exc_info=exc)


def _clean(v):
    return str(v).replace("\r", " ").replace("\n", " ")[:80]


def audit(event, **kw):
    """One line per security-relevant event. Never pass tokens or keys here."""
    _aud.info(event + "".join(f" {k}={_clean(v)}" for k, v in kw.items()))


def tail(name="audit.log", n=40):
    try:
        lines = (log_dir() / name).read_text("utf-8", "replace").splitlines()
        return lines[-n:]
    except OSError:
        return []
