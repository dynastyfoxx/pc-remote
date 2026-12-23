"""Video engine: FFmpeg + GPU H.264 encoder probe & low-latency fMP4 command builder."""
import re
import glob
import os
import shutil
import subprocess
import sys

_NOWIN = 0x08000000 if sys.platform == "win32" else 0
_CANDIDATES = (
    (("h264_videotoolbox", "Apple VideoToolbox"), ("libx264", "CPU x264"))
    if sys.platform == "darwin"
    else (
        ("h264_nvenc", "NVIDIA NVENC"),
        ("h264_amf", "AMD AMF"),
        ("h264_qsv", "Intel QuickSync"),
        ("libx264", "CPU x264"),
    )
)


def find_ffmpeg():
    p = shutil.which("ffmpeg")
    if p:
        return p
    local = os.environ.get("LOCALAPPDATA", "")
    fixed = [
        r"C:\ffmpeg\bin\ffmpeg.exe",
        r"C:\Program Files\ffmpeg\bin\ffmpeg.exe",
        os.path.join(local, r"Microsoft\WinGet\Links\ffmpeg.exe") if local else "",
        "/opt/homebrew/bin/ffmpeg",
        "/usr/local/bin/ffmpeg",
    ]
    for c in fixed:
        if c and os.path.exists(c):
            return c
    if local:
        hits = glob.glob(os.path.join(local, "Microsoft", "WinGet", "Packages", "Gyan.FFmpeg*", "**", "ffmpeg.exe"), recursive=True)
        if hits:
            return hits[0]
    return None


def probe():
    """Return dict describing FFmpeg and available H.264 encoders."""
    ff = find_ffmpeg()
    if not ff:
        return {"ffmpeg": None, "encoder": None, "label": "FFmpeg غير مثبّت", "gpu": False}
    try:
        r = subprocess.run(
            [ff, "-hide_banner", "-encoders"],
            capture_output=True, timeout=6, creationflags=_NOWIN,
        )
        out = (r.stdout + r.stderr).decode("utf-8", "replace")
    except Exception:
        return {"ffmpeg": ff, "encoder": None, "label": "تعذر فحص كرت الشاشة", "gpu": False}
    for code, label in _CANDIDATES:
        if f" {code} " in out:
            return {
                "ffmpeg": ff,
                "encoder": code,
                "label": label,
                "gpu": code != "libx264",
            }
    return {"ffmpeg": ff, "encoder": None, "label": "FFmpeg بدون H.264", "gpu": False}



_DDA_CACHE = {}


def has_ddagrab(ff):
    """Detect FFmpeg DXGI Desktop Duplication filter (ddagrab) on Windows."""
    if sys.platform != "win32" or not ff:
        return False
    if ff in _DDA_CACHE:
        return _DDA_CACHE[ff]
    try:
        r = subprocess.run([ff, "-hide_banner", "-filters"], capture_output=True, timeout=5, creationflags=_NOWIN)
        out = (r.stdout + r.stderr).decode("utf-8", "replace")
        ok = " ddagrab " in out
    except Exception:
        ok = False
    _DDA_CACHE[ff] = ok
    return ok


def find_mac_screen_index(ff):
    """Auto-detect the primary screen capture index in FFmpeg avfoundation."""
    import re as _re
    try:
        r = subprocess.run(
            [ff, "-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", ""],
            capture_output=True, timeout=5,
        )
        out = (r.stdout + r.stderr).decode("utf-8", "replace")
        for line in out.splitlines():
            if "capture screen" in line.lower():
                m = _re.search(r"\[(\d+)\]", line)
                if m:
                    return m.group(1)
    except Exception:
        pass
    return "1"


