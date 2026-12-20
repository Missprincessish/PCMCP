import os, tempfile, threading, unittest, json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock
from pcmcp_swarm import config as config_mod
from pcmcp_swarm.analytics import reporting
from pcmcp_swarm.analytics.engine import Engine

class Empty(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):                     # the Worker's /v1/stats with no reports at all: one zero day, total 0
        b = json.dumps({"range": 90, "hide_ci": True, "generated_at": "2026-12-20T10:00:00Z", "total_installs": 0, "hidden_ci_installs": 0,
                        "days": [{"day": "2026-12-20", "active": 0, "new": 0, "returning": 0}]}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

class T(unittest.TestCase):
    def test_real_host_blocked_under_tests(self):
        # PYTEST_CURRENT_TEST or PCMCP_NO_REAL_REPORTS makes a real destination unreachable; no network call may happen
        dest = {"host": "https://pcmcp-analytics.example.workers.dev", "token": "x", "name": "PCMCP's own server (on Cloudflare)"}
        with mock.patch.object(reporting, "DESTINATION", dest), mock.patch.dict(os.environ, {"PCMCP_NO_REAL_REPORTS": "1"}), \
             mock.patch("urllib.request.urlopen", side_effect=AssertionError("network used")):
            self.assertEqual(reporting._post_v1({"uuid": "u"}, "r", 1), "rejected:test_guard")
    def test_loopback_allowed_by_guard(self):
        dest = {"host": "http://127.0.0.1:1", "token": "x", "name": "t"}
        with mock.patch.object(reporting, "DESTINATION", dest), mock.patch.dict(os.environ, {"PCMCP_NO_REAL_REPORTS": "1"}):
            self.assertEqual(reporting._post_v1({"uuid": "u"}, "r", 1), "retry")    # tried, nothing listening
    def test_zero_installs_is_connected_zero(self):
        srv = HTTPServer(("127.0.0.1", 0), Empty); threading.Thread(target=srv.serve_forever, daemon=True).start()
        tmp = Path(tempfile.mkdtemp()); os.environ["PH_TEST_KEY2"] = "phx_T"
        try:
            cfg = {"data_dir": str(tmp / "data"), "analytics": {}}; (tmp / "data").mkdir()
            paths = config_mod.data_paths(cfg); paths["analytics"].mkdir(parents=True, exist_ok=True)
            eng = Engine(cfg, paths)
            c = eng.add("cloudflare", "cf", {"api_base": "http://127.0.0.1:%d" % srv.server_port},
                        secret={"type": "env", "name": "PH_TEST_KEY2"}, metrics=["cloudflare.active_installs_daily"])
            r = eng.collect(c["id"]); self.assertEqual(r[0]["status"], "ok", r)
            h = eng.history(c["id"], "cloudflare.active_installs_daily", 10)
            self.assertEqual([x["value"] for x in h], [0]); eng.close()
        finally:
            srv.shutdown()
if __name__ == "__main__":
    unittest.main()
