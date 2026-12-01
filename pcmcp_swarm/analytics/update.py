"""Is a newer PCMCP out? One read-only GET of PyPI's public JSON for the 'pcmcp' package.

What leaves this computer: an ordinary HTTPS request to pypi.org (so PyPI sees this computer's IP address and the
'pcmcp-analytics' user agent). No install id, no version, no connection or metric data is put in the request.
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
                data = _fetch(PYPI_URL, timeout=8)
                latest = str(((data or {}).get("info") or {}).get("version") or "")
            except ConnectorError as e:
                return {"current": current, "latest": None, "newer": False, "error": str(e)}
            at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now()))
            _cache["v"] = (now(), latest, at)
    c, l = parse(current), parse(latest)
    newer = bool(c and l and l > c)
    return {"current": current, "latest": latest or None, "newer": newer, "checked_at": at,
            "notes_url": NOTES_URL.format(v=latest) if newer else None}
