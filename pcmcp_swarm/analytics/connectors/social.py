"""Users' own social, ad and sales accounts (1.5.0). Each reads with the owner's OWN key, typed on this computer's local key
page and stored in a private file; the key is only ever sent to that service's one host. Read-only: nothing is posted,
changed, bought or paused. Tested against recorded responses (tests/test_social_connectors.py); the first read on a real
account is the owner's.

  instagram  Instagram API with Instagram Login   GET graph.instagram.com/v21.0/me, /me/media
  tiktok     TikTok Display API                   GET open.tiktokapis.com/v2/user/info/, POST /v2/video/list/
  meta_ads   Meta Marketing API (Facebook + Instagram ads)   GET graph.facebook.com/v21.0/act_<id>/insights
  stripe     Stripe (restricted read-only key)    GET api.stripe.com/v1/balance_transactions
"""
from __future__ import annotations

import re
import time
import urllib.parse
from datetime import datetime, timezone

from . import Connector, ConnectorError, make_sample, register
from ._http import get_json, post_json

GRAPH_VER = "v21.0"


def _need(ctx, what):
    if not ctx.get("secret"):
        raise ConnectorError(f"needs your {what}. Press 'Enter key on this computer' on this card")
    return ctx["secret"]


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


@register
class Instagram(Connector):
    type_id = "instagram"
    title = "Instagram account (your access token)"
    auth = "token"
    default_host = "graph.instagram.com"

    def metrics(self, conn):
        return [{"name": "instagram.followers", "unit": "followers", "kind": "gauge", "description": "Followers", "requires_secret": True},
                {"name": "instagram.following", "unit": "accounts", "kind": "gauge", "description": "Accounts followed", "requires_secret": True},
                {"name": "instagram.posts", "unit": "posts", "kind": "gauge", "description": "Posts on the account", "requires_secret": True},
                {"name": "instagram.recent_likes", "unit": "likes", "kind": "gauge", "description": "Likes on your latest 25 posts", "requires_secret": True},
                {"name": "instagram.recent_comments", "unit": "comments", "kind": "gauge", "description": "Comments on your latest 25 posts", "requires_secret": True}]

    def default_metrics(self):
        return [m["name"] for m in self.metrics({})]

    def collect(self, conn, selected, ctx):
        tok = _need(ctx, "Instagram access token (Instagram API with Instagram Login)")
        base = conn["params"].get("api_base", "https://graph.instagram.com").rstrip("/")
        me = get_json(f"{base}/{GRAPH_VER}/me?" + urllib.parse.urlencode({"fields": "username,followers_count,follows_count,media_count", "access_token": tok}))
        who = {"account": str(me.get("username") or "")[:60]}
        out = []
        for m, k, u in (("instagram.followers", "followers_count", "followers"), ("instagram.following", "follows_count", "accounts"), ("instagram.posts", "media_count", "posts")):
            if m in selected and _num(me.get(k)) is not None:
                out.append(make_sample(conn["id"], "instagram", m, me[k], u, "gauge", who))
        if {"instagram.recent_likes", "instagram.recent_comments"} & set(selected):
            media = get_json(f"{base}/{GRAPH_VER}/me/media?" + urllib.parse.urlencode({"fields": "like_count,comments_count,timestamp", "limit": 25, "access_token": tok}))
            rows = [r for r in media.get("data") or [] if isinstance(r, dict)]
            if "instagram.recent_likes" in selected:
                out.append(make_sample(conn["id"], "instagram", "instagram.recent_likes", sum(_num(r.get("like_count")) or 0 for r in rows), "likes", "gauge", {**who, "posts": str(len(rows))}))
            if "instagram.recent_comments" in selected:
                out.append(make_sample(conn["id"], "instagram", "instagram.recent_comments", sum(_num(r.get("comments_count")) or 0 for r in rows), "comments", "gauge", {**who, "posts": str(len(rows))}))
        return out


