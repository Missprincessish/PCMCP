"""PyPI download counts for one of the owner's packages, from pypistats.org (public, no account or key).

Reads: GET /api/packages/<name>/overall?mirrors=true|false. Each daily row becomes a sample stamped at
that day (UTC), so re-collecting never double counts: rows are keyed by day.
pypistats keeps about 180 days, so keeping our own copy is what preserves long history.
"""
from __future__ import annotations

import re

from . import Connector, ConnectorError, make_sample, register
from ._http import get_json

_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


@register
class PyPI(Connector):
    type_id = "pypi"
    title = "PyPI downloads (pypistats.org)"
    auth = "none"

    def metrics(self, conn):
        return [
            {"name": "pypi.downloads_daily_with_mirrors", "unit": "downloads", "kind": "gauge",
             "description": "Downloads per UTC day including mirrors (the headline count)"},
            {"name": "pypi.downloads_daily_without_mirrors", "unit": "downloads", "kind": "gauge",
             "description": "Downloads per UTC day excluding mirrors"},
        ]

    def validate(self, params):
        if not _NAME.match(params.get("package", "")):
            raise ConnectorError("params.package must be a PyPI package name")

    def collect(self, conn, selected, ctx):
        base = conn["params"].get("api_base", "https://pypistats.org").rstrip("/")
        pkg = conn["params"]["package"]
        out = []
        for metric, flag in (("pypi.downloads_daily_with_mirrors", "true"), ("pypi.downloads_daily_without_mirrors", "false")):
            if metric not in selected:
                continue
            d = get_json(f"{base}/api/packages/{pkg}/overall?mirrors={flag}")
            rows = d.get("data", [])
            if not isinstance(rows, list):
                raise ConnectorError("unexpected PyPI response: 'data' is not a list")
            for row in rows:
                if not isinstance(row, dict):
                    raise ConnectorError(f"unexpected PyPI response row: expected dict, got {type(row).__name__}")
                cat = row.get("category")
                if cat not in ("with_mirrors", "without_mirrors"):
                    continue
                day = row.get("date")
                if not isinstance(day, str) or not day:
                    raise ConnectorError("unexpected PyPI response row: invalid 'date'")
                if "downloads" not in row:
                    raise ConnectorError("unexpected PyPI response row: missing 'downloads'")
                out.append(make_sample(conn["id"], "pypi", metric, row["downloads"], "downloads", "gauge",
                                       {"package": pkg, "day": day}, ts=day + "T00:00:00.000000Z"))
        return out
