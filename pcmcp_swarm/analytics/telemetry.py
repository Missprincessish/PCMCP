"""Opt-in usage telemetry: LOCAL PREVIEW AND VALIDATION ONLY in this build.

There is no sender and no destination. This module builds the exact payload that WOULD be shared if the owner
consents to specific metrics and a destination is later approved, and it rejects anything outside the allowlist.
Off by default, per-metric consent (all false by default). Local data still carries risk (it sits on disk); the
point of the allowlist is that nothing about the owner's files, accounts or watches ever enters a payload.
"""
from __future__ import annotations

import platform
import re
import secrets

from ..util import atomic_write_json, now_iso, read_json

# metric name -> what it is. These are the ONLY keys a payload may contain.
ALLOWED = {
    "pcmcp_version": "PCMCP version string",
    "os_family": "Darwin, Linux or Windows only",
    "feature_counters": "counts of how often a feature was used, e.g. {'analytics_collect': 3}",
    "success_error_counts": "{'ok': n, 'error': n} totals",
    "install_token": "random rotating pseudonymous token (pseudonymous, NOT anonymous)",
}
_COUNTER_KEY = re.compile(r"^[a-z][a-z0-9_]{0,40}$")


class TelemetryRefused(ValueError):
    pass


def validate_payload(payload: dict) -> dict:
    """Raise TelemetryRefused for any key, shape or value outside the allowlist."""
    for k in payload:
        if k not in ALLOWED:
            raise TelemetryRefused(f"field {k!r} is not on the allowlist")
    if "os_family" in payload and payload["os_family"] not in ("Darwin", "Linux", "Windows"):
        raise TelemetryRefused("os_family must be Darwin, Linux or Windows")
    if "pcmcp_version" in payload and not re.match(r"^[0-9]+(\.[0-9]+){1,3}([a-z0-9.+-]*)?$", str(payload["pcmcp_version"])):
        raise TelemetryRefused("pcmcp_version must look like 1.2.3")
    for name in ("feature_counters", "success_error_counts"):
        for key, v in (payload.get(name) or {}).items():
            if not _COUNTER_KEY.match(str(key)) or isinstance(v, bool) or not isinstance(v, int) or v < 0:
                raise TelemetryRefused(f"{name}: keys must be simple names and values non-negative integers")
    if "install_token" in payload and not re.match(r"^[0-9a-f]{32}$", str(payload["install_token"])):
        raise TelemetryRefused("install_token must be 32 random hex characters")
    return payload


def install_token(paths) -> str:
    p = paths["analytics"] / "install_token.json"
    d = read_json(p)
    if not d:
        d = {"install_token": secrets.token_hex(16), "created_at": now_iso()}
        atomic_write_json(p, d)
    return d["install_token"]


def rotate_install_token(paths) -> str:
    (paths["analytics"] / "install_token.json").unlink(missing_ok=True)
    return install_token(paths)


def consent(cfg) -> dict:
    t = (cfg.get("analytics") or {}).get("telemetry") or {}
    c = t.get("consent") or {}
    return {"enabled": bool(t.get("enabled")), "metrics": {k: bool(c.get(k)) for k in ALLOWED}}


def preview(cfg, paths, engine, version="unknown") -> dict:
    cs = consent(cfg)
    payload = {}
    if cs["enabled"]:
        if cs["metrics"]["pcmcp_version"]:
            payload["pcmcp_version"] = version
        if cs["metrics"]["os_family"]:
            payload["os_family"] = platform.system()
        if cs["metrics"]["install_token"]:
            payload["install_token"] = install_token(paths)
        if cs["metrics"]["feature_counters"]:
            payload["feature_counters"] = {"analytics_connections": len(engine.list())}
        if cs["metrics"]["success_error_counts"]:
            ok = sum(1 for c in engine.list() if (c["last_status"] or "").startswith("ok"))
            payload["success_error_counts"] = {"ok": ok, "error": sum(1 for c in engine.list() if (c["last_status"] or "").startswith("error"))}
        validate_payload(payload)
    return {"schema": "pcmcp.telemetry_preview", "schema_version": 1, "enabled": cs["enabled"], "consent": cs["metrics"],
            "destination": None, "would_send": False,
            "note": "This build has no sender and no destination. Nothing is transmitted.", "payload": payload}
