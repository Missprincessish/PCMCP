"""More of the owner's own accounts (1.5.0). Same rules as social.py: the owner's OWN key, typed on this computer's local key
page, stored privately, sent only to that service's one host; read-only; tested against recorded responses
(tests/test_social_connectors.py), the first live read is the owner's. Only services whose official APIs let an account
owner read their own numbers with their own token are here. (X/Twitter needs a paid API plan; LinkedIn and Google Ads need
partner approval; for those, use the CSV import.)

  facebook_page  Facebook Page (Graph API, page token)       GET graph.facebook.com/v21.0/<page id>?fields=followers_count,fan_count
  threads        Threads (Threads API, user token)            GET graph.threads.net/v1.0/me/threads_insights
  pinterest      Pinterest (API v5, user token)               GET api.pinterest.com/v5/user_account
  shopify        Shopify store (Admin API access token)       GET <shop>.myshopify.com/admin/api/2026-10/orders.json
  gumroad        Gumroad (access token)                       GET api.gumroad.com/v2/sales
  plausible      Plausible website analytics (API key)        GET plausible.io/api/v1/stats/timeseries
  mailchimp      Mailchimp email lists (API key)              GET <dc>.api.mailchimp.com/3.0/lists
"""
from __future__ import annotations

import base64
import re
import time
import urllib.parse
from datetime import datetime, timezone

from . import Connector, ConnectorError, make_sample, register
from ._http import get_json
from .social import _need, _num

_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}")


def _all(self):
    return [m["name"] for m in self.metrics({})]


def _today():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


@register
class FacebookPage(Connector):
    type_id = "facebook_page"
    title = "Facebook Page (your page token)"
    auth = "token"
    default_host = "graph.facebook.com"
    default_metrics = _all

    def metrics(self, conn):
        return [{"name": "facebook.page_followers", "unit": "followers", "kind": "gauge", "description": "People following the Page", "requires_secret": True},
                {"name": "facebook.page_likes", "unit": "likes", "kind": "gauge", "description": "People who like the Page", "requires_secret": True}]

    def validate(self, params):
        if not re.fullmatch(r"[0-9]{5,25}", str(params.get("page_id", "")).strip()):
            raise ConnectorError("Page ID is the number under Page settings > About (Page transparency)")
        params["page_id"] = str(params["page_id"]).strip()

    def collect(self, conn, selected, ctx):
        tok = _need(ctx, "Facebook Page access token")
        base = conn["params"].get("api_base", "https://graph.facebook.com").rstrip("/")
        d = get_json(f"{base}/v21.0/{conn['params']['page_id']}?" + urllib.parse.urlencode({"fields": "name,followers_count,fan_count", "access_token": tok}))
        out = []
        for m, k, u in (("facebook.page_followers", "followers_count", "followers"), ("facebook.page_likes", "fan_count", "likes")):
            if m in selected and _num(d.get(k)) is not None:
                out.append(make_sample(conn["id"], "facebook_page", m, d[k], u, "gauge", {"page": str(d.get("name") or "")[:60]}))
        return out


@register
class Threads(Connector):
    type_id = "threads"
    title = "Threads account (your access token)"
    auth = "token"
    default_host = "graph.threads.net"
    default_metrics = _all
    _MAP = {"followers_count": ("threads.followers", "followers"), "views": ("threads.views_30d", "views"), "likes": ("threads.likes_30d", "likes"),
            "replies": ("threads.replies_30d", "replies"), "reposts": ("threads.reposts_30d", "reposts")}

    def metrics(self, conn):
        return [{"name": n, "unit": u, "kind": "gauge", "description": f"{k.replace('_', ' ')}" + ("" if k == "followers_count" else ", last 30 days"), "requires_secret": True}
                for k, (n, u) in self._MAP.items()]

    def collect(self, conn, selected, ctx):
        tok = _need(ctx, "Threads access token (threads_basic + threads_manage_insights)")
        base = conn["params"].get("api_base", "https://graph.threads.net").rstrip("/")
        since = int(time.time()) - 30 * 86400
        d = get_json(f"{base}/v1.0/me/threads_insights?" + urllib.parse.urlencode({"metric": ",".join(self._MAP), "since": since, "until": int(time.time()), "access_token": tok}))
        out = []
        for row in d.get("data") or []:
            name = row.get("name") if isinstance(row, dict) else None
            if name not in self._MAP:
                continue
            m, unit = self._MAP[name]
            v = _num((row.get("total_value") or {}).get("value"))
            if v is None and isinstance(row.get("values"), list):
                v = sum(_num(x.get("value")) or 0 for x in row["values"] if isinstance(x, dict))
            if m in selected and v is not None:
                out.append(make_sample(conn["id"], "threads", m, v, unit, "gauge", {}))
        return out


