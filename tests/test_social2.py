"""RECORDED-RESPONSE tests for facebook_page, threads, pinterest, shopify, gumroad, plausible, mailchimp (loopback fixtures).
They prove requests, parsing and error reasons, not a live account read."""
import base64
import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from pcmcp_swarm import config as config_mod
from pcmcp_swarm.analytics import connectors
from pcmcp_swarm.analytics.connectors import ConnectorError, csvimport, deja
from pcmcp_swarm.analytics.engine import Engine

SEEN = []
NOW = time.strftime("%Y-%m-%dT%H:%M:%S-05:00", time.gmtime())
DAY = time.strftime("%Y-%m-%d", time.gmtime())


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, obj, code=200):
        b = json.dumps(obj).encode(); self.send_response(code); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def do_GET(self):
        p, h = self.path, dict(self.headers)
        SEEN.append((p, h))
        if p.startswith("/v21.0/1234567890?"):
            return self._send({"name": "Angie Page", "followers_count": 950, "fan_count": 900})
        if p.startswith("/v1.0/me/threads_insights?"):
            return self._send({"data": [{"name": "views", "period": "day", "values": [{"value": 10}, {"value": 15}]},
                                        {"name": "likes", "total_value": {"value": 7}}, {"name": "followers_count", "total_value": {"value": 321}}]})
        if p == "/v5/user_account":
            return self._send({"username": "angie", "follower_count": 44, "monthly_views": 5000, "pin_count": 12})
        if p.startswith("/admin/api/2026-10/orders.json?") and self.headers.get("X-Shopify-Access-Token") == "BADSHOP":
            return self._send({"errors": "[API] Invalid API key or access token (unrecognized login or wrong password)"}, 401)
        if p.startswith("/admin/api/2026-10/orders.json?"):
            return self._send({"orders": [{"created_at": NOW, "total_price": "20.00", "currency": "USD"}, {"created_at": NOW, "total_price": "5.50", "currency": "USD"},
                                          {"created_at": NOW, "total_price": "99.00", "currency": "USD", "cancelled_at": NOW}]})
        if p.startswith("/v2/sales?") and "access_token=REFUSED" in p:
            return self._send({"success": False, "message": "The access token is invalid"})
        if p.startswith("/v2/sales?") and "page_key=2" in p:
            return self._send({"success": True, "sales": [{"created_at": NOW, "price": 500, "currency": "usd"}]})
        if p.startswith("/v2/sales?"):
            return self._send({"success": True, "sales": [{"created_at": NOW, "price": 1500, "currency": "usd"}], "next_page_url": "/v2/sales?page_key=2"})

        if p.startswith("/api/v1/stats/timeseries?"):
            return self._send({"results": [{"date": "2026-11-30", "visitors": 12, "pageviews": 30}, {"date": "2026-12-01", "visitors": 20, "pageviews": 41}]})
        if p.startswith("/3.0/lists?"):
            return self._send({"lists": [{"name": "Newsletter", "stats": {"member_count": 210, "open_rate": 0.4321}}]})
        self._send({"error": {"message": "not found"}}, 404)


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), H); threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = "http://127.0.0.1:%d" % cls.srv.server_port

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown(); cls.srv.server_close()

    def setUp(self):
        SEEN.clear()
        tmp = Path(tempfile.mkdtemp()); cfg = config_mod.defaults(tmp); paths = config_mod.data_paths(cfg); paths["analytics"].mkdir(parents=True, exist_ok=True)
        self.eng = Engine(cfg, paths); os.environ["PCMCP_T2_KEY"] = "tok-us21"

    def tearDown(self):
        self.eng.close()

    def run_one(self, t, params):
        c = self.eng.add(t, t, {**params, "api_base": self.base}, secret={"type": "env", "name": "PCMCP_T2_KEY"})
        r = self.eng.collect(c["id"])[0]
        self.assertEqual(r["status"], "ok", r)
        return {(s["metric"], s["dims"].get("day", s["dims"].get("list", ""))): s["value"] for s in self.eng.store.latest(c["id"])}

    def test_facebook_page(self):
        v = self.run_one("facebook_page", {"page_id": "1234567890"})
        self.assertEqual(v[("facebook.page_followers", "")], 950)

    def test_threads_sums_daily_values_and_reads_totals(self):
        v = self.run_one("threads", {})
        self.assertEqual(v[("threads.views_30d", "")], 25); self.assertEqual(v[("threads.followers", "")], 321)

    def test_pinterest(self):
        v = self.run_one("pinterest", {})
        self.assertEqual(v[("pinterest.monthly_views", "")], 5000); self.assertEqual(SEEN[0][1].get("Authorization"), "Bearer tok-us21")

    def test_shopify_skips_cancelled(self):
        v = self.run_one("shopify", {"shop": "https://my-store.myshopify.com/"})
        self.assertEqual(v[("sales.revenue_daily", DAY)], 25.5); self.assertEqual(v[("sales.orders_daily", DAY)], 2)
        self.assertEqual(SEEN[0][1].get("X-Shopify-Access-Token"), "tok-us21")

    def test_gumroad_follows_next_page(self):
        v = self.run_one("gumroad", {})
        self.assertEqual(v[("sales.revenue_daily", DAY)], 20.0); self.assertEqual(v[("sales.orders_daily", DAY)], 2)

    def test_gumroad_refusal_reason(self):
        os.environ["PCMCP_T2_KEY"] = "REFUSED"
        c = self.eng.add("gumroad", "g", {"api_base": self.base}, secret={"type": "env", "name": "PCMCP_T2_KEY"})
        self.assertIn("The access token is invalid", self.eng.collect(c["id"])[0]["detail"])

    def test_shopify_error_reason_from_errors_key(self):
        os.environ["PCMCP_T2_KEY"] = "BADSHOP"
        c = self.eng.add("shopify", "s", {"shop": "my-store", "api_base": self.base}, secret={"type": "env", "name": "PCMCP_T2_KEY"})
        self.assertIn("Invalid API key", self.eng.collect(c["id"])[0]["detail"])

    def test_plausible(self):
        v = self.run_one("plausible", {"site": "https://example.com/"})
        self.assertEqual(v[("web.visitors_daily", "2026-12-01")], 20)

    def test_mailchimp_basic_auth_and_percent(self):
        v = self.run_one("mailchimp", {"datacenter": "us21"})
        self.assertEqual(v[("email.subscribers", "Newsletter")], 210); self.assertEqual(v[("email.open_rate", "Newsletter")], 43.21)
        self.assertEqual(base64.b64decode(SEEN[0][1]["Authorization"][6:]).decode(), "pcmcp:tok-us21")

    def test_mailchimp_datacenter_mismatch_explained(self):
        os.environ["PCMCP_T2_KEY"] = "abc-us5"
        c = self.eng.add("mailchimp", "m", {"datacenter": "us21", "api_base": self.base}, secret={"type": "env", "name": "PCMCP_T2_KEY"})
        self.assertIn("must match", self.eng.collect(c["id"])[0]["detail"])

    def test_key_hosts_are_exact(self):
        self.assertEqual(connectors.get("shopify").key_host({"shop": "my-store"}), "my-store.myshopify.com")
        self.assertEqual(connectors.get("mailchimp").key_host({"datacenter": "us21"}), "us21.api.mailchimp.com")
        with self.assertRaises(ConnectorError):
            connectors.get("shopify").validate({"shop": "evil.com/x?"})


class CsvAndDeja(unittest.TestCase):
    def test_eu_numbers_and_unique_columns(self):
        P = csvimport.parse_number
        self.assertEqual([P("1.234,56 EUR"), P("9,00"), P("1,234"), P("$1,234.50")], [1234.56, 9.0, 1234.0, 1234.5])
        names = csvimport.column_names(["Day", "CTR", "CTR (%)", "日本"], 0)
        self.assertEqual(len(set(names)), 3); self.assertEqual(names["csv.ctr"], 1)

    def test_deja_unexpected_shape_is_a_connector_error(self):
        orig = deja.find_deja; deja.find_deja = lambda: "/bin/deja"
        import subprocess
        try:
            with self.assertRaises(ConnectorError):
                deja.run_stats("30d", lambda c: subprocess.CompletedProcess(c, 0, json.dumps({"harnesses": "oops"}), ""))
        finally:
            deja.find_deja = orig


if __name__ == "__main__":
    unittest.main()
