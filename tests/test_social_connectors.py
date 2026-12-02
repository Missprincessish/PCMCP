"""RECORDED-RESPONSE tests (loopback fixture server) for the 1.5.0 user connectors, plus CSV import and deja.
They prove our requests, parsing and error reasons. They do NOT prove a live account read; that is the owner's first Read now."""
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from pcmcp_swarm import config as config_mod
from pcmcp_swarm.analytics.connectors import ConnectorError, csvimport, deja
from pcmcp_swarm.analytics.engine import Engine

SEEN = []
DAY = time.strftime("%Y-%m-%d", time.gmtime())


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        b = json.dumps(obj).encode(); self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def do_GET(self):
        SEEN.append(("GET", self.path, self.headers.get("Authorization")))
        p = self.path
        if "BAD" in p or (self.headers.get("Authorization") or "").endswith("BAD"):
            return self._send(400, {"error": {"message": "Invalid OAuth access token", "code": 190}})
        if p.startswith("/v21.0/me?"):
            return self._send(200, {"username": "angie", "followers_count": 1200, "follows_count": 80, "media_count": 41})
        if p.startswith("/v21.0/me/media?"):
            return self._send(200, {"data": [{"like_count": 10, "comments_count": 2}, {"like_count": 5, "comments_count": 1}]})
        if p.startswith("/v2/user/info/"):
            return self._send(200, {"data": {"user": {"username": "angie", "follower_count": 300, "likes_count": 9000, "video_count": 12}}, "error": {"code": "ok"}})
        if p.startswith("/v21.0/act_1234567/insights?"):
            return self._send(200, {"data": [{"date_start": "2026-11-30", "spend": "12.50", "impressions": "3000", "clicks": "41", "reach": "2500", "account_currency": "USD"},
                                             {"date_start": "2026-12-01", "spend": "9.00", "impressions": "2100", "clicks": "30", "reach": "1900", "account_currency": "USD"}]})
        if p.startswith("/v1/balance_transactions?"):
            now = int(time.time())
            return self._send(200, {"has_more": False, "data": [{"id": "txn_1", "type": "charge", "amount": 2500, "currency": "usd", "created": now},
                                                               {"id": "txn_2", "type": "charge", "amount": 1000, "currency": "usd", "created": now},
                                                               {"id": "txn_3", "type": "refund", "amount": -1000, "currency": "usd", "created": now},
                                                               {"id": "txn_4", "type": "payout", "amount": -9999, "currency": "usd", "created": now}]})
        self._send(404, {"error": "nope"})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0); body = json.loads(self.rfile.read(n) or b"{}")
        SEEN.append(("POST", self.path, body))
        if self.path.startswith("/v2/video/list/"):
            return self._send(200, {"data": {"videos": [{"view_count": 100}, {"view_count": 250}]}})
        self._send(404, {})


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
        tmp = Path(tempfile.mkdtemp()); self.tmp = tmp
        cfg = config_mod.defaults(tmp); paths = config_mod.data_paths(cfg); paths["analytics"].mkdir(parents=True, exist_ok=True)
        self.eng = Engine(cfg, paths)
        os.environ["PCMCP_T_KEY"] = "tok123"

    def tearDown(self):
        self.eng.close()

    def latest(self, cid):
        return {(s["metric"], s["dims"].get("day", "")): s["value"] for s in self.eng.store.latest(cid)}

    def add(self, t, params):
        return self.eng.add(t, t, {**params, "api_base": self.base}, secret={"type": "env", "name": "PCMCP_T_KEY"})


class Social(Base):
    def test_instagram(self):
        c = self.add("instagram", {}); r = self.eng.collect(c["id"])[0]
        self.assertEqual(r["status"], "ok", r)
        v = self.latest(c["id"])
        self.assertEqual(v[("instagram.followers", "")], 1200); self.assertEqual(v[("instagram.recent_likes", "")], 15)
        self.assertIn("access_token=tok123", SEEN[0][1])

    def test_tiktok(self):
        c = self.add("tiktok", {}); r = self.eng.collect(c["id"])[0]
        self.assertEqual(r["status"], "ok", r)
        v = self.latest(c["id"]); self.assertEqual(v[("tiktok.followers", "")], 300); self.assertEqual(v[("tiktok.recent_views", "")], 350)
        self.assertEqual(SEEN[0][2], "Bearer tok123")

    def test_meta_ads_daily(self):
        c = self.add("meta_ads", {"ad_account": "act_1234567"}); r = self.eng.collect(c["id"])[0]
        self.assertEqual(r["status"], "ok", r)
        hist = {h["dims"]["day"]: h["value"] for h in self.eng.history(c["id"], "ads.spend_daily", 10)}
        self.assertEqual(hist, {"2026-11-30": 12.5, "2026-12-01": 9.0})

    def test_stripe_sums_charges_and_refunds_ignores_payouts(self):
        c = self.add("stripe", {}); r = self.eng.collect(c["id"])[0]
        self.assertEqual(r["status"], "ok", r)
        v = self.latest(c["id"])
        self.assertEqual(v[("sales.revenue_daily", DAY)], 35.0); self.assertEqual(v[("sales.orders_daily", DAY)], 2); self.assertEqual(v[("sales.refunds_daily", DAY)], 10.0)

    def test_stripe_refuses_full_secret_key(self):
        os.environ["PCMCP_T_KEY"] = "sk_live_abc"
        c = self.add("stripe", {}); r = self.eng.collect(c["id"])[0]
        self.assertEqual(r["status"], "error"); self.assertIn("restricted key", r["detail"]); self.assertNotIn("sk_live_abc", r["detail"])

    def test_service_reason_is_shown(self):
        os.environ["PCMCP_T_KEY"] = "BAD"
        c = self.add("instagram", {}); r = self.eng.collect(c["id"])[0]
        self.assertEqual(r["status"], "error"); self.assertIn("Invalid OAuth access token", r["detail"])

    def test_missing_key_says_what_to_do(self):
        c = self.eng.add("tiktok", "t", {"api_base": self.base}); r = self.eng.collect(c["id"])[0]
        self.assertIn("Enter key on this computer", r["detail"])