def find_mac_audio_index(ff):
    """Find AVFoundation virtual loopback audio device index (BlackHole / Soundflower / Loopback)."""
    if sys.platform != "darwin" or not ff:
        return None
    try:
        r = subprocess.run(
            [ff, "-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", ""],
            capture_output=True, timeout=5,
        )
        out = (r.stdout + r.stderr).decode("utf-8", "replace")
        in_audio = False
        fallback = None
        for line in out.splitlines():
            if "AVFoundation audio devices" in line:
                in_audio = True
                continue
            if not in_audio:
                continue
            m = re.search(r"\[(\d+)\]\s+(.+)$", line)
            if not m:
                continue
            idx, name = m.group(1), m.group(2).lower()
            if "blackhole" in name:
                return idx
            if any(k in name for k in ("soundflower", "loopback", "vb-cable")) and fallback is None:
                fallback = idx
        return fallback
    except Exception:
        return None


def build_h264_cmd(ff, encoder, mon_rect, fps=60, bitrate_kbps=9000, max_width=1920):
    """Build ultra-low-latency fragmented MP4 (fMP4) H.264 capture command for Windows."""
    fps = max(15, min(int(fps), 60))
    br = max(1000, min(int(bitrate_kbps), 25000))
    mw = max(640, min(int(max_width), 2560))
    mw -= mw % 2
    w = int(mon_rect.get("width", 1920))
    h = int(mon_rect.get("height", 1080))
    w -= w % 2
    h -= h % 2
    ox = int(mon_rect.get("left", 0))
    oy = int(mon_rect.get("top", 0))

    if sys.platform == "darwin":
        scr_idx = find_mac_screen_index(ff)
        cmd = [
            ff, "-hide_banner", "-loglevel", "warning",
            "-probesize", "32", "-analyzeduration", "0",
            "-fflags", "nobuffer", "-flags", "low_delay",
            "-f", "avfoundation",
            "-capture_cursor", "1",
            "-pixel_format", "nv12",
            "-framerate", str(fps),
            "-i", f"{scr_idx}:none",
            "-an",
            "-sws_flags", "fast_bilinear",
            "-vf", f"scale=trunc(min(iw\\,{mw})/2)*2:-2",
        ]
    elif encoder == "h264_nvenc" and has_ddagrab(ff):
        # Zero-copy GPU Desktop Duplication (DXGI) directly into NVENC on modern Windows FFmpeg
        cmd = [
            ff, "-hide_banner", "-loglevel", "warning",
            "-f", "lavfi",
            "-i", f"ddagrab=output_idx=0:framerate={fps}:draw_mouse=1:video_size={w}x{h}:offset_x={ox}:offset_y={oy}",
            "-an",
            "-vf", f"hwdownload,format=bgra,scale=trunc(min(iw\\,{mw})/2)*2:-2",
        ]
    else:
        cmd = [
            ff, "-hide_banner", "-loglevel", "warning",
            "-probesize", "32", "-analyzeduration", "0",
            "-fflags", "nobuffer", "-flags", "low_delay",
            "-f", "gdigrab",
            "-framerate", str(fps),
            "-offset_x", str(ox),
            "-offset_y", str(oy),
            "-video_size", f"{w}x{h}",
            "-draw_mouse", "1",
            "-i", "desktop",
            "-an",
            "-sws_flags", "fast_bilinear",
            # Clamp oversized multi-monitor captures (e.g. 3840x1080) to max_width & even dimensions
            "-vf", f"scale=trunc(min(iw\\,{mw})/2)*2:-2",
        ]
    if encoder == "h264_videotoolbox":
        cmd += [
            "-c:v", "h264_videotoolbox", "-realtime", "1", "-allow_sw", "0", "-prio_speed", "1",
            "-b:v", f"{br}k", "-maxrate", f"{br}k", "-bufsize", f"{br}k",
            "-g", str(fps), "-bf", "0", "-pix_fmt", "yuv420p", "-profile:v", "main",
        ]
    elif encoder == "h264_nvenc":
        cmd += [
            "-c:v", "h264_nvenc", "-preset", "p1", "-tune", "ull", "-zerolatency", "1", "-forced-idr", "1", "-delay", "0",
            "-rc", "cbr", "-b:v", f"{br}k", "-maxrate", f"{br}k", "-bufsize", f"{br}k",
            "-g", str(fps), "-bf", "0", "-pix_fmt", "yuv420p", "-profile:v", "main",
        ]
    elif encoder == "h264_amf":
        cmd += [
            "-c:v", "h264_amf", "-usage", "ultralowlatency", "-quality", "speed",
            "-rc", "cbr", "-b:v", f"{br}k",
            "-g", str(fps), "-bf", "0", "-pix_fmt", "yuv420p", "-profile:v", "main",
        ]
    elif encoder == "h264_qsv":
        cmd += [
            "-c:v", "h264_qsv", "-preset", "veryfast",
            "-b:v", f"{br}k", "-g", str(fps), "-bf", "0", "-pix_fmt", "yuv420p", "-profile:v", "main",
        ]
    else:
        cmd += [
            "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
            "-b:v", f"{br}k", "-maxrate", f"{br}k", "-bufsize", f"{br}k",
            "-g", str(fps), "-bf", "0", "-pix_fmt", "yuv420p", "-profile:v", "main",
        ]

    cmd += [
        "-fflags", "nobuffer", "-flags", "low_delay", "-max_delay", "0", "-flush_packets", "1",
        "-f", "mp4",
        "-movflags", "frag_keyframe+empty_moov+default_base_moof",
        "-frag_duration", "16000",
        "pipe:1",
    ]
    return cmd