@register
class TikTok(Connector):
    type_id = "tiktok"
    title = "TikTok account (your access token)"
    auth = "token"
    default_host = "open.tiktokapis.com"

    def metrics(self, conn):
        return [{"name": "tiktok.followers", "unit": "followers", "kind": "gauge", "description": "Followers", "requires_secret": True},
                {"name": "tiktok.likes_total", "unit": "likes", "kind": "gauge", "description": "Likes across all your videos", "requires_secret": True},
                {"name": "tiktok.videos", "unit": "videos", "kind": "gauge", "description": "Public videos", "requires_secret": True},
                {"name": "tiktok.recent_views", "unit": "views", "kind": "gauge", "description": "Views on your latest 20 videos", "requires_secret": True}]

    def default_metrics(self):
        return [m["name"] for m in self.metrics({})]

    def collect(self, conn, selected, ctx):
        tok = _need(ctx, "TikTok access token (Display API, scopes user.info.stats and video.list)")
        base = conn["params"].get("api_base", "https://open.tiktokapis.com").rstrip("/")
        h = {"Authorization": "Bearer " + tok}
        d = get_json(f"{base}/v2/user/info/?fields=username,follower_count,likes_count,video_count", h)
        err = (d.get("error") or {})
        if err.get("code") not in (None, "ok"):
            raise ConnectorError(f"TikTok: {err.get('message') or err.get('code')}")
        u = ((d.get("data") or {}).get("user") or {})
        who = {"account": str(u.get("username") or "")[:60]}
        out = []
        for m, k, unit in (("tiktok.followers", "follower_count", "followers"), ("tiktok.likes_total", "likes_count", "likes"), ("tiktok.videos", "video_count", "videos")):
            if m in selected and _num(u.get(k)) is not None:
                out.append(make_sample(conn["id"], "tiktok", m, u[k], unit, "gauge", who))
        if "tiktok.recent_views" in selected:
            v = post_json(f"{base}/v2/video/list/?fields=view_count", {"max_count": 20}, h)
            verr = (v.get("error") or {})
            if verr.get("code") not in (None, "ok"):
                raise ConnectorError(f"TikTok video list: {verr.get('message') or verr.get('code')}")
            vids = ((v.get("data") or {}).get("videos") or [])
            out.append(make_sample(conn["id"], "tiktok", "tiktok.recent_views", sum(_num(x.get("view_count")) or 0 for x in vids if isinstance(x, dict)), "views", "gauge", {**who, "videos": str(len(vids))}))
        return out


@register
class MetaAds(Connector):
    type_id = "meta_ads"
    title = "Facebook & Instagram ads (Meta Ads account)"
    auth = "token"
    default_host = "graph.facebook.com"

    def metrics(self, conn):
        return [{"name": "ads.spend_daily", "unit": "currency", "kind": "gauge", "description": "Ad spend per day, last 7 days (account currency)", "requires_secret": True},
                {"name": "ads.impressions_daily", "unit": "impressions", "kind": "gauge", "description": "Impressions per day", "requires_secret": True},
                {"name": "ads.clicks_daily", "unit": "clicks", "kind": "gauge", "description": "Clicks per day", "requires_secret": True},
                {"name": "ads.reach_daily", "unit": "people", "kind": "gauge", "description": "People reached per day", "requires_secret": True}]

    def default_metrics(self):
        return [m["name"] for m in self.metrics({})]

    def validate(self, params):
        a = str(params.get("ad_account", "")).strip().removeprefix("act_")
        if not re.fullmatch(r"[0-9]{5,20}", a):
            raise ConnectorError("Ad account ID is the number in Meta Ads Manager (act_1234567890 or 1234567890)")
        params["ad_account"] = a

    def collect(self, conn, selected, ctx):
        tok = _need(ctx, "Meta access token with ads_read")
        base = conn["params"].get("api_base", "https://graph.facebook.com").rstrip("/")
        q = urllib.parse.urlencode({"fields": "spend,impressions,clicks,reach,account_currency", "date_preset": "last_7d", "time_increment": 1, "access_token": tok})
        d = get_json(f"{base}/{GRAPH_VER}/act_{conn['params']['ad_account']}/insights?{q}")
        out = []
        for r in d.get("data") or []:
            day = str(r.get("date_start") or "")[:10]
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
                continue
            cur = str(r.get("account_currency") or "")[:3]
            for m, k, unit in (("ads.spend_daily", "spend", cur or "currency"), ("ads.impressions_daily", "impressions", "impressions"), ("ads.clicks_daily", "clicks", "clicks"), ("ads.reach_daily", "reach", "people")):
                try:
                    v = float(r.get(k))
                except (TypeError, ValueError):
                    continue
                if m in selected:
                    out.append(make_sample(conn["id"], "meta_ads", m, v, unit, "gauge", {"day": day}, ts=day + "T00:00:00.000000Z"))
        if not out and not d.get("data"):
            today = datetime.now(timezone.utc).strftime("%Y-%m-%d")      # the account answered: no ads ran in the last 7 days
            out = [make_sample(conn["id"], "meta_ads", m, 0, "", "gauge", {"day": today}, ts=today + "T00:00:00.000000Z") for m in selected]
        return out


