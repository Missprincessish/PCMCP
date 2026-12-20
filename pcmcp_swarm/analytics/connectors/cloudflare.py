"""Owner-side reader for PCMCP's own usage reports stored on PCMCP's own Cloudflare Worker + D1 (blueprint BP-1.8 §5.4).

Reads ONLY the Worker's private stats (GET /v1/stats?range=90&hide_ci=1) with the owner's dashboard key, which lives in the
owner's macOS Keychain (service pcmcp-analytics-dash, account angie) and is sent only as the X-Dash-Key header, never in a URL.
The Worker already leaves out test installs (proof-script IDs, copies installed from a local file or source folder) and build
robots. Each day becomes a daily sample keyed by day, so re-collecting never double counts, and the local copy is exempt from
the 90 day sample pruning (see store.prune). Counts are installs that sent a report, not people and not downloads.
"""
from __future__ import annotations

import re
import urllib.parse

from . import Connector, ConnectorError, make_sample, register
from ._http import get_json

DEFAULT_BASE = "https://pcmcp-analytics.missprincessishangie.workers.dev"
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
M_ACTIVE, M_RETURN, M_NEW = "cloudflare.active_installs_daily", "cloudflare.returning_installs_daily", "cloudflare.new_installs_daily"
M_TOTAL = "cloudflare.installs_total"


@register
class Cloudflare(Connector):
    type_id = "cloudflare"
    title = "PCMCP usage reports (your own Cloudflare server)"
    auth = "token"
    default_host = "pcmcp-analytics.missprincessishangie.workers.dev"

    def metrics(self, conn):
        return [
            {"name": M_ACTIVE, "unit": "installs", "kind": "gauge", "description": "Installs that reported use on a UTC day (reporting installs only, not people, not downloads)"},
            {"name": M_RETURN, "unit": "installs", "kind": "gauge", "description": "Of those, installs that had also reported on an earlier day (since reporting began)"},
            {"name": M_NEW, "unit": "installs", "kind": "gauge", "description": "Of those, installs reporting for the first time that day"},
            {"name": M_TOTAL, "unit": "installs", "kind": "gauge", "description": "Different installs that have ever reported (test installs excluded)"},
        ]

    def default_metrics(self):
        return [M_ACTIVE, M_RETURN, M_NEW, M_TOTAL]

    def validate(self, params):
        base = str(params.get("api_base", DEFAULT_BASE))
        u = urllib.parse.urlparse(base)
        if not (u.scheme == "https" or (u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost"))) or u.path not in ("", "/"):
            raise ConnectorError("params.api_base must be the server's https:// address (no path)")

    def collect(self, conn, selected, ctx):
        if not ctx.get("secret"):
            raise ConnectorError("needs your dashboard key (run: pcmcp analytics dashboard-key). Not connected")
        base = (conn.get("params") or {}).get("api_base", DEFAULT_BASE).rstrip("/")
        d = get_json(base + "/v1/stats?range=90&hide_ci=1", {"X-Dash-Key": ctx["secret"]})
        days = d.get("days") if isinstance(d, dict) else None
        if not isinstance(days, list) or not isinstance(d.get("total_installs"), int) or not _DAY.match(str(d.get("generated_at", ""))[:10]):
            raise ConnectorError("unexpected answer from the usage-report server (no days list)")
        out = []
        if M_TOTAL in selected:
            today = str(d["generated_at"])[:10]                  # keyed by day: a re-read the same day replaces it
            out.append(make_sample(conn["id"], "cloudflare", M_TOTAL, d["total_installs"], "installs", "gauge", {"day": today},
                                   ts=today + "T00:00:00.000000Z"))
        for row in days:
            if not (isinstance(row, dict) and _DAY.match(str(row.get("day", ""))) and all(isinstance(row.get(k), int) for k in ("active", "new", "returning"))):
                continue
            day = row["day"]
            vals = {M_ACTIVE: row["active"], M_NEW: row["new"], M_RETURN: row["returning"]}
            for m, v in vals.items():
                if m in selected:
                    out.append(make_sample(conn["id"], "cloudflare", m, v, "installs", "gauge", {"day": day}, ts=day + "T00:00:00.000000Z"))
        return out
