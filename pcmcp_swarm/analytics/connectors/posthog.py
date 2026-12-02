"""Owner-side reader for PCMCP's own usage reports stored in the owner's PostHog project.

Reads ONLY aggregates derived from PCMCP's own two event names (pcmcp_first_report, pcmcp_active_day): which random install
IDs reported on which UTC day, minus test installs (proof-script IDs, and IDs whose first report says the copy was
installed from a local file or source folder). It asks PostHog's query API (POST /api/projects/<id>/query/, HogQL) with the OWNER's personal API key,
which is stored on the owner's computer (secret reference: env/keychain) and is never part of the package or the UI.
Each result becomes a daily sample keyed by day, so re-collecting never double counts, and the local copy is exempt from
the 90 day sample pruning (see store.prune). Counts are installs that sent a report, not people and not downloads.
Docs: https://posthog.com/docs/api/queries (100 rows by default, up to 50k with LIMIT).
"""
from __future__ import annotations

import re

from . import Connector, ConnectorError, make_sample, register
from ._http import post_json

_ID = re.compile(r"^([0-9]{1,12}|@current)$")
_EVENT = re.compile(r"^[a-z][a-z0-9_]{0,60}$")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}")
_PREFIX = re.compile(r"^[a-z0-9_-]{1,40}$")
M_ACTIVE, M_RETURN, M_NEW = "posthog.active_installs_daily", "posthog.returning_installs_daily", "posthog.new_installs_daily"
M_TOTAL = "posthog.installs_total"


@register
class PostHog(Connector):
    type_id = "posthog"
    title = "PCMCP usage reports (your PostHog project)"
    auth = "token"
    default_host = "us.posthog.com"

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
        if not _ID.match(str(params.get("project_id", ""))):
            raise ConnectorError("params.project_id must be your PostHog project number (or @current for the project your key is limited to)")
        if not _EVENT.match(str(params.get("event", "pcmcp_active_day"))):
            raise ConnectorError("params.event must be a simple event name")
        if not _PREFIX.match(str(params.get("exclude_prefix", "pcmcp-proof-"))):
            raise ConnectorError("params.exclude_prefix must be a short lowercase prefix")

    def collect(self, conn, selected, ctx):
        if not ctx.get("secret"):
            raise ConnectorError("needs your PostHog personal API key (query read). Not connected")
        p = conn["params"]
        base = p.get("api_base", "https://us.posthog.com").rstrip("/")
        evs = [p["event"]] if p.get("event") else ["pcmcp_active_day", "pcmcp_first_report"]
        xp = p.get("exclude_prefix", "pcmcp-proof-")      # test events from the proof script never count as installs
        if not _PREFIX.match(str(xp)) or not all(_EVENT.match(str(e)) for e in evs):
            raise ConnectorError("bad connector params")
        ev_list = ", ".join(f"'{e}'" for e in evs)
        # Test installs never count: proof-script IDs (prefix), and copies run from a source folder or local file
        # (install_source local_editable / local_file / not_installed_or_unreadable, sent in the first report): those are
        # developers' own test copies, not people who installed PCMCP from PyPI.
        q = ("select distinct_id, toString(toDate(timestamp)) as d from events "
             f"where event in ({ev_list}) and not startsWith(distinct_id, '{xp}') "
             "and distinct_id not in (select distinct_id from events where event = 'pcmcp_first_report' "
             "and properties.install_source in ('local_editable', 'local_file', 'not_installed_or_unreadable')) "
             "group by distinct_id, d order by d limit 50000")
        d = post_json(f"{base}/api/projects/{p['project_id']}/query/", {"query": {"kind": "HogQLQuery", "query": q}},
                      {"Authorization": "Bearer " + ctx["secret"]})
        rows = d.get("results")
        if not isinstance(rows, list):
            raise ConnectorError("unexpected PostHog response (no results list)")
        if len(rows) >= 50000:
            raise ConnectorError("more than 50000 install-days; not storing a short count")
        seen_first, per_day = {}, {}
        for r in rows:
            if not (isinstance(r, list) and len(r) >= 2 and isinstance(r[0], str) and isinstance(r[1], str) and _DAY.match(r[1])):
                continue
            day = r[1][:10]
            per_day.setdefault(day, set()).add(r[0])
            if r[0] not in seen_first or day < seen_first[r[0]]:
                seen_first[r[0]] = day
        out = []
        if not per_day:        # the query worked and found no real installs: say 0 for today (UTC), not "Not connected"
            from datetime import datetime, timezone
            per_day[datetime.now(timezone.utc).strftime("%Y-%m-%d")] = set()
        if M_TOTAL in selected:
            from datetime import datetime, timezone
            today = datetime.now(timezone.utc).strftime("%Y-%m-%d")       # keyed by day: a re-read the same day replaces it
            out.append(make_sample(conn["id"], "posthog", M_TOTAL, len(seen_first), "installs", "gauge", {"day": today}, ts=today + "T00:00:00.000000Z"))
        for day in sorted(per_day):
            ids = per_day[day]
            new = sum(1 for i in ids if seen_first[i] == day)
            vals = {M_ACTIVE: len(ids), M_NEW: new, M_RETURN: len(ids) - new}
            for m, v in vals.items():
                if m in selected:
                    out.append(make_sample(conn["id"], "posthog", m, v, "installs", "gauge", {"day": day}, ts=day + "T00:00:00.000000Z"))
        return out
