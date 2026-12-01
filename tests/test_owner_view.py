"""Owner view: cumulative downloads total, durable day rows, and the reporting toggle route (auth + consent)."""
import json, os, tempfile, unittest
from pathlib import Path
from pcmcp_swarm import config as config_mod
from pcmcp_swarm.analytics import api, reporting
from pcmcp_swarm.analytics.connectors import make_sample
from pcmcp_swarm.analytics.engine import Engine


class Srv:
    def __init__(self, cfg, paths, manage=True):
        self.cfg, self.paths, self.allow_manage = cfg, paths, manage
    def engine(self): return Engine(self.cfg, self.paths)


class T(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()); (self.tmp / "data").mkdir()
        self.cfg = {"data_dir": str(self.tmp / "data"), "analytics": {"retention_days": 90}}
        self.paths = config_mod.data_paths(self.cfg); self.paths["analytics"].mkdir(parents=True, exist_ok=True)
        for k in ("DO_NOT_TRACK", "PCMCP_TELEMETRY"): os.environ.pop(k, None)
        self.srv = Srv(self.cfg, self.paths)

    def _pypi(self, days):
        eng = Engine(self.cfg, self.paths)
        c = eng.add("pypi", "p", {"package": "x"}, None, None, ["pypi.downloads_daily_with_mirrors"])
        eng.store.add([make_sample(c["id"], "pypi", "pypi.downloads_daily_with_mirrors", v, "downloads", "gauge", {"package": "x", "day": d}, ts=d + "T00:00:00.000000Z") for d, v in days])
        eng.close(); return c["id"]

    def get(self, p, **kw): return api.route(self.srv, "GET", p, kw, None, {"manage": True})
    def post(self, p, body, auth=None, srv=None): return api.route(srv or self.srv, "POST", p, {}, body, auth if auth is not None else {"manage": True})

    def test_total_with_baseline_saved_through_and_gap(self):
        self._pypi([("2026-11-24", 599), ("2026-11-25", 129), ("2026-11-27", 65)])
        st, o = self.get("/v1/downloads/total")
        t = o["totals"][0]
        self.assertEqual((t["total"], t["since"], t["saved_through"], t["days_saved"]), (793, "2026-11-24", "2026-11-27", 3))
        self.assertEqual(t["missing_days"], ["2026-11-26"])           # a gap is listed, never filled
        self.assertTrue(o["never_summed"])

    def test_recollected_day_replaces_not_doubles_and_survives_prune(self):
        cid = self._pypi([("2026-01-01", 10)])
        eng = Engine(self.cfg, self.paths)
        eng.store.add([make_sample(cid, "pypi", "pypi.downloads_daily_with_mirrors", 12, "downloads", "gauge", {"package": "x", "day": "2026-01-01"}, ts="2026-01-01T00:00:00.000000Z")])
        eng.store.prune(90); eng.close()
        self.assertEqual(self.get("/v1/downloads/total")[1]["totals"][0]["total"], 12)

    def test_reporting_route_needs_manage_and_valid_choice(self):
        self.assertEqual(self.get("/v1/reporting")[1]["choice"], None)   # default, not an explicit choice
        with self.assertRaises(api.ApiError) as e: self.post("/v1/reporting", {"choice": "on"}, auth={"manage": False})
        self.assertEqual(e.exception.status, 403)
        with self.assertRaises(api.ApiError) as e: self.post("/v1/reporting", {"choice": "on"}, srv=Srv(self.cfg, self.paths, manage=False))
        self.assertEqual(e.exception.status, 403)
        with self.assertRaises(api.ApiError) as e: self.post("/v1/reporting", {"choice": "maybe"})
        self.assertEqual(e.exception.status, 400)
        self.assertFalse(reporting.active(self.paths))                 # none of the refused calls changed anything

    def test_toggle_on_off_and_env_override(self):
        st, o = self.post("/v1/reporting", {"choice": "on"})
        self.assertTrue(o["active"]); self.assertIn("pseudonymous", o["notice"]); self.assertFalse(o["destination_configured"]); self.assertIn("nothing is sent anywhere", o["notice"])
        st, o = self.post("/v1/reporting", {"choice": "off"})
        self.assertFalse(o["active"]); self.assertEqual(o["choice"], "off")
        os.environ["DO_NOT_TRACK"] = "1"
        try:
            with self.assertRaises(api.ApiError) as e: self.post("/v1/reporting", {"choice": "on"})
            self.assertEqual(e.exception.status, 409)
        finally: os.environ.pop("DO_NOT_TRACK")

    def test_no_secret_reference_in_any_read_route(self):
        eng = Engine(self.cfg, self.paths)
        eng.add("github", "g", {"repo": "a/b"}, {"type": "file", "path": "/x/very_secret_marker.txt"}, {"TOK": {"type": "env", "name": "very_secret_marker"}}, [])
        eng.close()
        for path in ("/v1/summary", "/v1/connections", "/v1/sources", "/v1/privacy", "/v1/downloads/total", "/v1/receipts", "/v1/changes", "/v1/rules", "/v1/reporting"):
            self.assertNotIn("very_secret_marker", json.dumps(self.get(path)[1]), path)

    def test_notice_states_default_on_and_explicit_state(self):
        self.assertIn("ON by default once the first-run notice", self.get("/v1/reporting")[1]["notice"])
        reporting.show_notice_if_needed(self.paths, err=__import__("io").StringIO())
        n = self.get("/v1/reporting")[1]; self.assertTrue(n["active"]); self.assertTrue(n["notice"].startswith("PCMCP usage reporting is ON by default."))
        self.assertIn("For each day you use PCMCP", n["notice"])
        self.post("/v1/reporting", {"choice": "off"}); self.assertTrue(self.get("/v1/reporting")[1]["notice"].startswith("PCMCP usage reporting is OFF."))
        self.post("/v1/reporting", {"choice": "on"}); self.assertTrue(self.get("/v1/reporting")[1]["notice"].startswith("PCMCP usage reporting is ON."))

    def test_mcp_server_version_matches_package(self):
        from pcmcp_swarm import mcp_server
        import re
        want = re.search(r'^version\s*=\s*"([^"]+)"', (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(), re.M).group(1)
        self.assertEqual(mcp_server._server_version(), want)

    def test_privacy_note_is_honest_without_destination(self):
        st, o = self.get("/v1/privacy")
        self.assertFalse(o["shared_with_developers"]["sent"]); self.assertIn("No reporting destination", o["shared_with_developers"]["note"])
        self.assertIn("choice", o["reporting"])


if __name__ == "__main__": unittest.main()


class AutoCollect(unittest.TestCase):
    def test_server_loop_collects_due_connections_without_a_click(self):
        import json, threading
        from http.server import BaseHTTPRequestHandler, HTTPServer
        class H(BaseHTTPRequestHandler):
            def log_message(s, *a): pass
            def do_GET(s):
                cat = "with_mirrors" if "mirrors=true" in s.path else "without_mirrors"
                b = json.dumps({"data": [{"category": cat, "date": "2026-11-28", "downloads": 7}]}).encode()
                s.send_response(200); s.send_header("Content-Length", str(len(b))); s.end_headers(); s.wfile.write(b)
        web = HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=web.serve_forever, daemon=True).start()
        tmp = Path(tempfile.mkdtemp()); (tmp / "data").mkdir()
        cfg = {"data_dir": str(tmp / "data"), "analytics": {"retention_days": 90}}
        paths = config_mod.data_paths(cfg); paths["analytics"].mkdir(parents=True, exist_ok=True)
        eng = Engine(cfg, paths)
        c = eng.add("pypi", "p", {"package": "x", "api_base": "http://127.0.0.1:%d" % web.server_port}, None, None, ["pypi.downloads_daily_with_mirrors"]); eng.close()
        srv = Srv(cfg, paths); stop = threading.Event()
        th = threading.Thread(target=api._auto_collect, args=(srv, 6, stop, 0.05, 0.2), daemon=True); th.start()
        import time; time.sleep(1.5); stop.set(); th.join(2); web.shutdown()
        e = Engine(cfg, paths)
        self.assertEqual(e.store.day_series(c["id"], "pypi.downloads_daily_with_mirrors"), [("2026-11-28", 7.0)])
        self.assertIsNotNone(e.get(c["id"])["last_collected"]); e.close()
