"""Optional update checker supporting GitHub Releases API and custom JSON manifests."""
import json
import re
import urllib.request

_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def _ver_tuple(v):
    out = []
    for part in str(v).strip().lstrip("vV").split("."):
        m = re.match(r"^(\d+)", part)
        out.append(int(m.group(1)) if m else 0)
    while len(out) > 1 and out[-1] == 0:
        out.pop()
    return tuple(out)


def check_github(current_version, github_repo, timeout=6):
    repo = (github_repo or "").strip().strip("/")
    if not repo:
        return {"ok": True, "enabled": False, "has_update": False, "current": current_version}
    if not _REPO_RE.match(repo):
        return {"ok": False, "enabled": True, "error": "invalid github_repo format (use owner/repo)", "current": current_version}
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": f"PCRemote/{current_version}",
                "Accept": "application/vnd.github+json",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
        latest = str(data.get("tag_name") or current_version)
        dl_url = str(data.get("html_url") or f"https://github.com/{repo}/releases/latest")
        assets = data.get("assets") or []
        for a in assets:
            name = str(a.get("name", "")).lower()
            if name.endswith(".exe") or name.endswith(".zip"):
                dl_url = str(a.get("browser_download_url") or dl_url)
                break
        return {
            "ok": True,
            "enabled": True,
            "source": "github",
            "current": current_version,
            "latest": latest.lstrip("vV"),
            "has_update": _ver_tuple(latest) > _ver_tuple(current_version),
            "url": dl_url,
            "page_url": str(data.get("html_url") or f"https://github.com/{repo}/releases/latest"),
            "notes": str(data.get("body") or "")[:600],
        }
    except Exception as e:
        return {"ok": False, "enabled": True, "source": "github", "error": str(e), "current": current_version}


def check_for_update(current_version, update_url="", github_repo="", timeout=6):
    repo = (github_repo or "").strip()
    if repo:
        return check_github(current_version, repo, timeout=timeout)
    url = (update_url or "").strip()
    if not url:
        return {"ok": True, "enabled": False, "has_update": False, "current": current_version}
    if not url.lower().startswith(("https://", "http://")):
        return {"ok": False, "enabled": True, "error": "invalid update_url scheme", "current": current_version}
    try:
        req = urllib.request.Request(url, headers={"User-Agent": f"PCRemote/{current_version}"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
        latest = str(data.get("version", current_version))
        return {
            "ok": True,
            "enabled": True,
            "source": "custom",
            "current": current_version,
            "latest": latest,
            "has_update": _ver_tuple(latest) > _ver_tuple(current_version),
            "url": str(data.get("url", "")),
            "sha256": str(data.get("sha256", "")),
            "notes": str(data.get("notes", "")),
        }
    except Exception as e:
        return {"ok": False, "enabled": True, "source": "custom", "error": str(e), "current": current_version}
