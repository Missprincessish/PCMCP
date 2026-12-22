"""Is a newer PCMCP out? One read-only GET of PyPI's public JSON for the 'pcmcp' package.

What leaves this computer: an ordinary HTTPS request to pypi.org (so PyPI sees this computer's IP address and the
'pcmcp-analytics' user agent). No install id, no version, no connection or metric data is put in the request.
PCMCP_UPDATE_URL (tests only) points the check at another https:// or loopback address instead of pypi.org.
It only runs when the dashboard asks (the dashboard asks once when it opens, and not at all when the owner turns
the check off in Settings). The answer is kept in memory for six hours so repeated opens do not repeat the request."""
from __future__ import annotations

import importlib.util
import re
import shutil
import subprocess
import sys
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
_UNSET = object()


def _is_uvx_cache(path: str) -> bool:
    """True when path points inside an ephemeral uvx cache (.../uv/.../archive-v0/...)."""
    parts = [p for p in re.split(r"[/\\]+", str(path or "").lower()) if p]
    try:
        uv_idx = parts.index("uv")
    except ValueError:
        return False
    return "archive-v0" in parts[uv_idx + 1:]


def _detect_installer(
    latest: str,
    *,
    executable: str | None = None,
    prefix: str | None = None,
    has_pip: bool | None = None,
    uv_path: object = _UNSET,
) -> tuple[list[str] | None, str | None, str | None]:
    """Choose how to upgrade PCMCP in this Python environment, or explain why in-place upgrade cannot run."""
    exe = sys.executable if executable is None else executable
    pref = sys.prefix if prefix is None else prefix
    if _is_uvx_cache(exe) or _is_uvx_cache(pref):
        return (
            None,
            None,
            f"PCMCP is running from a temporary uvx cache and cannot be updated in place. "
            f"Restart with: uvx --refresh pcmcp=={latest}",
        )
    pip_ok = (importlib.util.find_spec("pip") is not None) if has_pip is None else bool(has_pip)
    if pip_ok:
        return (
            [exe, "-m", "pip", "install", "--disable-pip-version-check", "--upgrade", f"pcmcp=={latest}"],
            "pip",
            None,
        )
    uv = shutil.which("uv") if uv_path is _UNSET else uv_path
    if uv:
        return (
            [str(uv), "pip", "install", "--python", exe, "--upgrade", f"pcmcp=={latest}"],
            "uv",
            None,
        )
    return (
        None,
        None,
        f"This Python environment does not have pip or uv available. "
        f"Update with uv (uv pip install --python {exe} --upgrade pcmcp=={latest} or uv tool upgrade pcmcp) "
        f"or bootstrap pip with: {exe} -m ensurepip --upgrade.",
    )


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


def apply(
    current: str,
    run=None,
    *,
    executable: str | None = None,
    prefix: str | None = None,
    has_pip: bool | None = None,
    uv_path: object = _UNSET,
) -> dict:
    """One-click update: install the newest PCMCP from PyPI into THIS Python (the one running the dashboard).
    Only the 'pcmcp' package at the exact version PyPI just reported is requested. Returns what happened, with
    installer output's last lines on failure so the page can show the real reason."""
    _cache.pop("v", None)
    info = check(current)
    if info.get("error"):
        return {"installed": False, "error": "could not ask pypi.org for the newest version: " + info["error"]}
    if not info.get("newer"):
        return {"installed": False, "up_to_date": True, "current": current, "latest": info.get("latest")}
    latest = info["latest"]
    exe = sys.executable if executable is None else executable
    cmd, tool, err = _detect_installer(
        latest,
        executable=exe,
        prefix=prefix,
        has_pip=has_pip,
        uv_path=uv_path,
    )
    if err or not cmd:
        return {"installed": False, "error": err or "could not determine how to update this Python environment."}
    run = run or (lambda c: subprocess.run(c, capture_output=True, text=True, timeout=600))
    try:
        r = run(cmd)
    except (OSError, subprocess.SubprocessError) as e:
        return {"installed": False, "error": f"could not run {tool}: {e}"}
    full = ((r.stdout or "") + (r.stderr or "")).strip()
    tail = "\n".join(full.splitlines()[-8:])
    if r.returncode != 0:
        low = full.lower()
        if "no module named pip" in low:
            hint = (
                " This Python environment does not include pip; update with your installer "
                "(for example: uv tool upgrade pcmcp or pipx upgrade pcmcp) "
                f"or bootstrap pip with: {exe} -m ensurepip --upgrade."
            )
        elif "externally-managed" in low:
            hint = (
                " This Python is managed by another tool; update with that tool "
                "(for example: uv tool upgrade pcmcp or pipx upgrade pcmcp)."
            )
        else:
            hint = ""
        return {"installed": False, "error": f"{tool} could not install the update." + hint, "detail": tail}
    return {"installed": True, "from": current, "to": latest, "restarting": True, "detail": tail}