@register
class Pinterest(Connector):
    type_id = "pinterest"
    title = "Pinterest account (your access token)"
    auth = "token"
    default_host = "api.pinterest.com"
    default_metrics = _all

    def metrics(self, conn):
        return [{"name": "pinterest.followers", "unit": "followers", "kind": "gauge", "description": "Followers", "requires_secret": True},
                {"name": "pinterest.monthly_views", "unit": "views", "kind": "gauge", "description": "Monthly views Pinterest reports", "requires_secret": True},
                {"name": "pinterest.pins", "unit": "pins", "kind": "gauge", "description": "Pins", "requires_secret": True}]

    def collect(self, conn, selected, ctx):
        tok = _need(ctx, "Pinterest access token (user_accounts:read)")
        base = conn["params"].get("api_base", "https://api.pinterest.com").rstrip("/")
        d = get_json(f"{base}/v5/user_account", {"Authorization": "Bearer " + tok})
        out = []
        for m, k, u in (("pinterest.followers", "follower_count", "followers"), ("pinterest.monthly_views", "monthly_views", "views"), ("pinterest.pins", "pin_count", "pins")):
            if m in selected and _num(d.get(k)) is not None:
                out.append(make_sample(conn["id"], "pinterest", m, d[k], u, "gauge", {"account": str(d.get("username") or "")[:60]}))
        return out


def _daily(conn, source, rows, selected, names):
    """rows: [(day, currency, amount)] -> daily revenue/orders samples."""
    per = {}
    for day, cur, amt in rows:
        slot = per.setdefault((day, cur), [0, 0.0]); slot[0] += 1; slot[1] += amt
    out = []
    for (day, cur), (n, amt) in sorted(per.items()):
        ts, dims = day + "T00:00:00.000000Z", {"day": day, "currency": cur}
        if names[0] in selected:
            out.append(make_sample(conn["id"], source, names[0], round(amt, 2), cur or "currency", "gauge", dims, ts=ts))
        if names[1] in selected:
            out.append(make_sample(conn["id"], source, names[1], n, "orders", "gauge", dims, ts=ts))
    if not out:
        d = _today()
        out = [make_sample(conn["id"], source, m, 0, "", "gauge", {"day": d}, ts=d + "T00:00:00.000000Z") for m in selected]
    return out


