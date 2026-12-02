"""SIMULATED PostHog query endpoint on loopback (fixtures). Proves our request, parsing, idempotence and pruning exemption.
It is NOT PostHog and proves nothing about real ingestion or the real response shape beyond the documented one."""
import json, os, tempfile, threading, unittest, datetime as dt
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from pcmcp_swarm import config as config_mod
from pcmcp_swarm.analytics.engine import Engine

SEEN = []
ROWS = [["aaa", "2026-11-29"], ["bbb", "2026-11-29"], ["aaa", "2026-11-30"], ["ccc", "2026-11-30"], ["bbb", "2026-11-30"], ["aaa", "2026-12-01"]]

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        SEEN.append((self.path, self.headers.get("Authorization"), body))
        b = json.dumps({"results": ROWS, "columns": ["distinct_id", "d"]}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

class T(unittest.TestCase):
    def test_collect_and_prune(self):
        srv = HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
        tmp = Path(tempfile.mkdtemp()); os.environ["PH_TEST_KEY"] = "phx_TESTKEY"
        try:
            cfg = {"data_dir": str(tmp / "data"), "analytics": {"retention_days": 90}}
            (tmp / "data").mkdir(); paths = config_mod.data_paths(cfg); paths["analytics"].mkdir(parents=True, exist_ok=True)
            eng = Engine(cfg, paths)
            c = eng.add("posthog", "ph", {"project_id": "123", "api_base": "http://127.0.0.1:%d" % srv.server_port},
                        secret={"type": "env", "name": "PH_TEST_KEY"}, metrics=["posthog.active_installs_daily", "posthog.returning_installs_daily", "posthog.new_installs_daily"])
            r = eng.collect(c["id"]); self.assertEqual(r[0]["status"], "ok", r)
            r = eng.collect(c["id"])                                                    # idempotent
            self.assertEqual(SEEN[0][0], "/api/projects/123/query/"); self.assertEqual(SEEN[0][1], "Bearer phx_TESTKEY")
            self.assertEqual(SEEN[0][2]["query"]["kind"], "HogQLQuery"); self.assertIn("pcmcp_active_day", SEEN[0][2]["query"]["query"])
            q = SEEN[0][2]["query"]["query"]
            self.assertIn("pcmcp_first_report", q)                                     # an install that only opened once still counts
            self.assertIn("not startsWith(distinct_id, 'pcmcp-proof-')", q)            # proof-script test IDs excluded
            self.assertIn("'local_editable', 'local_file'", q)                         # developers' own source/test copies excluded
            got = {}
            for h in eng.history(c["id"], "posthog.active_installs_daily", 100): got[h["dims"]["day"] if "dims" in h else h["ts"][:10]] = h["value"]
            self.assertEqual(got, {"2026-11-29": 2, "2026-11-30": 3, "2026-12-01": 1})
            ret = {h["ts"][:10]: h["value"] for h in eng.history(c["id"], "posthog.returning_installs_daily", 100)}
            new = {h["ts"][:10]: h["value"] for h in eng.history(c["id"], "posthog.new_installs_daily", 100)}
            self.assertEqual(ret, {"2026-11-29": 0, "2026-11-30": 2, "2026-12-01": 1}); self.assertEqual(new, {"2026-11-29": 2, "2026-11-30": 1, "2026-12-01": 0})
            eng.close()
            # prune: old adoption rows stay, other old rows go
            e2 = Engine(cfg, paths)
            old = (dt.datetime.utcnow() - dt.timedelta(days=400)).strftime("%Y-%m-%dT00:00:00.000000Z")
            e2.store.db.execute("INSERT INTO samples(connection,source,metric,value,unit,kind,ts,dims) VALUES('x','posthog','posthog.active_installs_daily',5,'installs','gauge',?, '{}')", (old,))
            e2.store.db.execute("INSERT INTO samples(connection,source,metric,value,unit,kind,ts,dims) VALUES('x','pypi','pypi.downloads_daily_with_mirrors',9,'downloads','gauge',?, '{}')", (old,))
            e2.store.db.execute("INSERT INTO samples(connection,source,metric,value,unit,kind,ts,dims) VALUES('x','local','disk.free_bytes',9,'bytes','gauge',?, '{}')", (old,))
            e2.store.db.commit(); e2.store.prune(90)
            left = {r[0] for r in e2.store.db.execute("SELECT metric FROM samples WHERE connection='x'")}
            self.assertEqual(left, {"posthog.active_installs_daily", "pypi.downloads_daily_with_mirrors"})
            e2.close()
        finally:
            srv.shutdown()

    def test_no_key_means_not_connected(self):
        tmp = Path(tempfile.mkdtemp()); cfg = {"data_dir": str(tmp / "data"), "analytics": {}}
        (tmp / "data").mkdir(); paths = config_mod.data_paths(cfg); paths["analytics"].mkdir(parents=True, exist_ok=True)
        eng = Engine(cfg, paths); c = eng.add("posthog", "ph", {"project_id": "1"}, metrics=["posthog.active_installs_daily"])
        r = eng.collect(c["id"]); self.assertEqual(r[0]["status"], "error"); self.assertIn("Not connected", r[0]["detail"]); eng.close()

if __name__ == "__main__":
    unittest.main()