ZERO_DECIMAL = {"bif", "clp", "djf", "gnf", "jpy", "kmf", "krw", "mga", "pyg", "rwf", "ugx", "vnd", "vuv", "xaf", "xof", "xpf"}


@register
class Stripe(Connector):
    type_id = "stripe"
    title = "Stripe sales (restricted read-only key)"
    auth = "api_key"
    default_host = "api.stripe.com"

    def metrics(self, conn):
        return [{"name": "sales.revenue_daily", "unit": "currency", "kind": "gauge", "description": "Money from charges per day, last 30 days (before fees)", "requires_secret": True},
                {"name": "sales.orders_daily", "unit": "charges", "kind": "gauge", "description": "Charges per day", "requires_secret": True},
                {"name": "sales.refunds_daily", "unit": "currency", "kind": "gauge", "description": "Money refunded per day", "requires_secret": True}]

    def default_metrics(self):
        return [m["name"] for m in self.metrics({})]

    def collect(self, conn, selected, ctx):
        key = _need(ctx, "Stripe restricted key (read-only: Balance transactions)")
        if key.startswith("sk_live_") or key.startswith("sk_test_"):
            raise ConnectorError("that is a full secret key. Use a restricted key (rk_...) with read-only access to Balance transactions")
        base = conn["params"].get("api_base", "https://api.stripe.com").rstrip("/")
        since = int(time.time()) - 30 * 86400
        per = {}                    # (day, currency) -> [charges, amount, refunds]
        after, pages = None, 0
        while True:
            q = {"created[gte]": since, "limit": 100}
            if after:
                q["starting_after"] = after
            d = get_json(f"{base}/v1/balance_transactions?" + urllib.parse.urlencode(q), {"Authorization": "Bearer " + key})
            rows = d.get("data") or []
            for t in rows:
                if not isinstance(t, dict) or t.get("type") not in ("charge", "payment", "refund", "payment_refund"):
                    continue
                cur = str(t.get("currency") or "").lower()
                amt = _num(t.get("amount")) or 0
                amt = amt if cur in ZERO_DECIMAL else amt / 100.0
                day = datetime.fromtimestamp(int(t.get("created") or 0), timezone.utc).strftime("%Y-%m-%d")
                slot = per.setdefault((day, cur), [0, 0.0, 0.0])
                if t["type"] in ("charge", "payment"):
                    slot[0] += 1; slot[1] += amt
                else:
                    slot[2] += abs(amt)
            pages += 1
            if d.get("has_more") and rows and pages >= 50:
                ctx.setdefault("warnings", []).append("more than 5,000 transactions in 30 days: only the newest 5,000 are counted")
            if not d.get("has_more") or not rows or pages >= 50:
                break
            after = rows[-1].get("id")
        out = []
        for (day, cur), (n, amt, ref) in sorted(per.items()):
            dims = {"day": day, "currency": cur.upper()}
            ts = day + "T00:00:00.000000Z"
            if "sales.revenue_daily" in selected:
                out.append(make_sample(conn["id"], "stripe", "sales.revenue_daily", round(amt, 2), cur.upper(), "gauge", dims, ts=ts))
            if "sales.orders_daily" in selected:
                out.append(make_sample(conn["id"], "stripe", "sales.orders_daily", n, "orders", "gauge", dims, ts=ts))
            if "sales.refunds_daily" in selected:
                out.append(make_sample(conn["id"], "stripe", "sales.refunds_daily", round(ref, 2), cur.upper(), "gauge", dims, ts=ts))
        if not out:
            today = datetime.now(timezone.utc).strftime("%Y-%m-%d")      # Stripe answered: no sales in 30 days is a real 0
            out = [make_sample(conn["id"], "stripe", m, 0, "", "gauge", {"day": today}, ts=today + "T00:00:00.000000Z") for m in selected]
        return out
