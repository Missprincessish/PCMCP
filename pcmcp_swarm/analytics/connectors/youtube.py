"""YouTube channel public statistics (subscribers, views, videos).

Reads: GET /youtube/v3/channels?part=statistics&id=<channel id>&key=<owner's API key>.
Public statistics only. Private YouTube Analytics (watch time, demographics) needs the owner's OAuth and is
reached through an MCP-server connection instead (see mcp_client presets).
"""
from __future__ import annotations

import re
import urllib.parse

from . import Connector, ConnectorError, make_sample, register
from ._http import get_json


@register
class YouTube(Connector):
    type_id = "youtube"
    title = "YouTube channel public stats"
    auth = "api_key"
    default_host = "www.googleapis.com"

    def metrics(self, conn):
        return [{"name": "youtube.subscribers", "unit": "subscribers", "kind": "gauge", "description": "Public subscriber count (hidden counts are skipped)", "requires_secret": True},
                {"name": "youtube.views_total", "unit": "views", "kind": "counter", "description": "Lifetime channel views", "requires_secret": True},
                {"name": "youtube.videos", "unit": "videos", "kind": "gauge", "description": "Public video count", "requires_secret": True}]

    def validate(self, params):
        if not re.match(r"^UC[A-Za-z0-9_-]{20,24}$", params.get("channel_id", "")):
            raise ConnectorError("params.channel_id must be a channel ID starting with UC")

    def collect(self, conn, selected, ctx):
        if not ctx.get("secret"):
            raise ConnectorError("a YouTube Data API key is required (your own, from your Google Cloud project)")
        base = conn["params"].get("api_base", "https://www.googleapis.com").rstrip("/")
        q = urllib.parse.urlencode({"part": "statistics", "id": conn["params"]["channel_id"], "key": ctx["secret"]})
        d = get_json(f"{base}/youtube/v3/channels?{q}")
        items = d.get("items") or []
        if not items:
            raise ConnectorError("channel not found")
        st = items[0].get("statistics", {})
        m = {"youtube.subscribers": ("subscriberCount", "subscribers", "gauge"), "youtube.views_total": ("viewCount", "views", "counter"),
             "youtube.videos": ("videoCount", "videos", "gauge")}
        out = []
        for name, (key, unit, kind) in m.items():
            if name in selected and key in st and not (key == "subscriberCount" and st.get("hiddenSubscriberCount")):
                out.append(make_sample(conn["id"], "youtube", name, int(st[key]), unit, kind, {"channel": conn["params"]["channel_id"]}))
        return out
