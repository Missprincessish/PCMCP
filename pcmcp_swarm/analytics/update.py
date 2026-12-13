"""Is a newer PCMCP out? One read-only GET of PyPI's public JSON for the 'pcmcp' package.

What leaves this computer: an ordinary HTTPS request to pypi.org (so PyPI sees this computer's IP address and the
'pcmcp-analytics' user agent). No install id, no version, no connection or metric data is put in the request.
PCMCP_UPDATE_URL (tests only) points the check at another https:// or loopback address instead of pypi.org.
It only runs when the dashboard asks (the dashboard asks once when it opens, and not at all when the owner turns
the check off in Settings). The answer is kept in memory for six hours so repeated opens do not repeat the request."""
from __future__ import annotations

import re
import threading
import time

from .connectors import ConnectorError
from .connectors._http import get_json

PYPI_URL = "https://pypi.org/pypi/pcmcp/json"
NOTES_URL = "https://github.com/Missprincessish/PCMCP/releases/tag/v{v}"
TTL = 6 * 3600
_fetch = get_json            # tests replace this; production always uses the https-only helper
_cache: dict = {}
_lock = threading.Lock()


def parse(v: str):
    """'1.4.10' -> (1, 4, 10). Anything with a pre-release or odd suffix is not offered as an update."""
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", str(v or "").strip())
    return tuple(int(x) for x in m.groups()) if m else None


def check(current: str, now=time.time) -> dict:
    with _lock:
        hit = _cache.get("v")
        if hit and now() - hit[0] < TTL:
            latest, at = hit[1], hit[2]
        else:
            try:
                import os
                # PCMCP_UPDATE_URL: test hook (https or loopback only, enforced by the fetch helper)
                data = _fetch(os.environ.get("PCMCP_UPDATE_URL") or PYPI_URL, timeout=8)
                latest = str(((data or {}).get("info") or {}).get("version") or "")
            except ConnectorError as e:
                return {"current": current, "latest": None, "newer": False, "error": str(e)}
            at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now()))
            _cache["v"] = (now(), latest, at)
    c, l = parse(current), parse(latest)
    newer = bool(c and l and l > c)
    return {"current": current, "latest": latest or None, "newer": newer, "checked_at": at,
            "notes_url": NOTES_URL.format(v=latest) if newer else None}


def apply(current: str, run=None, refresh_run=None, platform: str | None = None, app_bundle=None) -> dict:
    """One-click update: install the newest PCMCP from PyPI into THIS Python (the one running the dashboard).
    Only the 'pcmcp' package at the exact version PyPI just reported is requested. Returns what happened, with
    pip's last lines on failure so the page can show the real reason."""
    import subprocess
    import sys
    from pathlib import Path
    _cache.pop("v", None)
    info = check(current)
    if info.get("error"):
        return {"installed": False, "error": "could not ask pypi.org for the newest version: " + info["error"]}
    if not info.get("newer"):
        return {"installed": False, "up_to_date": True, "current": current, "latest": info.get("latest")}
    latest = info["latest"]
    cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--upgrade", f"pcmcp=={latest}"]
    custom_run = run is not None
    run = run or (lambda c: subprocess.run(c, capture_output=True, text=True, timeout=600))
    try:
        r = run(cmd)
    except (OSError, subprocess.SubprocessError) as e:
        return {"installed": False, "error": f"could not run pip: {e}"}
    full = ((r.stdout or "") + (r.stderr or "")).strip()
    tail = "\n".join(full.splitlines()[-8:])
    if r.returncode != 0:
        hint = (" This Python is managed by another tool; update with that tool (for example: pipx upgrade pcmcp)."
                if "externally-managed" in full else "")
        return {"installed": False, "error": "pip could not install the update." + hint, "detail": tail}
    result = {"installed": True, "from": current, "to": latest, "restarting": True, "detail": tail, "app_refreshed": False}
    target_platform = platform if platform is not None else sys.platform
    bundle = Path(app_bundle) if app_bundle is not None else (Path.home() / "Applications" / "PCMCP.app")
    if target_platform == "darwin" and bundle.exists() and (refresh_run is not None or not custom_run):
        refresh_exec = refresh_run or (lambda c: subprocess.run(c, capture_output=True, text=True, timeout=120))
        refresh_cmd = [sys.executable, "-m", "pcmcp_swarm", "app", "--refresh-only"]
        try:
            rr = refresh_exec(refresh_cmd)
            if rr.returncode == 0:
                result["app_refreshed"] = True
            else:
                msg = ((rr.stderr or "") + "\n" + (rr.stdout or "")).strip()
                result["app_refresh_warning"] = (msg.splitlines()[-1] if msg else "PCMCP.app refresh exited with an error.")[-300:]
        except (OSError, subprocess.SubprocessError) as e:
            result["app_refresh_warning"] = f"could not refresh PCMCP.app: {e}"
    return result
