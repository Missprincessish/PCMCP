"""SIMULATED /v1/stats endpoint of PCMCP's own Worker on loopback (fixtures). Proves the cloudflare connector's request
(path, X-Dash-Key header, key never in the URL), parsing, idempotence and pruning exemption. The real Worker's answer shape
is proven by analytics-worker/test/worker.test.ts and the live check."""
import json, os, tempfile, threading, unittest, datetime as dt
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from pcmcp_swarm import config as config_mod
from pcmcp_swarm.analytics.engine import Engine

SEEN = []
STATS = {"range": 90, "hide_ci": True, "generated_at": "2026-12-01T10:00:00Z", "total_installs": 3, "hidden_ci_installs": 0,
         "days": [{"day": "2026-11-29", "active": 2, "new": 2, "returning": 0}, {"day": "2026-11-30", "active": 3, "new": 1, "returning": 2},
                  {"day": "2026-12-01", "active": 1, "new": 0, "returning": 1}],
         "frequency": {}, "sums": {}, "versions": {}, "os": {}}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        SEEN.append((self.path, self.headers.get("X-Dash-Key"), self.headers.get("Authorization")))
        b = json.dumps(STATS).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)


def _engine(tmp):
    cfg = {"data_dir": str(tmp / "data"), "analytics": {"retention_days": 90}}
    (tmp / "data").mkdir(); paths = config_mod.data_paths(cfg); paths["analytics"].mkdir(parents=True, exist_ok=True)
    return cfg, paths, Engine(cfg, paths)


class T(unittest.TestCase):
    def test_collect_and_prune(self):
        srv = HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
        tmp = Path(tempfile.mkdtemp()); os.environ["CF_TEST_KEY"] = "a" * 64
        try:
            cfg, paths, eng = _engine(tmp)
            c = eng.add("cloudflare", "cf", {"api_base": "http://127.0.0.1:%d" % srv.server_port}, secret={"type": "env", "name": "CF_TEST_KEY"},
                        metrics=["cloudflare.active_installs_daily", "cloudflare.returning_installs_daily", "cloudflare.new_installs_daily", "cloudflare.installs_total"])
            r = eng.collect(c["id"]); self.assertEqual(r[0]["status"], "ok", r)
            r = eng.collect(c["id"]); self.assertEqual(r[0]["status"], "ok", r)          # idempotent
            self.assertEqual(SEEN[0], ("/v1/stats?range=90&hide_ci=1", "a" * 64, None))   # key only in the header
            hist = lambda m: {h["ts"][:10]: h["value"] for h in eng.history(c["id"], m, 100)}
            self.assertEqual(hist("cloudflare.active_installs_daily"), {"2026-11-29": 2, "2026-11-30": 3, "2026-12-01": 1})
            self.assertEqual(hist("cloudflare.returning_installs_daily"), {"2026-11-29": 0, "2026-11-30": 2, "2026-12-01": 1})
            self.assertEqual(hist("cloudflare.new_installs_daily"), {"2026-11-29": 2, "2026-11-30": 1, "2026-12-01": 0})
            self.assertEqual(hist("cloudflare.installs_total"), {"2026-12-01": 3})
            eng.close()
            e2 = Engine(cfg, paths)
            old = (dt.datetime.utcnow() - dt.timedelta(days=400)).strftime("%Y-%m-%dT00:00:00.000000Z")
            e2.store.db.execute("INSERT INTO samples(connection,source,metric,value,unit,kind,ts,dims) VALUES('x','cloudflare','cloudflare.active_installs_daily',5,'installs','gauge',?, '{}')", (old,))
            e2.store.db.execute("INSERT INTO samples(connection,source,metric,value,unit,kind,ts,dims) VALUES('x','local','disk.free_bytes',9,'bytes','gauge',?, '{}')", (old,))
            e2.store.db.commit(); e2.store.prune(90)
            left = {r[0] for r in e2.store.db.execute("SELECT metric FROM samples WHERE connection='x'")}
            self.assertEqual(left, {"cloudflare.active_installs_daily"})
            e2.close()
        finally:
            srv.shutdown()

    def test_same_metric_shape_as_posthog(self):
        # the retired posthog connector's metrics (now in TRASH/), copied here so the UI and saved history keep their meaning
        from pcmcp_swarm.analytics import connectors
        old = [("active_installs_daily", "installs", "gauge", "Installs that reported use on a UTC day (reporting installs only, not people, not downloads)"),
               ("returning_installs_daily", "installs", "gauge", "Of those, installs that had also reported on an earlier day (since reporting began)"),
               ("new_installs_daily", "installs", "gauge", "Of those, installs reporting for the first time that day"),
               ("installs_total", "installs", "gauge", "Different installs that have ever reported (test installs excluded)")]
        strip = lambda ms: [(m["name"].split(".", 1)[1], m["unit"], m["kind"], m["description"]) for m in ms]
        self.assertEqual(strip(connectors.get("cloudflare").metrics({})), old)

    def test_no_key_means_not_connected(self):
        tmp = Path(tempfile.mkdtemp()); cfg, paths, eng = _engine(tmp)
        c = eng.add("cloudflare", "cf", {}, metrics=["cloudflare.installs_total"])
        r = eng.collect(c["id"]); self.assertNotEqual(r[0]["status"], "ok"); self.assertIn("dashboard key", json.dumps(r))
        eng.close()

    def test_bad_api_base_refused(self):
        tmp = Path(tempfile.mkdtemp()); _, _, eng = _engine(tmp)
        with self.assertRaises(Exception):
            eng.add("cloudflare", "cf", {"api_base": "http://evil.example.com"})
        eng.close()


if __name__ == "__main__":
    unittest.main()