@register
class Shopify(Connector):
    type_id = "shopify"
    title = "Shopify store (Admin API access token)"
    auth = "token"
    default_host = "myshopify.com"
    default_metrics = _all

    def key_host(self, params):
        return f"{params.get('shop')}.myshopify.com"

    def metrics(self, conn):
        return [{"name": "sales.revenue_daily", "unit": "currency", "kind": "gauge", "description": "Order totals per day, last 30 days", "requires_secret": True},
                {"name": "sales.orders_daily", "unit": "orders", "kind": "gauge", "description": "Orders per day", "requires_secret": True}]

    def validate(self, params):
        s = str(params.get("shop", "")).strip().lower().removeprefix("https://").split("/")[0].removesuffix(".myshopify.com")
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,60}", s):
            raise ConnectorError("Store name is the part before .myshopify.com (for example my-store)")
        params["shop"] = s

    def collect(self, conn, selected, ctx):
        tok = _need(ctx, "Shopify Admin API access token (read_orders)")
        base = conn["params"].get("api_base") or f"https://{conn['params']['shop']}.myshopify.com"
        since = datetime.fromtimestamp(time.time() - 30 * 86400, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        q = urllib.parse.urlencode({"status": "any", "created_at_min": since, "limit": 250, "fields": "created_at,total_price,currency,cancelled_at"})
        d = get_json(f"{base.rstrip('/')}/admin/api/2026-10/orders.json?{q}", {"X-Shopify-Access-Token": tok})
        orders = [o for o in d.get("orders") or [] if isinstance(o, dict) and not o.get("cancelled_at")]
        rows = []
        for o in orders:
            try:
                rows.append((str(o.get("created_at"))[:10], str(o.get("currency") or "").upper()[:3], float(o.get("total_price"))))
            except (TypeError, ValueError):
                continue
        if len(d.get("orders") or []) >= 250:
            ctx.setdefault("warnings", []).append("250 or more orders in 30 days: only the newest 250 are counted")
        return _daily(conn, "shopify", [r for r in rows if _DAY.match(r[0])], selected, ("sales.revenue_daily", "sales.orders_daily"))


@register
class Gumroad(Connector):
    type_id = "gumroad"
    title = "Gumroad sales (access token)"
    auth = "token"
    default_host = "api.gumroad.com"
    default_metrics = _all

    def metrics(self, conn):
        return [{"name": "sales.revenue_daily", "unit": "currency", "kind": "gauge", "description": "Sales per day, last 30 days", "requires_secret": True},
                {"name": "sales.orders_daily", "unit": "orders", "kind": "gauge", "description": "Number of sales per day", "requires_secret": True}]

    def collect(self, conn, selected, ctx):
        tok = _need(ctx, "Gumroad access token")
        base = conn["params"].get("api_base", "https://api.gumroad.com").rstrip("/")
        after = datetime.fromtimestamp(time.time() - 30 * 86400, timezone.utc).strftime("%Y-%m-%d")
        url, rows, pages = f"{base}/v2/sales?" + urllib.parse.urlencode({"access_token": tok, "after": after}), [], 0
        while url and pages < 20:
            d = get_json(url)
            if d.get("success") is False:
                raise ConnectorError("Gumroad: " + str(d.get("message") or "request refused"))
            for s_ in d.get("sales") or []:
                if isinstance(s_, dict) and _num(s_.get("price")) is not None and _DAY.match(str(s_.get("created_at") or "")):
                    rows.append((str(s_["created_at"])[:10], str(s_.get("currency") or "usd").upper()[:3], s_["price"] / 100.0))
            nxt = d.get("next_page_url")
            url = (base + nxt + ("&" if "?" in nxt else "?") + urllib.parse.urlencode({"access_token": tok})) if isinstance(nxt, str) and nxt.startswith("/v2/") else None
            pages += 1
        if url:
            ctx.setdefault("warnings", []).append("more than 20 pages of sales in 30 days: only the newest are counted")
        return _daily(conn, "gumroad", rows, selected, ("sales.revenue_daily", "sales.orders_daily"))


@register
class Plausible(Connector):
    type_id = "plausible"
    title = "Website visitors (Plausible API key)"
    auth = "api_key"
    default_host = "plausible.io"
    default_metrics = _all

    def metrics(self, conn):
        return [{"name": "web.visitors_daily", "unit": "visitors", "kind": "gauge", "description": "Unique visitors per day, last 30 days", "requires_secret": True},
                {"name": "web.pageviews_daily", "unit": "pageviews", "kind": "gauge", "description": "Page views per day", "requires_secret": True}]

    def validate(self, params):
        s = str(params.get("site", "")).strip().lower().removeprefix("https://").removeprefix("http://").strip("/")
        if not re.fullmatch(r"[a-z0-9.-]{3,253}", s):
            raise ConnectorError("Site is your domain as it appears in Plausible, for example example.com")
        params["site"] = s

    def collect(self, conn, selected, ctx):
        key = _need(ctx, "Plausible API key")
        base = conn["params"].get("api_base", "https://plausible.io").rstrip("/")
        d = get_json(f"{base}/api/v1/stats/timeseries?" + urllib.parse.urlencode({"site_id": conn["params"]["site"], "period": "30d", "metrics": "visitors,pageviews"}),
                     {"Authorization": "Bearer " + key})
        out = []
        for r in d.get("results") or []:
            day = str(r.get("date") or "")[:10]
            if not _DAY.match(day):
                continue
            for m, k, u in (("web.visitors_daily", "visitors", "visitors"), ("web.pageviews_daily", "pageviews", "pageviews")):
                if m in selected and _num(r.get(k)) is not None:
                    out.append(make_sample(conn["id"], "plausible", m, r[k], u, "gauge", {"day": day, "site": conn["params"]["site"][:60]}, ts=day + "T00:00:00.000000Z"))
        return out


@register
class Mailchimp(Connector):
    type_id = "mailchimp"
    title = "Email lists (Mailchimp API key)"
    auth = "api_key"
    default_host = "api.mailchimp.com"
    default_metrics = _all

    def key_host(self, params):
        return f"{params.get('datacenter')}.api.mailchimp.com"

    def metrics(self, conn):
        return [{"name": "email.subscribers", "unit": "subscribers", "kind": "gauge", "description": "Subscribed members per list", "requires_secret": True},
                {"name": "email.open_rate", "unit": "percent", "kind": "gauge", "description": "Average open rate per list", "requires_secret": True}]

    def validate(self, params):
        dc = str(params.get("datacenter", "")).strip().lower()
        if not re.fullmatch(r"[a-z]{2}[0-9]{1,3}", dc):
            raise ConnectorError("Data center is the end of your API key after the dash, for example us21")
        params["datacenter"] = dc

    def collect(self, conn, selected, ctx):
        key = _need(ctx, "Mailchimp API key")
        if "-" in key and key.rsplit("-", 1)[1] != conn["params"]["datacenter"]:
            raise ConnectorError("the key ends in -%s but the data center is set to %s; they must match" % (key.rsplit("-", 1)[1][:6], conn["params"]["datacenter"]))
        base = conn["params"].get("api_base") or f"https://{conn['params']['datacenter']}.api.mailchimp.com"
        auth = "Basic " + base64.b64encode(f"pcmcp:{key}".encode()).decode()
        d = get_json(f"{base.rstrip('/')}/3.0/lists?count=100&fields=lists.name,lists.stats.member_count,lists.stats.open_rate", {"Authorization": auth})
        out = []
        for lst in d.get("lists") or []:
            st, name = (lst or {}).get("stats") or {}, str((lst or {}).get("name") or "")[:60]
            if "email.subscribers" in selected and _num(st.get("member_count")) is not None:
                out.append(make_sample(conn["id"], "mailchimp", "email.subscribers", st["member_count"], "subscribers", "gauge", {"list": name}))
            if "email.open_rate" in selected and _num(st.get("open_rate")) is not None:
                v = st["open_rate"] * (100 if st["open_rate"] <= 1 else 1)
                out.append(make_sample(conn["id"], "mailchimp", "email.open_rate", round(v, 2), "percent", "gauge", {"list": name}))
        if not out:
            raise ConnectorError("Mailchimp answered but has no lists on this account")
        return out