GOOGLE_ADS_CSV = '''Campaign performance report
"November 1, 2026 - December 1, 2026"
Day,Campaign,Clicks,Impr.,Cost,Conversions,CTR
2026-11-30,Brand,12,"1,200",$4.50,1,1.00%
2026-11-30,Launch,8,800,$3.25,0,1.00%
2026-12-01,Brand,20,"2,000","$1,004.00",2,1.00%
Total: Account,,40,"4,000","$1,011.75",3,1.00%
'''


class Csv(Base):
    def test_google_ads_export(self):
        f = self.tmp / "My Ads Report.csv"; f.write_text(GOOGLE_ADS_CSV)
        c = self.eng.add("csv", "Google Ads", {"file": f"'{f}'", "kind": "ads"})
        names = {m["name"] for m in self.eng.available_metrics(c["id"])}
        self.assertIn("csv.cost", names); self.assertIn("csv.clicks", names); self.assertNotIn("csv.campaign", names)
        self.eng.select(c["id"], ["csv.cost", "csv.clicks", "csv.impr"])
        r = self.eng.collect(c["id"])[0]
        self.assertEqual(r["status"], "partial"); self.assertIn("1 row(s) without a readable date", r["detail"])
        cost = {h["dims"]["day"]: h["value"] for h in self.eng.history(c["id"], "csv.cost", 10)}
        self.assertEqual(cost, {"2026-11-30": 7.75, "2026-12-01": 1004.0})
        impr = {h["dims"]["day"]: h["value"] for h in self.eng.history(c["id"], "csv.impr", 10)}
        self.assertEqual(impr["2026-11-30"], 2000)

    def test_numbers_and_dates(self):
        P, D = csvimport.parse_number, csvimport.parse_day
        self.assertEqual([P("$1,234.50"), P("12%"), P("3.4K"), P("(5.00)"), P("--"), P("€9,00 EUR".replace(",", "."))], [1234.5, 12, 3400, -5, None, 9.0])
        self.assertEqual([D("2026-11-30"), D("11/30/2026"), D("Nov 30, 2026"), D("2026-11-30 - 2026-12-06"), D("Total")], ["2026-11-30"] * 4 + [None])

    def test_only_csv_files(self):
        f = self.tmp / "secrets.json"; f.write_text("Day,Cost\n2026-11-30,1\n")
        with self.assertRaisesRegex(ConnectorError, "only .csv or .tsv"):
            self.eng.add("csv", "x", {"file": str(f)})

    def test_no_date_column_is_explained(self):
        f = self.tmp / "x.csv"; f.write_text("a,b\n1,2\n")
        with self.assertRaisesRegex(ConnectorError, "no date column"):
            self.eng.add("csv", "x", {"file": str(f)})


class Deja(Base):
    def test_counts_from_deja_stats(self):
        out = {"total_sessions": 10, "total_messages": 200, "harnesses": [{"harness": "claude", "sessions": 7, "messages": 150}, {"harness": "codex", "sessions": 3, "messages": 50}],
               "top_projects": [{"project": "Documents/PCMCP", "sessions": 4}], "recall": {"recalls_served": 5}}
        runner = lambda cmd: subprocess.CompletedProcess(cmd, 0, json.dumps(out), "")
        c = {"id": "deja-x", "params": {"window": "7d"}}
        orig = deja.find_deja; deja.find_deja = lambda: "/bin/deja"
        try:
            s = deja.Deja().collect(c, deja.Deja().default_metrics(), {"runner": runner})
        finally:
            deja.find_deja = orig
        got = {(x["metric"], x["dims"].get("agent", x["dims"].get("project", ""))): x["value"] for x in s}
        self.assertEqual(got[("agents.sessions", "")], 10); self.assertEqual(got[("agents.sessions_by_agent", "codex")], 3)
        self.assertEqual(got[("agents.sessions_by_project", "Documents/PCMCP")], 4); self.assertEqual(got[("agents.memory_recalls", "")], 5)

    def test_not_installed_says_how(self):
        orig = deja.find_deja; deja.find_deja = lambda: None
        try:
            with self.assertRaisesRegex(ConnectorError, "brew install deja-vu"):
                deja.run_stats("30d")
        finally:
            deja.find_deja = orig


if __name__ == "__main__":
    unittest.main()