def _find_brew():
    brew = shutil.which("brew")
    if brew:
        return brew
    for c in ("/opt/homebrew/bin/brew", "/usr/local/bin/brew"):
        if os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return None


def is_blackhole_installed():
    """Fast check for BlackHole virtual audio driver on macOS."""
    if sys.platform != "darwin":
        return False
    for p in (
        "/Library/Audio/Plug-Ins/HAL/BlackHole2ch.driver",
        "/Library/Audio/Plug-Ins/HAL/BlackHole16ch.driver",
    ):
        if os.path.isdir(p):
            return True
    ff = find_ffmpeg()
    return bool(ff and find_mac_audio_index(ff) is not None)


def install_blackhole():
    """Install BlackHole 2ch via Homebrew on macOS. Returns (ok, message)."""
    if sys.platform != "darwin":
        return False, "not_mac"
    if is_blackhole_installed():
        return True, "BlackHole مثبّت مسبقاً ✓"
    brew = _find_brew()
    if not brew:
        return False, "brew_missing"
    try:
        r = subprocess.run([brew, "install", "blackhole-2ch"], capture_output=True, timeout=300)
        if r.returncode == 0 or is_blackhole_installed():
            return True, "تم تثبيت BlackHole 2ch بنجاح!"
        return False, (r.stderr or r.stdout).decode("utf-8", "replace")[-300:]
    except Exception as e:
        return False, str(e)


def install_ffmpeg():
    """Install FFmpeg on Windows (winget) or macOS (Homebrew). Returns (ok, message)."""
    if sys.platform == "darwin":
        brew = _find_brew()
        if not brew:
            return False, "brew_missing"
        try:
            r = subprocess.run([brew, "install", "ffmpeg"], capture_output=True, timeout=300)
            if r.returncode == 0 or find_ffmpeg():
                return True, "تم تثبيت FFmpeg بنجاح"
            return False, (r.stderr or r.stdout).decode("utf-8", "replace")[-300:]
        except Exception as e:
            return False, str(e)
    wg = shutil.which("winget")
    if not wg:
        return False, "winget_missing"
    try:
        r = subprocess.run(
            [wg, "install", "--id", "Gyan.FFmpeg", "-e",
             "--accept-package-agreements", "--accept-source-agreements"],
            capture_output=True, timeout=300, creationflags=_NOWIN,
        )
        if r.returncode == 0 or find_ffmpeg():
            return True, "تم تثبيت FFmpeg بنجاح"
        out = (r.stdout + r.stderr).decode("utf-8", "replace").strip()
        return False, out[-300:] or f"exit {r.returncode}"
    except Exception as e:
        return False, str(e)


def find_app_browser():
    """Find Edge/Chrome executable to launch PC Remote Viewer in frameless App Mode."""
    for name in ("msedge", "chrome", "chromium"):
        p = shutil.which(name)
        if p:
            return p
    if sys.platform == "win32":
        for c in (
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ):
            if os.path.exists(c):
                return c
    return None
