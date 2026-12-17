"""Tiny read-only JSON GET helper (urllib). HTTPS only unless the host is loopback (used by tests)."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

from . import ConnectorError

MAX_BYTES = 2_000_000


def _reason(e) -> str:
    """The service's own error message (e.g. 'Invalid OAuth access token'), so the owner sees the real reason."""
    try:
        j = json.loads(e.read(20000) or b"{}")
    except Exception:
        return ""
    err = j.get("error") if isinstance(j, dict) else None
    msg = (err.get("message") or err.get("error_user_msg") or err.get("code")) if isinstance(err, dict) else (err if isinstance(err, str) else None)
    msg = msg or (j.get("detail") or j.get("message") or j.get("errors") if isinstance(j, dict) else None)
    return (": " + str(msg)[:200]) if msg else ""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow redirects: a redirect could forward the Authorization header to another host."""
    def redirect_request(self, *a, **k):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _parse_json(raw: bytes, expect):
    try:
        data = json.loads(raw)
    except ValueError:
        raise ConnectorError("response was not JSON") from None
    if expect is not None and not isinstance(data, expect):
        want = expect.__name__ if isinstance(expect, type) else str(expect)
        raise ConnectorError(f"unexpected JSON response type: expected {want}, got {type(data).__name__}")
    return data


def get_json(url: str, headers: dict | None = None, timeout: int = 20, expect=dict):
    u = urllib.parse.urlparse(url)
    if u.scheme != "https" and not (u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost")):
        raise ConnectorError("only https:// URLs are allowed (http:// only for localhost)")
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "pcmcp-analytics", **(headers or {})})
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            raw = r.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        if 300 <= e.code < 400:
            raise ConnectorError(f"{u.hostname} answered with a redirect (HTTP {e.code}); redirects are not followed, point api_base at the final host") from None
        raise ConnectorError(f"HTTP {e.code} from {u.hostname}{u.path}{_reason(e)}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise ConnectorError(f"could not reach {u.hostname}: {type(e).__name__}") from None
    if len(raw) > MAX_BYTES:
        raise ConnectorError("response too large")
    return _parse_json(raw, expect)


def post_json(url: str, body: dict, headers: dict | None = None, timeout: int = 30, expect=dict):
    """Tiny JSON POST helper with the same rules as get_json (https only, no redirects, size cap)."""
    u = urllib.parse.urlparse(url)
    if u.scheme != "https" and not (u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost")):
        raise ConnectorError("only https:// URLs are allowed (http:// only for localhost)")
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Accept": "application/json", "Content-Type": "application/json", "User-Agent": "pcmcp-analytics", **(headers or {})})
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            raw = r.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        raise ConnectorError(f"HTTP {e.code} from {u.hostname}{u.path}{_reason(e)}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise ConnectorError(f"could not reach {u.hostname}: {type(e).__name__}") from None
    if len(raw) > MAX_BYTES:
        raise ConnectorError("response too large")
    return _parse_json(raw, expect)
